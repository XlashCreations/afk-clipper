#!/usr/bin/env bash
# Optional: start AFK Clipper automatically when you log in, keep it running, keep the Mac awake while it runs.
cd "$(dirname "$0")" || exit 1
DIR="$(pwd)"; LABEL="com.afkclipper"; PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
echo "This makes AFK Clipper start every time you log in to this Mac, restart if it crashes, and keep the"
echo "Mac from sleeping while it runs (caffeinate; system sleep only blocked on the power adapter)."
echo "It creates: $PLIST"
read -r -p "Turn on launch at login? [y/N] " a; [[ "$a" =~ ^[Yy] ]] || { echo "Nothing changed."; exit 0; }
[ -x .venv/bin/python ] || { echo "Run install.command first."; exit 1; }
FF="$(brew --prefix 2>/dev/null)/opt/ffmpeg-full/bin"
esc() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }
mkdir -p "$HOME/Library/LaunchAgents" clips
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array>
    <string>/bin/bash</string><string>-c</string>
    <string>source .venv/bin/activate &amp;&amp; { /usr/bin/caffeinate -is -w \$\$ &amp; } ; exec python -m afkclipper run</string>
  </array>
  <key>WorkingDirectory</key><string>$(esc "$DIR")</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>$(esc "$DIR/.venv/bin:$FF:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin")</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>RunAtLoad</key><true/><key>KeepAlive</key><true/><key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$(esc "$DIR/clips/launchd.log")</string>
  <key>StandardErrorPath</key><string>$(esc "$DIR/clips/launchd.log")</string>
</dict></plist>
PL
plutil -lint "$PLIST" >/dev/null || { echo "Something went wrong writing $PLIST"; exit 1; }
pkill -f "$DIR/start.sh" 2>/dev/null; pkill -INT -f "afkclipper run" 2>/dev/null; sleep 3
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null
launchctl bootstrap "gui/$(id -u)" "$PLIST" && echo "Done. AFK Clipper now starts at login. Turn off: autostart-uninstall.command"
