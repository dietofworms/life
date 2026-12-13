"""Direct send_email tool: sends at once via Mail (stubbed here), validates addresses, flags itself destructive."""
import asyncio, os, secrets, sys, tempfile

os.environ["LIFE_STATE_DIR"] = tempfile.mkdtemp(prefix="life-sendmail-test-")
from life import auth, mail, server

sent = []
mail.send_now = lambda *a, **k: sent.append(a)  # stub: never touch Mail.app in tests
auth.set_passphrase(secrets.token_urlsafe(16))
mcp = server.build_http(8798, "https://life.example.ts.net")

results = []
def check(name, cond):
    results.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name)

async def main():
    tools = {t.name: t for t in await mcp.list_tools()}
    check("send_email and prepare_email_send both registered", "send_email" in tools and "prepare_email_send" in tools)
    a = tools["send_email"].annotations
    check("send_email marked destructive and open-world", a.destructiveHint and a.openWorldHint and not a.readOnlyHint)
    check("same arguments as prepare_email_send",
          set(tools["send_email"].inputSchema["properties"]) == set(tools["prepare_email_send"].inputSchema["properties"]))
    for bad in ({"to": [], "subject": "s", "body": "b"}, {"to": ["not-an-email"], "subject": "s", "body": "b"}):
        try:
            await mcp.call_tool("send_email", bad); check(f"rejects {bad['to']}", False)
        except Exception:
            check(f"rejects {bad['to']}", not sent)
    await mcp.call_tool("send_email", {"to": ["a@example.com"], "subject": "Hi", "body": "Body", "cc": ["c@example.com"]})
    check("sends once with the given fields", len(sent) == 1 and sent[0][:5] == (["a@example.com"], "Hi", "Body", ["c@example.com"], []))

asyncio.run(main())
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
