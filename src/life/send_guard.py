"""Fail-closed checks before Life sends an email straight away (no review page).

`send_email` calls `SendGuard.check()` before it touches Mail. The send is refused
(SendRefused) unless all of these hold:

  * direct sending is on (`LIFE_DIRECT_SEND` is not 0/false/no)
  * every recipient (To, Cc and Bcc) is a known address: one you've sent mail to before
    (Mail's Sent mailboxes, last `LIFE_SEND_KNOWN_DAYS` days, default 365) or one allowed in
    `LIFE_SEND_ALLOW` (comma-separated addresses, or `@domain` for a whole domain)
  * fewer than `LIFE_SEND_MAX_PER_HOUR` direct sends (default 5) in the last hour

If the lookup of known addresses fails, the send is refused: it never fails open.
A refusal says to use `prepare_email_send`, whose review page needs the owner passphrase,
so a new recipient always gets a human look.

Every attempt is logged as one JSON line in `sends.log` in the state directory (time,
outcome, recipients, subject; never the body). The log also carries the hourly count across
restarts.

Why: an email Claude reads can carry instructions. If the same session can also send,
a prompt injection could mail your data to the attacker. Limiting sends to people you
already write to, and capping the rate, means a hijacked session can't reach a stranger.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Callable, Iterable

from . import jxa

log = logging.getLogger("life.send_guard")

HOUR = 60 * 60
KNOWN_CACHE_TTL = 60 * 60  # re-read Sent mailboxes at most hourly


class SendRefused(PermissionError):
    """The guard refused a direct send. The message says why and what to do instead."""


def _env_on(name: str, default: bool = True) -> bool:
    v = os.environ.get(name)
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() not in ("0", "false", "no", "off")


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def sent_addresses(days: int) -> set[str]:
    """Addresses in To/Cc of messages in every account's Sent mailbox(es) in the last `days` days."""
    rows = jxa.run("""
      const Mail = Application('Mail');
      const since = new Date(Date.now() - args.days * 86400000);
      const out = [];
      Mail.accounts().forEach(a => a.mailboxes().forEach(m => {
        if (!/^sent/i.test(m.name())) return;
        const set = m.messages.whose({dateSent: {'>': since}});
        if (!set.id().length) return;
        [set.toRecipients.address(), set.ccRecipients.address()].forEach(perMsg =>
          perMsg.forEach(addrs => addrs.forEach(x => out.push(x))));
      }));
      return out;
    """, days=max(1, min(days, 3650)))
    return {a.strip().lower() for a in (rows or []) if isinstance(a, str) and "@" in a}


class SendGuard:
    def __init__(
        self,
        state_dir: Path,
        lookup: Callable[[int], set[str]] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.log_file = Path(state_dir) / "sends.log"
        self._lookup = lookup or (lambda days: sent_addresses(days))  # late-bound so tests can stub it
        self._clock = clock
        self._known: set[str] = set()
        self._known_at = 0.0
        self._lock = threading.Lock()

    # --- settings (read on every call so a LaunchAgent change needs only a restart) ---

    @property
    def enabled(self) -> bool:
        return _env_on("LIFE_DIRECT_SEND", True)

    @property
    def max_per_hour(self) -> int:
        return max(0, _env_int("LIFE_SEND_MAX_PER_HOUR", 5))

    @staticmethod
    def _allowed() -> tuple[set[str], set[str]]:
        items = [x.strip().lower() for x in os.environ.get("LIFE_SEND_ALLOW", "").split(",") if x.strip()]
        return {x for x in items if not x.startswith("@")}, {x[1:] for x in items if x.startswith("@")}

    # --- checks ---

    def _known_addresses(self) -> set[str]:
        now = self._clock()
        if now - self._known_at > KNOWN_CACHE_TTL:
            self._known = self._lookup(_env_int("LIFE_SEND_KNOWN_DAYS", 365))
            self._known_at = now
        return self._known

    def _recent_sends(self) -> int:
        cutoff = self._clock() - HOUR
        n = 0
        try:
            with self.log_file.open() as f:
                for line in f:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("outcome") == "sent" and e.get("t", 0) > cutoff:
                        n += 1
        except FileNotFoundError:
            pass
        return n

    def _record(self, outcome: str, recipients: list[str], subject: str, reason: str = "") -> None:
        self.log_file.parent.mkdir(parents=True, exist_ok=True)
        entry = {"t": self._clock(), "outcome": outcome, "recipients": recipients,
                 "subject": subject[:200]}
        if reason:
            entry["reason"] = reason
        fd = os.open(self.log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as f:
            f.write(json.dumps(entry) + "\n")

    def _refuse(self, recipients: list[str], subject: str, reason: str) -> None:
        self._record("refused", recipients, subject, reason)
        log.warning("direct send refused: %s", reason)
        raise SendRefused(
            f"Not sent: {reason} Nothing was sent. Use prepare_email_send instead, so the owner "
            "can review it and enter their passphrase."
        )

    def check(self, to: Iterable[str], cc: Iterable[str] | None, bcc: Iterable[str] | None, subject: str) -> list[str]:
        """Raise SendRefused unless this send may go out now. Returns the recipients checked."""
        recipients = [a.strip().lower() for a in [*(to or []), *(cc or []), *(bcc or [])] if a and a.strip()]
        with self._lock:
            if not self.enabled:
                self._refuse(recipients, subject, "direct sending is turned off on this Mac (LIFE_DIRECT_SEND=0).")
            if not recipients:
                self._refuse(recipients, subject, "there are no recipients.")
            if self._recent_sends() >= self.max_per_hour:
                self._refuse(recipients, subject,
                             f"the limit of {self.max_per_hour} direct sends per hour is reached.")
            allowed, domains = self._allowed()
            try:
                known = self._known_addresses()
            except Exception as exc:  # noqa: BLE001 - fail closed on any lookup error
                log.exception("known-address lookup failed")
                self._refuse(recipients, subject, f"couldn't check past recipients ({type(exc).__name__}).")
            unknown = [a for a in recipients
                       if a not in known and a not in allowed and a.rsplit("@", 1)[-1] not in domains]
            if unknown:
                self._refuse(recipients, subject,
                             f"you haven't emailed {', '.join(unknown)} before.")
            return recipients

    def remember(self, recipients: Iterable[str]) -> None:
        """Add addresses the owner just approved on the review page, ahead of the next Sent re-read."""
        with self._lock:
            self._known |= {a.strip().lower() for a in recipients if a and a.strip()}

    def record_sent(self, recipients: list[str], subject: str) -> None:
        with self._lock:
            self._record("sent", recipients, subject)

    def record_failed(self, recipients: list[str], subject: str, error: str) -> None:
        with self._lock:
            self._record("failed", recipients, subject, error[:200])
