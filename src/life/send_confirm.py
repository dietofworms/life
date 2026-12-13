"""Owner confirmation for outgoing email.

The `prepare_email_send` tool never sends. It parks the exact message here and returns a
one-time review URL. Mail goes out only when the owner presses Send on that page, which:
  * requires the owner passphrase. The review URL is handed to Claude, so the link alone must
    never be enough: anything that can make HTTP requests could otherwise press Send.
    Wrong passphrases count toward the same lockout as sign-in.
  * must be a same-origin POST (blocks cross-site posts from other web pages): the Origin
    header must equal this server's origin, or, where a browser sends `Origin: null`, the
    browser-set Sec-Fetch-Site header must say "same-origin". The pages use
    `Referrer-Policy: same-origin` because `no-referrer` makes WebKit (iOS Safari and in-app
    browsers) send `Origin: null` on the form post, which refused every send from an iPhone.
Tokens are 256-bit, single use, expire after 30 minutes, and live only in memory.
"""

from __future__ import annotations

import asyncio
import html
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable
from urllib.parse import urlparse

from starlette.requests import Request
from starlette.responses import HTMLResponse, Response

from . import mail

log = logging.getLogger("life.send")
TTL = 30 * 60

_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'",
    "Referrer-Policy": "same-origin",  # not no-referrer: that turns Origin into "null"
}


@dataclass
class Pending:
    to: list[str]
    cc: list[str]
    bcc: list[str]
    subject: str
    body: str
    sender: str | None
    created: float = field(default_factory=time.time)


class SendConfirmations:
    def __init__(self, origin: str, verify_owner: Callable[[str, str], Awaitable[str]],
                 on_sent: Callable[[list[str]], None] | None = None) -> None:
        self.origin = origin.rstrip("/")
        self.on_sent = on_sent  # told the recipients of each owner-approved send (the send guard learns them)
        self.verify_owner = verify_owner  # async (passphrase, context) -> "ok" | "wrong" | "locked"
        self._pending: dict[str, Pending] = {}
        self._lock = asyncio.Lock()

    def _prune(self) -> None:
        now = time.time()
        for k in [k for k, p in self._pending.items() if p.created + TTL < now]:
            del self._pending[k]

    def park(self, to, subject, body, cc=None, bcc=None, sender=None) -> dict:
        p = Pending(mail.check_addresses(to), mail.check_addresses(cc), mail.check_addresses(bcc), subject, body, sender)
        if not p.to:
            raise ValueError("At least one recipient is required")
        self._prune()
        token = secrets.token_urlsafe(32)
        self._pending[token] = p
        log.info("email parked for confirmation (%d recipients)", len(p.to) + len(p.cc) + len(p.bcc))
        return {
            "status": "awaiting_owner_confirmation",
            "review_url": f"{self.origin}/send/{token}",
            "expires_in_minutes": TTL // 60,
            "instructions": "Not sent yet. Show the review_url to the user; it is sent only if they enter their passphrase and press Send there.",
        }

    # --- pages ---

    def _page(self, title: str, inner: str, status: int = 200) -> HTMLResponse:
        return HTMLResponse(f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)} · Life</title>
<link rel="icon" href="/favicon.ico" type="image/png">
<style>body{{font:16px -apple-system,system-ui,sans-serif;max-width:40rem;margin:6vh auto;padding:0 1rem;color:#222;background:#FAF9F5}}
dl{{display:grid;grid-template-columns:auto 1fr;gap:.3rem 1rem}}dt{{color:#666}}dd{{margin:0;word-break:break-all}}
pre{{white-space:pre-wrap;background:#fff;border:1px solid #ddd;border-radius:8px;padding:1rem;font:15px -apple-system,system-ui,sans-serif}}
form{{display:inline}}button{{font:inherit;padding:.6rem 1.4rem;border:0;border-radius:8px;margin:.5rem .5rem 0 0;cursor:pointer}}
.send{{background:#C4603F;color:#FAF9F5}}.cancel{{background:#e8e6dc}}.err{{color:#b00020}}
input{{font:inherit;width:100%;box-sizing:border-box;padding:.6rem;margin:.4rem 0}}</style></head><body>
<img src="/icon.png" alt="" width="64" height="64"><h1>{html.escape(title)}</h1>{inner}</body></html>""",
            status_code=status, headers=_HEADERS)

    async def review(self, request: Request) -> Response:
        self._prune()
        token = request.path_params["token"]
        p = self._pending.get(token)
        if not p:
            return self._page("Link expired", "<p>This email was already sent or cancelled, or the link expired.</p>", 404)
        return self._review_page(p)

    def _review_page(self, p: Pending, error: str = "", status: int = 200) -> HTMLResponse:
        e = html.escape
        rows = "".join(f"<dt>{k}</dt><dd>{e(', '.join(v))}</dd>" for k, v in (("To", p.to), ("Cc", p.cc), ("Bcc", p.bcc)) if v)
        if p.sender:
            rows = f"<dt>From</dt><dd>{e(p.sender)}</dd>" + rows
        mins = max(0, int((p.created + TTL - time.time()) // 60))
        return self._page("Send this email?", f"""
<p>Claude asked to send this email from your Mac. Nothing is sent unless you press <b>Send</b>.</p>
<dl>{rows}<dt>Subject</dt><dd>{e(p.subject)}</dd></dl><pre>{e(p.body)}</pre>
{f'<p class="err">{e(error)}</p>' if error else ''}
<form method="post" style="display:block"><input type="hidden" name="action" value="send">
<label>Owner passphrase<input type="password" name="passphrase" autocomplete="current-password" required></label>
<button class="send" type="submit">Send</button></form>
<form method="post"><input type="hidden" name="action" value="cancel"><button class="cancel" type="submit">Cancel</button></form>
<p style="color:#666">Link expires in {mins} min.</p>""", status)

    def _same_origin(self, request: Request) -> bool:
        origin = request.headers.get("origin", "")
        if origin and origin != "null":
            return urlparse(origin)._replace(path="").geturl().rstrip("/") == self.origin
        # Origin absent or "null": trust only the browser-set (unforgeable by pages) fetch metadata.
        return request.headers.get("sec-fetch-site", "") == "same-origin"

    async def decide(self, request: Request) -> Response:
        if not self._same_origin(request):
            log.warning("send confirmation refused: Origin %r, Sec-Fetch-Site %r",
                        request.headers.get("origin"), request.headers.get("sec-fetch-site"))
            return self._page("Refused", "<p>This confirmation must come from the Life review page.</p>", 403)
        form = await request.form()
        token = request.path_params["token"]
        expired = self._page("Link expired", "<p>This email was already sent or cancelled, or the link expired.</p>", 404)
        self._prune()
        p = self._pending.get(token)
        if not p:
            return expired
        if form.get("action") == "send":
            result = await self.verify_owner(str(form.get("passphrase", "")), "email send page")
            if result == "locked":
                return self._review_page(p, "Too many wrong passphrases. Try again in 15 minutes.", 429)
            if result != "ok":
                return self._review_page(p, "Wrong passphrase. Nothing was sent.", 401)
        async with self._lock:  # single use even under concurrent submits
            p = self._pending.pop(token, None)
        if not p:
            return expired
        if form.get("action") != "send":
            log.info("email cancelled by owner")
            return self._page("Cancelled", "<p>Nothing was sent.</p>")
        try:
            await asyncio.to_thread(mail.send_now, p.to, p.subject, p.body, p.cc, p.bcc, p.sender)
        except Exception as exc:  # noqa: BLE001
            log.exception("send failed")
            return self._page("Not sent", f"<p>Mail couldn't send it: {html.escape(str(exc))}</p>", 500)
        log.info("email sent after owner confirmation")
        if self.on_sent:
            self.on_sent(p.to + p.cc + p.bcc)
        return self._page("Sent", f"<p>Sent to {html.escape(', '.join(p.to + p.cc + p.bcc))}.</p>")
