#!/bin/zsh
# Choose the owner passphrase you'll type on the sign-in page when connecting a client.
cd "$(dirname "$0")"
"$HOME/.local/bin/uv" run life-passphrase
echo; echo "Done. You can close this window."
