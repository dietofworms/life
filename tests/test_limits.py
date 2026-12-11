"""Anonymous callers can't grow the client store or the pending sign-in table without bound."""
import asyncio, os, secrets, sys, tempfile, time

os.environ["LIFE_STATE_DIR"] = tempfile.mkdtemp(prefix="life-limits-test-")
from mcp.server.auth.provider import AuthorizationParams, AuthorizeError, RegistrationError
from mcp.shared.auth import OAuthClientInformationFull

from life import auth

results = []
def check(name, cond):
    results.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name)

def client(issued_at=None):
    return OAuthClientInformationFull(
        client_id=secrets.token_hex(8), redirect_uris=["https://claude.ai/api/mcp/auth_callback"],
        client_id_issued_at=issued_at or int(time.time()), token_endpoint_auth_method="none",
    )

async def main():
    p = auth.OwnerOAuthProvider("https://life.example.ts.net", "https://life.example.ts.net/mcp")
    old_with_token = client(int(time.time()) - 7200)
    await p.register_client(old_with_token)
    p._issue(old_with_token.client_id, [])
    for i in range(auth.MAX_CLIENTS - 11):
        await p.register_client(client())
    for i in range(10):  # idle and over an hour old: evictable
        await p.register_client(client(int(time.time()) - 7200))
    check("store fills to the cap", len(p._clients) == auth.MAX_CLIENTS)
    await p.register_client(client())
    check("at the cap, idle old clients are evicted to make room", len(p._clients) == auth.MAX_CLIENTS - 9)
    check("a client holding tokens is never evicted", old_with_token.client_id in p._clients)
    while len(p._clients) < auth.MAX_CLIENTS:
        await p.register_client(client())
    try:
        await p.register_client(client()); check("full of recent clients: registration refused", False)
    except RegistrationError:
        check("full of recent clients: registration refused", True)

    c = await p.get_client(old_with_token.client_id)
    params = AuthorizationParams(state=None, scopes=None, code_challenge="x" * 43,
                                 redirect_uri="https://claude.ai/api/mcp/auth_callback",
                                 redirect_uri_provided_explicitly=True, resource=None)
    for _ in range(auth.MAX_PENDING):
        await p.authorize(c, params)
    try:
        await p.authorize(c, params); check("pending sign-ins capped", False)
    except AuthorizeError:
        check("pending sign-ins capped", True)

asyncio.run(main())
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
