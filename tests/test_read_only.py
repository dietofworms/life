"""A client approved as read only can't see or call tools that change or send anything."""
import asyncio, os, secrets, sys, tempfile, time

os.environ["LIFE_STATE_DIR"] = tempfile.mkdtemp(prefix="life-ro-test-")
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken
from mcp.types import ListToolsRequest
from starlette.testclient import TestClient

from life import auth, server

results = []
def check(name, cond):
    results.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name)

ORIGIN = "https://life.example.ts.net"
PASS = secrets.token_urlsafe(16)
auth.set_passphrase(PASS)
mcp = server.build_http(8798, ORIGIN)

def as_scopes(scopes):
    tok = AccessToken(token="t", client_id="c", scopes=scopes, expires_at=int(time.time()) + 60)
    return auth_context_var.set(AuthenticatedUser(tok))

async def listed():
    handler = mcp._mcp_server.request_handlers[ListToolsRequest]
    res = await handler(ListToolsRequest(method="tools/list"))
    return {t.name for t in res.root.tools}

async def refused_call(name, args):
    try:
        await mcp.call_tool(name, args); return False
    except Exception as exc:  # FastMCP wraps the PermissionError in a ToolError
        return "read only" in str(exc)

async def main():
    every = await listed()
    check("no token (local) lists write tools", "add_event" in every and "list_events" in every)
    t = as_scopes([auth.SCOPE_READ])
    ro = await listed()
    check("read-only token hides every write tool", not (ro & server.WRITE_TOOLS))
    check("read-only token still lists read tools", {"list_events", "list_reminders", "search_mail", "read_email"} <= ro)
    check("read-only token can't call add_event", await refused_call("add_event", {"title": "x", "start": "2026-12-14"}))
    check("read-only token can't call add_reminder", await refused_call("add_reminder", {"title": "x"}))
    check("read-only token can't call create_note", await refused_call("create_note", {"title": "x"}))
    check("read-only token can't draft mail", await refused_call("create_email_draft", {"to": ["a@example.com"], "subject": "s", "body": "b"}))
    check("read-only token can't prepare a send", await refused_call("prepare_email_send", {"to": ["a@example.com"], "subject": "s", "body": "b"}))
    check("read-only token can't send", await refused_call("send_email", {"to": ["a@example.com"], "subject": "s", "body": "b"}))
    auth_context_var.reset(t)
    t = as_scopes([auth.SCOPE_READ, auth.SCOPE_WRITE])
    check("full token lists write tools", "add_event" in await listed())
    auth_context_var.reset(t)
    t = as_scopes([])
    check("token from before scopes keeps full access", "add_event" in await listed())
    auth_context_var.reset(t)

    # Sign-in page: the owner's choice sets the scopes, whatever the client asked for.
    provider = next(r for r in mcp.streamable_http_app().routes if getattr(r, "path", "") == "/login").endpoint.__self__
    from mcp.server.auth.provider import AuthorizationParams
    from mcp.shared.auth import OAuthClientInformationFull
    client = OAuthClientInformationFull(client_id="cid", redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
                                        token_endpoint_auth_method="none", client_id_issued_at=int(time.time()))
    await provider.register_client(client)
    params = AuthorizationParams(state="s", scopes=[auth.SCOPE_READ, auth.SCOPE_WRITE], code_challenge="x" * 43,
                                 redirect_uri="https://claude.ai/api/mcp/auth_callback", redirect_uri_provided_explicitly=True)
    c = TestClient(mcp.streamable_http_app(), base_url=ORIGIN)
    page = c.get(await provider.authorize(client, params))
    check("sign-in page offers read only", 'value="read"' in page.text)
    req = (await provider.authorize(client, params)).split("req=")[1]
    r = c.post("/login", data={"req": req, "passphrase": PASS, "access": "read"}, follow_redirects=False)
    code = r.headers["location"].split("code=")[1].split("&")[0]
    check("approving as read only issues only the read scope", provider._codes[code].scopes == [auth.SCOPE_READ])
    tok = await provider.exchange_authorization_code(client, provider._codes[code])
    rt = await provider.load_refresh_token(client, tok.refresh_token)
    new = await provider.exchange_refresh_token(client, rt, [auth.SCOPE_READ, auth.SCOPE_WRITE])
    check("refresh can't widen read only to write", new.scope == auth.SCOPE_READ)

asyncio.run(main())
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
