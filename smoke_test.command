#!/bin/zsh
# Runs the smoke test from Terminal.app (which holds the Calendar/Reminders grant).
cd "$(dirname "$0")"
"$HOME/.local/bin/uv" run python scripts/smoke_test.py 2>&1 | tee "${SMOKE_OUT:-/dev/null}"
echo; echo "Done. You can close this window."
