"""complete_reminder and update_reminder: labels, read-only gating, partial updates and refusals (EventKit faked)."""
import asyncio, os, secrets, sys, tempfile, time
from datetime import datetime

os.environ["LIFE_STATE_DIR"] = tempfile.mkdtemp(prefix="life-reminders-test-")
import EventKit as EK
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken

from life import auth, eventkit_store, server

results = []
def check(name, cond):
    results.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name)

# ---- fake EventKit store: never touches the real Reminders ----
class Cal:
    def __init__(self, title="Inbox", writable=True): self._t, self._w = title, writable
    def title(self): return self._t
    def allowsContentModifications(self): return self._w

class Alarm:
    def __init__(self, absolute): self.abs = absolute
    def absoluteDate(self): return self.abs

class Rem:
    def __init__(self, rid, cal=None, repeats=False, due=None):
        self.rid, self.cal, self.rep = rid, cal or Cal(), repeats
        self._title, self._notes, self._prio, self._done = "Buy milk", "2 litres", 5, False
        self._due = eventkit_store._to_components(due, False) if due else None
        self._alarms = [Alarm(eventkit_store._to_nsdate(due)), Alarm(None)] if due else []
    def isKindOfClass_(self, cls): return cls is EK.EKReminder
    def calendarItemIdentifier(self): return self.rid
    def title(self): return self._title
    def setTitle_(self, t): self._title = t
    def notes(self): return self._notes
    def setNotes_(self, n): self._notes = n
    def priority(self): return self._prio
    def setPriority_(self, p): self._prio = p
    def isCompleted(self): return self._done
    def setCompleted_(self, c): self._done = c
    def dueDateComponents(self): return self._due
    def setDueDateComponents_(self, c): self._due = c
    def alarms(self): return list(self._alarms)
    def addAlarm_(self, a): self._alarms.append(a)
    def removeAlarm_(self, a): self._alarms.remove(a)
    def calendar(self): return self.cal
    def setCalendar_(self, c): self.cal = c
    def hasRecurrenceRules(self): return self.rep

class Event:
    def isKindOfClass_(self, cls): return False

class NSErr:
    def __init__(self, code): self._c = code
    def code(self): return self._c

class FakeEK:
    def __init__(self, items, cals): self.items, self.cals, self.saved, self.resets, self.fail = items, cals, [], 0, None
    def calendarItemWithIdentifier_(self, rid): return self.items.get(rid)
    def calendarsForEntityType_(self, entity): return self.cals
    def defaultCalendarForNewReminders(self): return self.cals[0]
    def reset(self): self.resets += 1
    def saveReminder_commit_error_(self, r, commit, err):
        if self.fail is not None: return False, NSErr(self.fail)
        self.saved.append(r); return True, None

def raises(fn):
    try: fn(); return False
    except (ValueError, PermissionError): return True

due0 = datetime(2026, 12, 30, 9, 0).astimezone()
inbox, home, shared = Cal("Inbox"), Cal("Home"), Cal("Shared", writable=False)
rems = {"r1": Rem("r1", inbox, due=due0), "rep": Rem("rep", inbox, repeats=True, due=due0),
        "ro": Rem("ro", shared), "ev": Event()}
st = eventkit_store.Store.__new__(eventkit_store.Store)
st.ek = FakeEK(rems, [inbox, home, shared]); st.ensure_access = lambda entity: None

# complete
check("complete: unknown id refused", raises(lambda: st.complete_reminder("nope")) and not st.ek.saved)
check("complete: an event id refused", raises(lambda: st.complete_reminder("ev")) and not st.ek.saved)
check("complete: read-only list refused", raises(lambda: st.complete_reminder("ro")) and not st.ek.saved)
r = st.complete_reminder("r1")
check("complete marks done and saves", r["completed"] and rems["r1"]._done and st.ek.saved == [rems["r1"]])
r = st.complete_reminder("r1", completed=False)
check("completed=False marks it not done again", not r["completed"] and not rems["r1"]._done)
check("result reports repeats", st.complete_reminder("rep", False)["repeats"] is True)

# update: only given fields change
st.ek.saved.clear()
before = rems["r1"]
r = st.update_reminder("r1", title="Buy oat milk")
check("update title only: other fields untouched",
      r["title"] == "Buy oat milk" and r["notes"] == "2 litres" and r["priority"] == 5 and r["list"] == "Inbox"
      and r["due"] == eventkit_store._from_components(eventkit_store._to_components(due0, False)) and len(before._alarms) == 2)
new_due = datetime(2027, 1, 2, 14, 30)
r = st.update_reminder("r1", due=new_due)
abs_alarms = [a for a in before._alarms if a.absoluteDate() is not None]
check("new due moves the absolute alarm and keeps the relative one",
      r["due"].startswith("2027-01-02T14:30") and len(abs_alarms) == 1 and len(before._alarms) == 2
      and abs(abs_alarms[0].absoluteDate().timeIntervalSince1970() - eventkit_store._to_nsdate(new_due).timeIntervalSince1970()) < 1)
r = st.update_reminder("r1", due=datetime(2027, 1, 3), due_all_day=True)
check("all-day due has no time and no absolute alarm",
      r["due"].startswith("2027-01-03T00:00") and not [a for a in before._alarms if a.absoluteDate() is not None])
r = st.update_reminder("r1", clear_due=True)
check("clear_due removes the due date", r["due"] is None)
r = st.update_reminder("r1", notes="", priority=1, list_name="Home")
check("notes cleared, priority and list changed", r["notes"] is None and r["priority"] == 1 and r["list"] == "Home")
check("each update saved once", len(st.ek.saved) == 5)
n = len(st.ek.saved)
check("due and clear_due together refused", raises(lambda: st.update_reminder("r1", due=new_due, clear_due=True)))
check("empty title refused", raises(lambda: st.update_reminder("r1", title="  ")))
check("priority out of range refused", raises(lambda: st.update_reminder("r1", priority=10)))
check("unknown list refused", raises(lambda: st.update_reminder("r1", list_name="Nowhere")))
check("move into a read-only list refused", raises(lambda: st.update_reminder("r1", list_name="Shared")))
check("edit in a read-only list refused", raises(lambda: st.update_reminder("ro", title="x")))
check("clearing due on a repeating reminder refused", raises(lambda: st.update_reminder("rep", clear_due=True)))
check("refusals change and save nothing", len(st.ek.saved) == n and rems["r1"].title() == "Buy oat milk"
      and rems["r1"].cal is home and rems["rep"]._due is not None)

st.ek.fail = -3002
try:
    st.update_reminder("r1", list_name="Inbox"); msg = ""
except ValueError as e:
    msg = str(e)
check("a move Reminders refuses gives a clear error and resets the store", "move it in the Reminders app" in msg and st.ek.resets == 1)
st.ek.fail = 1
try:
    st.complete_reminder("r1"); ok = False
except RuntimeError:
    ok = st.ek.resets == 2
check("any failed save resets the store", ok)
st.ek.fail = None

# ---- MCP layer ----
auth.set_passphrase(secrets.token_urlsafe(16))
mcp = server.build_http(8798, "https://life.example.ts.net")
calls = []
class StubStore:
    def complete_reminder(self, *a): calls.append(("complete", a)); return {}
    def update_reminder(self, *a): calls.append(("update", a)); return {}
server._store = StubStore()

async def main():
    tools = {t.name: t for t in await mcp.list_tools()}
    for name in ("complete_reminder", "update_reminder"):
        a = tools[name].annotations
        check(f"{name} is a non-destructive write", not a.readOnlyHint and not a.destructiveHint)
        check(f"{name} counts as a write tool", name in server.WRITE_TOOLS)
    check("update_reminder arguments",
          set(tools["update_reminder"].inputSchema["properties"]) ==
          {"reminder_id", "title", "due", "clear_due", "notes", "priority", "list_name"})
    await mcp.call_tool("complete_reminder", {"reminder_id": "x"})
    await mcp.call_tool("complete_reminder", {"reminder_id": "x", "completed": False})
    check("complete passes id and completed", calls == [("complete", ("x", True)), ("complete", ("x", False))])
    await mcp.call_tool("update_reminder", {"reminder_id": "x", "priority": 9})
    check("unpassed fields reach the store as None",
          calls[-1] == ("update", ("x", None, None, False, False, None, 9, None)))
    await mcp.call_tool("update_reminder", {"reminder_id": "x", "due": "2027-01-05"})
    check("bare date is all-day", calls[-1] == ("update", ("x", None, datetime(2027, 1, 5), True, False, None, None, None)))
    await mcp.call_tool("update_reminder", {"reminder_id": "x", "due": "2027-01-05T08:15", "notes": ""})
    check("timed due and empty notes pass through",
          calls[-1] == ("update", ("x", None, datetime(2027, 1, 5, 8, 15), False, False, "", None, None)))
    tok = AccessToken(token="t", client_id="c", scopes=[auth.SCOPE_READ], expires_at=int(time.time()) + 60)
    t = auth_context_var.set(AuthenticatedUser(tok))
    n = len(calls)
    for name, args in (("complete_reminder", {"reminder_id": "x"}), ("update_reminder", {"reminder_id": "x", "title": "y"})):
        try:
            await mcp.call_tool(name, args); ok = False
        except Exception as exc:
            ok = "read only" in str(exc)
        check(f"read-only connection can't call {name}", ok and len(calls) == n)
    from mcp.types import ListToolsRequest
    res = await mcp._mcp_server.request_handlers[ListToolsRequest](ListToolsRequest(method="tools/list"))
    listed = {x.name for x in res.root.tools}
    check("read-only connection doesn't see them", not listed & {"complete_reminder", "update_reminder"} and "list_reminders" in listed)
    auth_context_var.reset(t)

asyncio.run(main())
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
