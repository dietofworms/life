"""Owner-confirmed sending: nothing goes out without the owner passphrase in a same-origin POST from the review page."""
import os, secrets, sys, tempfile

os.environ["LIFE_STATE_DIR"] = tempfile.mkdtemp(prefix="life-send-test-")
from starlette.testclient import TestClient

from life import auth, mail, server

ORIGIN = "https://life.example.ts.net"
sent = []
mail.send_now = lambda *a, **k: sent.append(a)  # stub: never touch Mail.app in tests
PASS = secrets.token_urlsafe(16)
auth.set_passphrase(PASS)
app = server.build_http(8799, ORIGIN).streamable_http_app()
confirm = next(r for r in app.routes if getattr(r, "path", "") == "/send/{token}").endpoint.__self__

results = []
def check(name, cond):
    results.append(bool(cond)); print(("PASS " if cond else "FAIL ") + name)

c = TestClient(app, base_url=ORIGIN)
try:
    confirm.park(["not-an-email"], "s", "b"); check("invalid address rejected", False)
except ValueError:
    check("invalid address rejected", True)

park = confirm.park(["a@example.com"], "<script>alert(1)</script>", "Hi\n<b>there</b>", cc=["c@example.com"])
token = park["review_url"].rsplit("/", 1)[1]
check("park returns review url, not sent", park["status"] == "awaiting_owner_confirmation" and not sent)

r = c.get(f"/send/{token}")
check("review page shows email, escaped", r.status_code == 200 and "&lt;script&gt;" in r.text and "<script>alert" not in r.text and "c@example.com" in r.text)
check("review page has strict CSP", "default-src 'none'" in r.headers["content-security-policy"])
check("viewing does not send", not sent)

r = c.post(f"/send/{token}", data={"action": "send"})
check("POST without Origin refused", r.status_code == 403 and not sent)
r = c.post(f"/send/{token}", data={"action": "send", "passphrase": PASS}, headers={"Origin": "null"})
check("POST with Origin null and no fetch metadata refused", r.status_code == 403 and not sent)
r = c.post(f"/send/{token}", data={"action": "send", "passphrase": PASS}, headers={"Origin": "null", "Sec-Fetch-Site": "cross-site"})
check("POST with Origin null from cross-site refused", r.status_code == 403 and not sent)
r = c.post(f"/send/{token}", data={"action": "send", "passphrase": PASS}, headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "same-origin"})
check("foreign Origin refused even with same-origin metadata", r.status_code == 403 and not sent)
r = c.get(f"/send/{token}")
check("review page referrer policy keeps Origin (not no-referrer)", r.headers.get("referrer-policy") == "same-origin")
r = c.post(f"/send/{token}", data={"action": "send", "passphrase": "wrong guess"}, headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"})
check("iPhone-style POST (Origin null, same-origin) reaches passphrase check", r.status_code == 401 and not sent)
r = c.post(f"/send/{token}", data={"action": "send"}, headers={"Origin": "https://evil.example"})
check("POST from foreign Origin refused", r.status_code == 403 and not sent)
check("review page asks for the passphrase", 'name="passphrase"' in c.get(f"/send/{token}").text)
r = c.post(f"/send/{token}", data={"action": "send"}, headers={"Origin": ORIGIN})
check("Send without passphrase refused (link alone is not enough)", r.status_code == 401 and not sent)
r = c.post(f"/send/{token}", data={"action": "send", "passphrase": "wrong guess"}, headers={"Origin": ORIGIN})
check("Send with wrong passphrase refused", r.status_code == 401 and not sent and "Wrong passphrase" in r.text)
r = c.post(f"/send/{token}", data={"action": "send", "passphrase": PASS}, headers={"Origin": ORIGIN})
check("Send with passphrase sends exactly once", r.status_code == 200 and len(sent) == 1 and sent[0][0] == ["a@example.com"])
r = c.post(f"/send/{token}", data={"action": "send", "passphrase": PASS}, headers={"Origin": ORIGIN})
check("token is single use", r.status_code == 404 and len(sent) == 1)

t2 = confirm.park(["b@example.com"], "s", "b")["review_url"].rsplit("/", 1)[1]
r = c.post(f"/send/{t2}", data={"action": "cancel"}, headers={"Origin": ORIGIN})
check("cancel sends nothing", r.status_code == 200 and len(sent) == 1)
check("cancelled token gone", c.get(f"/send/{t2}").status_code == 404)
check("unknown token 404", c.get(f"/send/{secrets.token_urlsafe(32)}").status_code == 404)

t4 = confirm.park(["e@example.com"], "s", "b")["review_url"].rsplit("/", 1)[1]
r = c.post(f"/send/{t4}", data={"action": "send", "passphrase": PASS}, headers={"Origin": "null", "Sec-Fetch-Site": "same-origin"})
check("iPhone-style POST with passphrase sends", r.status_code == 200 and len(sent) == 2 and sent[1][0] == ["e@example.com"])

t3 = confirm.park(["d@example.com"], "s", "b")["review_url"].rsplit("/", 1)[1]
for _ in range(2):  # 3 wrong so far + 2 = 5 failures: the shared lockout kicks in
    c.post(f"/send/{t3}", data={"action": "send", "passphrase": "nope"}, headers={"Origin": ORIGIN})
r = c.post(f"/send/{t3}", data={"action": "send", "passphrase": PASS}, headers={"Origin": ORIGIN})
check("lockout after 5 wrong passphrases blocks even the right one", r.status_code == 429 and len(sent) == 2)

print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
