"""Single-owner OAuth 2.1 authorization server for life.

The MCP SDK provides the protocol endpoints (metadata, dynamic client registration,
/authorize, /token with PKCE, /revoke). This module supplies:

* persistent storage (clients + SHA-256 hashes of tokens; never raw tokens) in a 0600 file
* a redirect-URI allowlist checked at registration and at /authorize
* a sign-in page where the owner types a passphrase (scrypt-hashed on disk) to approve a client
* brute-force protection: global lockout after repeated failures, shared with the email
  send page (which also asks for the passphrase)
* caps on stored clients and parked sign-in requests, so anonymous callers can't fill them
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

log = logging.getLogger("life.auth")

STATE_DIR = Path(os.environ.get("LIFE_STATE_DIR", Path.home() / "Library/Application Support/life"))
PASSPHRASE_FILE = STATE_DIR / "passphrase.json"
STORE_FILE = STATE_DIR / "oauth-store.json"

ACCESS_TTL = 60 * 60  # 1 hour
REFRESH_TTL = 60 * 60 * 24 * 30  # 30 days, rotated on every use
# A rotated-out refresh token keeps working until the client is seen using what replaced it
# (its new access or refresh token), for at most this long. Without this, two refreshes racing
# with the same token, or a refresh whose response was lost in transit, end with the client
# holding only a dead token: every call then gets 401 and Claude drops the connector.
ROTATION_GRACE = 60 * 60 * 24
_PRIVATE_KEYS = ("parent",)
CODE_TTL = 5 * 60
PENDING_TTL = 10 * 60
MAX_FAILURES = 5
LOCKOUT_SECONDS = 15 * 60
MAX_CLIENTS = 50  # dynamic registration is open to anyone, so cap what it can store
CLIENT_IDLE_EVICT = 60 * 60  # at the cap, forget clients over an hour old that hold no tokens
MAX_PENDING = 100  # parked sign-in requests held in memory

# Scopes. A client approved as "read only" gets only SCOPE_READ, and server.py hides and refuses
# every tool that changes or sends anything. Tokens issued before scopes existed carry no scopes
# and keep full access until that client signs in again.
SCOPE_READ = "life:read"
SCOPE_WRITE = "life:write"


def can_write(scopes: list[str] | None) -> bool:
    return not scopes or SCOPE_WRITE in scopes


# Redirect hosts allowed by default: Claude (web/desktop/mobile) and local clients (Claude Code, MCP Inspector).
DEFAULT_REDIRECT_HOSTS = "claude.ai,claude.com,localhost,127.0.0.1"


def _h(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _public(d: dict) -> dict:
    return {k: v for k, v in d.items() if k not in _PRIVATE_KEYS}


def _write_private(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


# ---------- passphrase ----------

_SCRYPT = {"n": 2**15, "r": 8, "p": 1, "maxmem": 64 * 1024 * 1024}


def set_passphrase(passphrase: str) -> None:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(passphrase.encode(), salt=salt, dklen=32, **_SCRYPT)
    _write_private(PASSPHRASE_FILE, {"salt": salt.hex(), "hash": digest.hex(), **{k: v for k, v in _SCRYPT.items()}})


def passphrase_configured() -> bool:
    return PASSPHRASE_FILE.exists()


def _check_passphrase(candidate: str) -> bool:
    data = json.loads(PASSPHRASE_FILE.read_text())
    params = {k: data[k] for k in ("n", "r", "p", "maxmem")}
    digest = hashlib.scrypt(candidate.encode(), salt=bytes.fromhex(data["salt"]), dklen=32, **params)
    return hmac.compare_digest(digest.hex(), data["hash"])


# ---------- provider ----------

@dataclass
class _Pending:
    client_id: str
    client_name: str
    params: AuthorizationParams
    created: float = field(default_factory=time.time)


class OwnerOAuthProvider:
    """Implements mcp.server.auth.provider.OAuthAuthorizationServerProvider."""

    def __init__(self, issuer_url: str, resource_url: str) -> None:
        self.issuer_url = issuer_url.rstrip("/")
        self.resource_url = resource_url
        self.redirect_hosts = {
            h.strip().lower()
            for h in os.environ.get("LIFE_REDIRECT_HOSTS", DEFAULT_REDIRECT_HOSTS).split(",")
            if h.strip()
        }
        self._pending: dict[str, _Pending] = {}
        self._codes: dict[str, AuthorizationCode] = {}
        self._failures: list[float] = []
        self._lock = asyncio.Lock()
        self._load()

    # --- persistence ---

    def _load(self) -> None:
        if STORE_FILE.exists():
            d = json.loads(STORE_FILE.read_text())
        else:
            d = {}
        self._clients: dict[str, dict] = d.get("clients", {})
        self._access: dict[str, dict] = d.get("access", {})  # sha256(token) -> AccessToken dict
        self._refresh: dict[str, dict] = d.get("refresh", {})  # sha256(token) -> RefreshToken dict
        self._prune()

    def _save(self) -> None:
        self._prune()
        _write_private(STORE_FILE, {"clients": self._clients, "access": self._access, "refresh": self._refresh})

    def _prune(self) -> None:
        now = time.time()
        for table in (self._access, self._refresh):
            for k in [k for k, v in table.items() if v.get("expires_at") and v["expires_at"] < now]:
                del table[k]
        for k in [k for k, v in self._pending.items() if v.created + PENDING_TTL < now] if hasattr(self, "_pending") else []:
            del self._pending[k]
        for k in [k for k, v in self._codes.items() if v.expires_at < now] if hasattr(self, "_codes") else []:
            del self._codes[k]

    # --- redirect allowlist ---

    def _redirect_ok(self, uri: str) -> bool:
        u = urlparse(uri)
        host = (u.hostname or "").lower()
        if host not in self.redirect_hosts:
            return False
        if host in ("localhost", "127.0.0.1"):
            return u.scheme in ("http", "https")
        return u.scheme == "https"

    # --- clients ---

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        d = self._clients.get(client_id)
        return OAuthClientInformationFull.model_validate(d) if d else None

    def _evict_idle_clients(self) -> None:
        self._prune()
        in_use = {v["client_id"] for table in (self._access, self._refresh) for v in table.values()}
        cutoff = time.time() - CLIENT_IDLE_EVICT
        for cid in [cid for cid, d in self._clients.items()
                    if cid not in in_use and (d.get("client_id_issued_at") or 0) < cutoff]:
            del self._clients[cid]

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        bad = [str(u) for u in (client_info.redirect_uris or []) if not self._redirect_ok(str(u))]
        if bad or not client_info.redirect_uris:
            raise RegistrationError(
                "invalid_redirect_uri",
                f"redirect_uri not allowed: {bad}. Allowed hosts: {sorted(self.redirect_hosts)}",
            )
        if len(self._clients) >= MAX_CLIENTS:
            self._evict_idle_clients()
        if len(self._clients) >= MAX_CLIENTS:
            log.warning("client registration refused: %d clients stored", len(self._clients))
            raise RegistrationError("invalid_client_metadata", "Too many registered clients. Try again later.")
        self._clients[client_info.client_id] = client_info.model_dump(mode="json", exclude_none=True)
        self._save()
        log.info("registered OAuth client %s (%s)", client_info.client_id, client_info.client_name)

    # --- authorize: park the request and send the browser to our sign-in page ---

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if not self._redirect_ok(str(params.redirect_uri)):
            raise AuthorizeError("invalid_request", "redirect_uri not allowed")
        if params.resource and params.resource.rstrip("/") != self.resource_url.rstrip("/"):
            raise AuthorizeError("invalid_request", f"unknown resource {params.resource}")
        self._prune()
        if len(self._pending) >= MAX_PENDING:
            raise AuthorizeError("temporarily_unavailable", "Too many sign-ins in progress. Try again later.")
        req_id = secrets.token_urlsafe(32)
        self._pending[req_id] = _Pending(client.client_id, client.client_name or client.client_id, params)
        return f"{self.issuer_url}/login?req={req_id}"

    # --- sign-in page (registered as custom routes by server.py) ---

    def _page(self, p: _Pending, req_id: str, error: str = "", status: int = 200) -> HTMLResponse:
        redirect_host = urlparse(str(p.params.redirect_uri)).hostname
        body = f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Approve access · Life</title>
<link rel="icon" href="/favicon.ico" type="image/png"><link rel="apple-touch-icon" href="/apple-touch-icon.png">
<style>body{{font:16px -apple-system,system-ui,sans-serif;max-width:26rem;margin:12vh auto;padding:0 1rem;color:#222}}
input,button{{font:inherit;width:100%;box-sizing:border-box;padding:.6rem;margin:.4rem 0}}
button{{background:#C4603F;color:#FAF9F5;border:0;border-radius:8px;cursor:pointer}}
body{{background:#FAF9F5}}h1{{font-weight:600;font-size:1.5rem}}.err{{color:#b00020}}code{{background:#eee;padding:0 .2rem}}</style>
</head><body><img src="/icon.png" alt="" width="80" height="80" style="display:block;margin:0 0 .5rem -8px">
<h1>Allow access to Life?</h1>
<p><b>{html.escape(p.client_name)}</b> wants to use your Calendar, Reminders, Notes and Mail on this Mac.
After you approve, you'll be sent back to <code>{html.escape(redirect_host or "")}</code>.</p>
{f'<p class="err">{html.escape(error)}</p>' if error else ''}
<form method="post" action="{self.issuer_url}/login">
<input type="hidden" name="req" value="{html.escape(req_id)}">
<label>Owner passphrase<input type="password" name="passphrase" autocomplete="current-password" autofocus required></label>
<fieldset style="border:1px solid #ddd;border-radius:8px;margin:.6rem 0;padding:.4rem .8rem"><legend>Access</legend>
<label style="display:block;margin:.3rem 0"><input type="radio" name="access" value="full" checked style="width:auto;margin-right:.5rem">Full: read, add and send</label>
<label style="display:block;margin:.3rem 0"><input type="radio" name="access" value="read" style="width:auto;margin-right:.5rem">Read only: can look, can't add, change or send anything</label>
</fieldset>
<button type="submit">Approve</button></form></body></html>"""
        return HTMLResponse(
            body,
            status_code=status,
            headers={
                "Cache-Control": "no-store",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'",
                "Referrer-Policy": "no-referrer",
            },
        )

    def _locked(self) -> bool:
        now = time.time()
        self._failures = [t for t in self._failures if t > now - LOCKOUT_SECONDS]
        return len(self._failures) >= MAX_FAILURES

    async def verify_owner(self, passphrase: str, context: str) -> str:
        """Check the owner passphrase under the shared lockout. Returns "ok", "wrong" or "locked"."""
        async with self._lock:  # serialise attempts so the lockout can't be raced
            if self._locked():
                return "locked"
            if await asyncio.to_thread(_check_passphrase, passphrase):
                return "ok"
            self._failures.append(time.time())
            log.warning("wrong passphrase (%s)", context)
            return "wrong"

    async def login_get(self, request: Request) -> Response:
        self._prune()
        req_id = request.query_params.get("req", "")
        p = self._pending.get(req_id)
        if not p:
            return HTMLResponse("This sign-in link has expired. Start the connection again.", status_code=400)
        return self._page(p, req_id)

    async def login_post(self, request: Request) -> Response:
        form = await request.form()
        req_id = str(form.get("req", ""))
        passphrase = str(form.get("passphrase", ""))
        self._prune()
        p = self._pending.get(req_id)
        if not p:
            return HTMLResponse("This sign-in link has expired. Start the connection again.", status_code=400)
        result = await self.verify_owner(passphrase, f"sign-in for client {p.client_id}")
        if result == "locked":
            return self._page(p, req_id, "Too many failed attempts. Try again in 15 minutes.", 429)
        if result == "wrong":
            return self._page(p, req_id, "Wrong passphrase.", 401)
        if self._pending.pop(req_id, None) is None:  # single use, even under concurrent submits
            return HTMLResponse("This sign-in link has expired. Start the connection again.", status_code=400)

        # The owner picks the access on this page; whatever scopes the client asked for are ignored.
        read_only = str(form.get("access", "full")) == "read"
        scopes = [SCOPE_READ] if read_only else [SCOPE_READ, SCOPE_WRITE]
        code = secrets.token_urlsafe(32)
        self._codes[code] = AuthorizationCode(
            code=code,
            scopes=scopes,
            expires_at=time.time() + CODE_TTL,
            client_id=p.client_id,
            code_challenge=p.params.code_challenge,
            redirect_uri=p.params.redirect_uri,
            redirect_uri_provided_explicitly=p.params.redirect_uri_provided_explicitly,
            resource=self.resource_url,
            subject="owner",
        )
        log.info("approved client %s (%s)", p.client_id, "read only" if read_only else "full access")
        return RedirectResponse(
            construct_redirect_uri(str(p.params.redirect_uri), code=code, state=p.params.state),
            status_code=302,
            headers={"Cache-Control": "no-store"},
        )

    # --- codes & tokens ---

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        c = self._codes.get(authorization_code)
        return c if c and c.client_id == client.client_id else None

    def _issue(self, client_id: str, scopes: list[str], parent: str | None = None) -> OAuthToken:
        """`parent`: hash of the refresh token this replaces; it is retired once either new token is used."""
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        now = int(time.time())
        self._access[_h(access)] = AccessToken(
            token="", client_id=client_id, scopes=scopes, expires_at=now + ACCESS_TTL,
            resource=self.resource_url, subject="owner",
        ).model_dump() | ({"parent": parent} if parent else {})
        self._refresh[_h(refresh)] = RefreshToken(
            token="", client_id=client_id, scopes=scopes, expires_at=now + REFRESH_TTL,
            resource=self.resource_url, subject="owner",
        ).model_dump() | ({"parent": parent} if parent else {})
        self._save()
        return OAuthToken(
            access_token=access, token_type="Bearer", expires_in=ACCESS_TTL,
            refresh_token=refresh, scope=" ".join(scopes) or None,
        )

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        if self._codes.pop(authorization_code.code, None) is None:  # single use
            raise TokenError("invalid_grant", "authorization code already used")
        return self._issue(client.client_id, authorization_code.scopes)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        d = self._refresh.get(_h(refresh_token))
        if not d or d["client_id"] != client.client_id:
            return None
        if d.get("expires_at") and d["expires_at"] < time.time():
            return None
        return RefreshToken(**{**_public(d), "token": refresh_token})

    def _retire_parent(self, entry: dict) -> None:
        """The client has the tokens that replaced `entry`'s parent, so the parent can go."""
        parent = entry.pop("parent", None)
        if parent is not None:
            self._refresh.pop(parent, None)
            self._save()

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        h = _h(refresh_token.token)
        d = self._refresh.get(h)
        if d is None:
            raise TokenError("invalid_grant", "refresh token no longer valid")
        self._retire_parent(d)  # using this token proves the client got it
        # Rotate, but keep the old token usable until a replacement is seen in use (see ROTATION_GRACE).
        d["expires_at"] = min(d.get("expires_at") or REFRESH_TTL + time.time(), int(time.time()) + ROTATION_GRACE)
        # A refresh can only keep or narrow access, never widen it.
        kept = [s for s in (scopes or refresh_token.scopes) if s in refresh_token.scopes]
        return self._issue(client.client_id, kept or refresh_token.scopes, parent=h)

    async def load_access_token(self, token: str) -> AccessToken | None:
        d = self._access.get(_h(token))
        if not d or (d.get("expires_at") and d["expires_at"] < time.time()):
            return None
        self._retire_parent(d)
        return AccessToken(**{**_public(d), "token": token})

    async def revoke_token(self, token) -> None:
        # Revoke everything issued to this client (access + refresh).
        cid = token.client_id
        for table in (self._access, self._refresh):
            for k in [k for k, v in table.items() if v["client_id"] == cid]:
                del table[k]
        self._save()

    # --- admin ---

    def revoke_all(self) -> int:
        n = len(self._access) + len(self._refresh)
        self._access.clear()
        self._refresh.clear()
        self._clients.clear()
        self._save()
        return n


def passphrase_cli() -> None:
    """Set the owner passphrase (run this yourself in a terminal)."""
    import getpass
    import sys

    if "--revoke-all" in sys.argv:
        p = OwnerOAuthProvider("http://127.0.0.1", "http://127.0.0.1/mcp")
        print(f"Revoked {p.revoke_all()} tokens and forgot all registered clients. Restart the server.")
        return
    while True:
        a = getpass.getpass("New owner passphrase (min 12 chars): ")
        if len(a) < 12:
            print("Too short.")
            continue
        if getpass.getpass("Repeat: ") != a:
            print("Didn't match.")
            continue
        break
    set_passphrase(a)
    print(f"Saved scrypt hash to {PASSPHRASE_FILE}")
