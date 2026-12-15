"""delete_event: destructive label, read-only refusal, and occurrence handling (EventKit faked)."""
import asyncio, os, secrets, sys, tempfile, time
from datetime import datetime, timedelta

os.environ["LIFE_STATE_DIR"] = tempfile.mkdtemp(prefix="life-delete-test-")
import EventKit as EK
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.provider import AccessToken

from life import auth, eventkit_store, server

results = []
def check(name, cond):
    results.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name)

# ---- fake EventKit store: never touches the real Calendar ----
class Cal:
    def __init__(self, title="Work", writable=True): self._t, self._w = title, writable
    def title(self): return self._t
    def allowsContentModifications(self): return self._w

class Ev:
    def __init__(self, eid, start, repeats=False, cal=None):
        self.eid, self.s, self.rep, self.cal = eid, start, repeats, cal or Cal()
    def eventIdentifier(self): return self.eid
    def title(self): return "Standup"
    def startDate(self): return eventkit_store._to_nsdate(self.s)
    def endDate(self): return eventkit_store._to_nsdate(self.s + timedelta(minutes=15))
    def calendar(self): return self.cal
    def hasRecurrenceRules(self): return self.rep

class FakeEK:
    def __init__(self, events): self.events, self.removed = events, []
    def eventWithIdentifier_(self, eid): return next((e for e in self.events if e.eid == eid), None)
    def predicateForEventsWithStartDate_endDate_calendars_(self, s, e, cals): return (s.timeIntervalSince1970(), e.timeIntervalSince1970())
    def eventsMatchingPredicate_(self, p):
        return [e for e in self.events if p[0] <= e.startDate().timeIntervalSince1970() < p[1]]
    def removeEvent_span_commit_error_(self, ev, span, commit, err):
        self.removed.append((ev, span)); return True, None

def store_with(events):
    st = eventkit_store.Store.__new__(eventkit_store.Store)
    st.ek = FakeEK(events); st.ensure_access = lambda entity: None
    return st

def raises(fn):
    try: fn(); return False
    except (ValueError, PermissionError): return True

d0 = datetime(2026, 12, 22, 9, 0).astimezone()
single = Ev("one", d0)
occ = [Ev("rep", d0 + timedelta(days=i), repeats=True) for i in range(3)]
st = store_with([single, *occ])

check("unknown id refused", raises(lambda: st.delete_event("nope")) and not st.ek.removed)
check("repeating event without start refused", raises(lambda: st.delete_event("rep")) and not st.ek.removed)
check("start matching no occurrence refused", raises(lambda: st.delete_event("rep", d0 + timedelta(hours=3))) and not st.ek.removed)
check("single event with wrong start refused", raises(lambda: st.delete_event("one", d0 + timedelta(days=1))) and not st.ek.removed)
r = st.delete_event("rep", d0 + timedelta(days=1))
ev, span = st.ek.removed[-1]
check("repeating: deletes only the chosen occurrence", ev is occ[1] and span == EK.EKSpanThisEvent and r["deleted"] == "this occurrence")
st.delete_event("rep", d0 + timedelta(days=2), future=True)
check("future_occurrences uses the future span", st.ek.removed[-1] == (occ[2], EK.EKSpanFutureEvents))
r = st.delete_event("one")
check("single event deleted", st.ek.removed[-1] == (single, EK.EKSpanThisEvent) and r["deleted"] == "event" and r["title"] == "Standup")
ro = store_with([Ev("ro", d0, cal=Cal("Holidays", writable=False))])
check("read-only calendar refused", raises(lambda: ro.delete_event("ro")) and not ro.ek.removed)

# ---- MCP layer ----
auth.set_passphrase(secrets.token_urlsafe(16))
mcp = server.build_http(8798, "https://life.example.ts.net")
calls = []
class StubStore:
    def delete_event(self, *a): calls.append(a); return {"deleted": "event"}
server._store = StubStore()

async def main():
    tools = {t.name: t for t in await mcp.list_tools()}
    a = tools["delete_event"].annotations
    check("delete_event marked destructive, not read-only", a.destructiveHint and not a.readOnlyHint)
    check("arguments are event_id, start, future_occurrences",
          set(tools["delete_event"].inputSchema["properties"]) == {"event_id", "start", "future_occurrences"})
    check("delete_event counts as a write tool", "delete_event" in server.WRITE_TOOLS)
    await mcp.call_tool("delete_event", {"event_id": "x", "start": "2026-12-22T09:00"})
    check("passes id, parsed start and default False", calls == [("x", datetime(2026, 12, 22, 9, 0), False)])
    tok = AccessToken(token="t", client_id="c", scopes=[auth.SCOPE_READ], expires_at=int(time.time()) + 60)
    t = auth_context_var.set(AuthenticatedUser(tok))
    try:
        await mcp.call_tool("delete_event", {"event_id": "x"}); ok = False
    except Exception as exc:
        ok = "read only" in str(exc)
    auth_context_var.reset(t)
    check("read-only connection can't delete", ok and len(calls) == 1)

asyncio.run(main())
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
