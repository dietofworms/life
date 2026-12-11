#!/bin/zsh
# Builds ~/Applications/Life.app (ad-hoc signed). Rebuilding changes the code signature,
# so macOS may ask for Calendar/Reminders permission again afterwards.
set -euo pipefail
here=${0:A:h}; project=${here:h}
app="$HOME/Applications/Life.app"
rm -rf "$app"; mkdir -p "$app/Contents/MacOS"
cp "$here/Info.plist" "$app/Contents/Info.plist"
mkdir -p "$app/Contents/Resources" && cp "$project/assets/Life.icns" "$app/Contents/Resources/Life.icns"
clang -O2 -Wall -mmacosx-version-min=13.0 -DPROJECT_DIR="\"$project\"" -o "$app/Contents/MacOS/Life" "$here/launcher.c"
codesign --force --sign - --identifier local.life "$app"
codesign --verify --verbose=1 "$app"
echo "Built $app"
