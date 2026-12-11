#!/bin/zsh
# Double-click (or `open authorize.command`) to run the permission request from Terminal.app,
# which is allowed to show the Calendar/Reminders prompts.
cd "$(dirname "$0")"
"$HOME/.local/bin/uv" run life-authorize
echo; echo "Done. You can close this window."
