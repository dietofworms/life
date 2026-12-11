#!/bin/zsh
# Installs/reloads the LaunchAgent that keeps the HTTP server running on 127.0.0.1:8765.
# Usage: macos/install_agent.sh [https://public-origin]    (omit the URL for local-only)
#        Other LIFE_* settings are read from config.env next to the project (see config.example.env).
#        macos/install_agent.sh --uninstall
set -euo pipefail
label=local.life
plist="$HOME/Library/LaunchAgents/$label.plist"
logdir="$HOME/Library/Logs/life"
uid=$(id -u)
launchctl bootout "gui/$uid/$label" 2>/dev/null || true
for _ in {1..20}; do launchctl print "gui/$uid/$label" >/dev/null 2>&1 || break; sleep 0.5; done  # wait for unload
if [[ "${1:-}" == "--uninstall" ]]; then rm -f "$plist"; echo "Uninstalled."; exit 0; fi
here=${0:A:h}; project=${here:h}
typeset -A cfg
if [[ -f "$project/config.env" ]]; then
  while IFS='=' read -r k v; do
    [[ "$k" == LIFE_* && -n "$v" ]] && cfg[$k]=$v
  done < <(grep -E '^LIFE_[A-Z_]+=' "$project/config.env")
fi
public_url=${1:-${cfg[LIFE_PUBLIC_URL]:-}}
[[ -n "$public_url" ]] && cfg[LIFE_PUBLIC_URL]=$public_url
if [[ ! -f "$HOME/Library/Application Support/life/passphrase.json" ]]; then
  echo "Set a passphrase first: open set_passphrase.command"; exit 1
fi
mkdir -p "$logdir" "${plist:h}"; chmod 700 "$logdir"
env_xml=""
if (( ${#cfg} )); then
  env_xml="<key>EnvironmentVariables</key><dict>"
  for k v in ${(kv)cfg}; do env_xml+="<key>$k</key><string>$v</string>"; done
  env_xml+="</dict>"
fi
cat > "$plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$label</string>
  <key>ProgramArguments</key><array>
    <string>$HOME/Applications/Life.app/Contents/MacOS/Life</string><string>http</string>
  </array>
  <key>AssociatedBundleIdentifiers</key><string>local.life</string>
  $env_xml
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>10</integer>
  <key>StandardOutPath</key><string>$logdir/server.log</string>
  <key>StandardErrorPath</key><string>$logdir/server.log</string>
</dict></plist>
PLIST
for attempt in 1 2 3; do
  launchctl bootstrap "gui/$uid" "$plist" && break
  (( attempt == 3 )) && exit 1; sleep 2
done
echo "Loaded $label (public URL: ${public_url:-none, local only}). Log: $logdir/server.log"
