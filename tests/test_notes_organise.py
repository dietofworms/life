"""Notes organising tools: labels, write gating, arguments and refusals (osascript faked)."""
import asyncio, os, secrets, sys, tempfile, time

os.environ["LIFE_STATE_DIR"] = tempfile.mkdtemp(prefix="life-notes-test-")
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken

from life import auth, jxa, notes, server

results = []
def check(name, cond):
    results.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name)

calls = []
def fake_run(script, _timeout=None, **args):
    calls.append((script, args)); return {"ok": True}
jxa.run = fake_run

auth.set_passphrase(secrets.token_urlsafe(16))
mcp = server.build_http(8798, "https://life.example.ts.net")
NEW = {"create_note_folder": "WRITE", "move_note": "WRITE", "move_notes": "WRITE", "delete_note": "DELETE",
       "delete_notes": "DELETE", "delete_note_folder": "DELETE"}

async def main():
    tools = {t.name: t for t in await mcp.list_tools()}
    for name, kind in NEW.items():
        a = tools[name].annotations
        check(f"{name} labelled {kind}", a.destructiveHint == (kind == "DELETE") and not a.readOnlyHint)
        check(f"{name} is a write tool", name in server.WRITE_TOOLS)

    await mcp.call_tool("move_note", {"note_id": "x-coredata://1", "folder": "Food"})
    s, a = calls[-1]
    check("move passes id and folder as args, not script text", a == {"id": "x-coredata://1", "folder": "Food", "account": None}
          and "x-coredata" not in s and "Notes.move" in s)
    await mcp.call_tool("delete_note", {"note_id": "x-coredata://2"})
    s, a = calls[-1]
    check("delete refuses notes already in Recently Deleted", "Notes.delete(n)" in s and "isRecentlyDeleted(c)" in s
          and s.index("isRecentlyDeleted(c)") < s.index("Notes.delete(n)"))
    await mcp.call_tool("delete_note_folder", {"folder": "nib"})
    s, a = calls[-1]
    check("folder delete refuses non-empty folders", "f.notes.length || f.folders.length" in s
          and s.index("not empty") < s.index("Notes.delete(f)"))
    await mcp.call_tool("create_note_folder", {"name": "Work", "account": "iCloud"})
    check("create folder passes account", calls[-1][1] == {"name": "Work", "account": "iCloud"})
    try:
        notes.create_folder("   "); ok = False
    except ValueError:
        ok = True
    check("blank folder name refused", ok)

    await mcp.call_tool("move_notes", {"note_ids": ["a", "b", "a", ""], "folder": "Food"})
    s, a = calls[-1]
    check("move_notes dedupes ids and passes them as args", a["ids"] == ["a", "b"] and "Notes.move" in s and "passwordProtected" in s)
    await mcp.call_tool("delete_notes", {"note_ids": ["c"]})
    s, a = calls[-1]
    check("delete_notes refuses Recently Deleted before deleting", a["ids"] == ["c"]
          and s.index("isRecentlyDeleted(n.container())") < s.index("Notes.delete(n)"))
    for bad in ([], [str(i) for i in range(notes.MAX_BULK + 1)]):
        try:
            notes.move_many(bad, "Food"); ok = False
        except ValueError:
            ok = True
        check(f"move_many refuses {len(bad)} ids", ok)

    n = len(calls)
    tok = AccessToken(token="t", client_id="c", scopes=[auth.SCOPE_READ], expires_at=int(time.time()) + 60)
    t = auth_context_var.set(AuthenticatedUser(tok))
    refused = 0
    for name, args in [("create_note_folder", {"name": "A"}), ("move_note", {"note_id": "x", "folder": "A"}),
                       ("delete_note", {"note_id": "x"}), ("delete_note_folder", {"folder": "A"}),
                       ("move_notes", {"note_ids": ["x"], "folder": "A"}), ("delete_notes", {"note_ids": ["x"]})]:
        try:
            await mcp.call_tool(name, args)
        except Exception as exc:
            refused += "read only" in str(exc)
    auth_context_var.reset(t)
    check("read-only connection can't call any of them", refused == 6 and len(calls) == n)

asyncio.run(main())
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
