#!/usr/bin/env bash
# Builds "AFK Clipper.app" for THIS install (it points at this folder), so it's made on your own Mac
# and opens without a download warning. Usage: ./make-app.sh [where to put the app]   (default: this folder)
DIR="$(cd "$(dirname "$0")" && pwd)"
DEST="${1:-$DIR}"
APP="$DEST/AFK Clipper.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>AFK Clipper</string>
  <key>CFBundleDisplayName</key><string>AFK Clipper</string>
  <key>CFBundleIdentifier</key><string>local.afkclipper.launcher</string>
  <key>CFBundleExecutable</key><string>AFK Clipper</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleIconFile</key><string>AFKClipper</string>
  <key>LSUIElement</key><true/>
</dict>
</plist>
PLIST
# the app just runs launch.sh from the install folder (quoted path, so spaces are fine)
printf '#!/bin/bash\nexec "%s/launch.sh"\n' "$DIR" > "$APP/Contents/MacOS/AFK Clipper"
[ -f "$DIR/assets/AFKClipper.icns" ] && cp "$DIR/assets/AFKClipper.icns" "$APP/Contents/Resources/AFKClipper.icns"
chmod +x "$APP/Contents/MacOS/AFK Clipper" "$DIR/launch.sh"
touch "$APP"                                   # refresh Finder / Dock icon cache for this app
echo "Made: $APP"
