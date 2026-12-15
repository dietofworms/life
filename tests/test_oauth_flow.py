"""End-to-end OAuth test against a real server process on localhost (no EventKit access needed)."""
import base64, hashlib, os, secrets, subprocess, sys, tempfile, time
from urllib.parse import parse_qs, urlparse
import httpx

PORT = 8799
BASE = f"http://127.0.0.1:{PORT}"


def main() -> None:
    state = tempfile.mkdtemp(prefix="life-test-")
    env = {**os.environ, "LIFE_STATE_DIR": state}
    pw = secrets.token_urlsafe(16)
    subprocess.run([sys.executable, "-c", f"from life.auth import set_passphrase; set_passphrase({pw!r})"], env=env, check=True)
    srv = subprocess.Popen([sys.executable, "-m", "life.server", "http", "--port", str(PORT)], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    results = []

    def check(name, cond):
        results.append(bool(cond))
        print(("PASS " if cond else "FAIL ") + name)

    try:
        c = httpx.Client(base_url=BASE, timeout=10)
        for _ in range(50):
            try:
                c.get("/.well-known/oauth-authorization-server"); break
            except httpx.ConnectError:
                time.sleep(0.2)

        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        check("unauthenticated /mcp -> 401 with resource_metadata", r.status_code == 401 and "resource_metadata" in r.headers.get("www-authenticate", ""))
        prm = c.get("/.well-known/oauth-protected-resource/mcp").json()
        check("protected resource metadata", prm["resource"] == f"{BASE}/mcp")
        md = c.get("/.well-known/oauth-authorization-server").json()
        check("AS metadata advertises S256 + registration", "S256" in md["code_challenge_methods_supported"] and md.get("registration_endpoint"))

        r = c.post("/register", json={"redirect_uris": ["https://evil.example/cb"], "client_name": "evil"})
        check("registration with non-allowlisted redirect rejected", r.status_code == 400)
        redirect = "http://localhost:33418/callback"
        r = c.post("/register", json={"redirect_uris": [redirect], "client_name": "test-client",
                                      "token_endpoint_auth_method": "none", "grant_types": ["authorization_code", "refresh_token"]})
        check("registration with localhost redirect ok", r.status_code == 201)
        client_id = r.json()["client_id"]

        def start_auth():
            verifier = secrets.token_urlsafe(48)
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
            r = c.get("/authorize", params={"response_type": "code", "client_id": client_id, "redirect_uri": redirect,
                                            "code_challenge": challenge, "code_challenge_method": "S256",
                                            "state": "xyz", "resource": f"{BASE}/mcp"})
            loc = r.headers["location"]
            return verifier, parse_qs(urlparse(loc).query)["req"][0], loc

        verifier, req, loc = start_auth()
        check("authorize redirects to our /login", loc.startswith(f"{BASE}/login?req="))
        page = c.get("/login", params={"req": req})
        check("login page served with CSP + no-store", page.status_code == 200 and "frame-ancestors 'none'" in page.headers["content-security-policy"] and page.headers["cache-control"] == "no-store")
        r = c.post("/login", data={"req": req, "passphrase": "wrong-passphrase"})
        check("wrong passphrase -> 401", r.status_code == 401)
        r = c.post("/login", data={"req": req, "passphrase": pw})
        q = parse_qs(urlparse(r.headers.get("location", "")).query)
        check("right passphrase -> 302 to redirect_uri with code + state", r.status_code == 302 and r.headers["location"].startswith(redirect) and q.get("state") == ["xyz"])
        code = q["code"][0]
        r = c.post("/login", data={"req": req, "passphrase": pw})
        check("sign-in request id is single use", r.status_code == 400)

        tok = c.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                                      "client_id": client_id, "code_verifier": "x" * 50})
        check("token with wrong PKCE verifier rejected", tok.status_code == 400)
        tok = c.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                                      "client_id": client_id, "code_verifier": verifier})
        check("token exchange ok", tok.status_code == 200)
        t = tok.json()
        again = c.post("/token", data={"grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
                                        "client_id": client_id, "code_verifier": verifier})
        check("auth code single use", again.status_code == 400)

        H = {"Authorization": f"Bearer {t['access_token']}", "Accept": "application/json, text/event-stream"}
        init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}}
        r = c.post("/mcp", json=init, headers=H)
        check("authenticated initialize ok", r.status_code == 200)
        sid = r.headers.get("mcp-session-id")
        c.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers={**H, "mcp-session-id": sid})
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers={**H, "mcp-session-id": sid})
        check("tools/list returns 4 tools", all(n in r.text for n in ("list_events", "add_event", "list_reminders", "add_reminder")))
        r = c.post("/mcp", json=init, headers={**H, "Host": "evil.example"})
        check("foreign Host header rejected (DNS rebinding)", r.status_code in (400, 403, 421))
        r = c.post("/mcp", json=init, headers={**H, "Authorization": "Bearer " + secrets.token_urlsafe(32)})
        check("forged token -> 401", r.status_code == 401)

        def refresh(tok):
            return c.post("/token", data={"grant_type": "refresh_token", "refresh_token": tok, "client_id": client_id})
        r = refresh(t["refresh_token"])
        check("refresh ok", r.status_code == 200)
        new = r.json()
        check("refresh rotates to a new token", new["refresh_token"] != t["refresh_token"])
        r2 = refresh(t["refresh_token"])
        check("racing refresh with the same token still works (no 401 lockout)", r2.status_code == 200)
        r = c.post("/mcp", json=init, headers={**H, "Authorization": "Bearer " + r2.json()["access_token"]})
        check("token from the racing refresh works", r.status_code == 200)
        check("old refresh token retired once its replacement is used", refresh(t["refresh_token"]).status_code == 400)
        check("the other new refresh token still works", refresh(new["refresh_token"]).status_code == 200)
        r2_refresh = r2.json()["refresh_token"]
        n1 = refresh(r2_refresh).json()
        n2 = refresh(n1["refresh_token"]).json()
        check("using a new refresh token retires its parent", refresh(r2_refresh).status_code == 400 and "refresh_token" in n2)

        store = open(os.path.join(state, "oauth-store.json")).read()
        check("raw tokens not stored on disk", t["access_token"] not in store and t["refresh_token"] not in store)
        mode = os.stat(os.path.join(state, "oauth-store.json")).st_mode & 0o777
        check("store file is 0600", mode == 0o600)

        _, req2, _ = start_auth()
        codes = [c.post("/login", data={"req": req2, "passphrase": f"bad{i}"}).status_code for i in range(6)]
        r = c.post("/login", data={"req": req2, "passphrase": pw})
        check("lockout after 5 failures blocks even the right passphrase", codes[-1] == 429 and r.status_code == 429)
    finally:
        srv.terminate(); srv.wait()
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
