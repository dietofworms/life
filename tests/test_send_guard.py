"""Direct sends fail closed: unknown recipients, rate limit, a broken lookup and the off switch all refuse."""
import os, sys, tempfile

state = tempfile.mkdtemp(prefix="life-guard-test-")
for k in ("LIFE_DIRECT_SEND", "LIFE_SEND_ALLOW", "LIFE_SEND_MAX_PER_HOUR"):
    os.environ.pop(k, None)
from life.send_guard import SendGuard, SendRefused

results = []
def check(name, cond):
    results.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name)

def refused(guard, *args):
    try:
        guard.check(*args); return False
    except SendRefused:
        return True

now = [1_000_000.0]
lookups = []
def lookup(days):
    lookups.append(days); return {"friend@example.com", "mum@example.org"}
g = SendGuard(state, lookup=lookup, clock=lambda: now[0])

check("known recipient allowed", g.check(["Friend@Example.com"], None, None, "hi") == ["friend@example.com"])
check("unknown To refused", refused(g, ["stranger@evil.example"], None, None, "x"))
check("unknown Bcc refused", refused(g, ["friend@example.com"], None, ["stranger@evil.example"], "x"))
check("unknown Cc refused", refused(g, ["friend@example.com"], ["stranger@evil.example"], None, "x"))
check("no recipients refused", refused(g, [], None, None, "x"))
check("sent mailboxes read once per hour", len(lookups) == 1)

os.environ["LIFE_SEND_ALLOW"] = "boss@work.example,@nib.example"
check("allowlisted address allowed", g.check(["boss@work.example"], None, None, "x"))
check("allowlisted domain allowed", g.check(["anyone@nib.example"], None, None, "x"))
check("look-alike domain refused", refused(g, ["anyone@evil-nib.example"], None, None, "x"))
os.environ.pop("LIFE_SEND_ALLOW")

g.remember(["new@example.net"])
check("address approved on review page remembered", g.check(["new@example.net"], None, None, "x"))

os.environ["LIFE_SEND_MAX_PER_HOUR"] = "2"
g.record_sent(["friend@example.com"], "one")
g.record_sent(["friend@example.com"], "two")
check("rate limit refuses the third send in an hour", refused(g, ["friend@example.com"], None, None, "three"))
now[0] += 3601
check("rate limit resets after an hour", g.check(["friend@example.com"], None, None, "four"))
g2 = SendGuard(state, lookup=lookup, clock=lambda: now[0] - 3601)
check("rate limit survives a restart (read from sends.log)", refused(g2, ["friend@example.com"], None, None, "x"))
os.environ.pop("LIFE_SEND_MAX_PER_HOUR")

def broken(days): raise RuntimeError("Mail not running")
check("lookup failure refuses (fail closed)", refused(SendGuard(state, lookup=broken), ["friend@example.com"], None, None, "x"))

os.environ["LIFE_DIRECT_SEND"] = "0"
check("off switch refuses", refused(g, ["friend@example.com"], None, None, "x"))
os.environ.pop("LIFE_DIRECT_SEND")

log = open(os.path.join(state, "sends.log")).read()
check("log records refusals and sends", '"refused"' in log and '"sent"' in log)
check("log never holds a body field", '"body"' not in log)
check("log file is private (0600)", oct(os.stat(os.path.join(state, "sends.log")).st_mode & 0o777) == "0o600")

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
