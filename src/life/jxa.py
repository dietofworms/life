"""Run JavaScript-for-Automation scripts safely.

Arguments travel as one JSON string in argv (never interpolated into script text), and the
script returns JSON. macOS attributes the Apple Events to the responsible app (Life.app), so
the first call to each target app shows a one-time "Life wants to control <App>" prompt.
"""

from __future__ import annotations

import json
import subprocess

TIMEOUT = 90


class AutomationError(RuntimeError):
    pass


def run(script: str, *, _timeout: int = TIMEOUT, **args) -> object:
    wrapped = f"""
function run(argv) {{
  const args = JSON.parse(argv[0]);
  const result = (function(args) {{ {script} }})(args);
  return JSON.stringify(result === undefined ? null : result);
}}"""
    try:
        p = subprocess.run(
            ["/usr/bin/osascript", "-l", "JavaScript", "-e", wrapped, json.dumps(args)],
            capture_output=True, text=True, timeout=_timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise AutomationError("Timed out talking to the app (is a dialog open on the Mac?)") from exc
    if p.returncode != 0:
        err = p.stderr.strip()
        if "-1743" in err or "Not authorized" in err:
            raise AutomationError(
                "Life isn't allowed to control this app. Enable it in System Settings → "
                "Privacy & Security → Automation → Life."
            )
        raise AutomationError(err or f"osascript exited with {p.returncode}")
    out = p.stdout.strip()
    return json.loads(out) if out else None
