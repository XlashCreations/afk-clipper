#!/usr/bin/env bash
# Double-click: quits this AFK Clipper completely (to just pause clipping, use Stop clipping on the review page).
cd "$(dirname "$0")" || exit 1
DIR="$(pwd)"
if launchctl print "gui/$(id -u)/com.afkclipper" >/dev/null 2>&1; then
  echo "Launch at login is on, so it will restart. To stop it for good, run autostart-uninstall.command."
fi
mine() {   # clipper processes started from THIS folder only
  for p in $(pgrep -f "afkclipper run|start.sh" 2>/dev/null); do
    [ "$(lsof -p "$p" -a -d cwd -Fn 2>/dev/null | sed -n 's/^n//p')" = "$DIR" ] && echo "$p"
  done
}
P="$(mine)"
if [ -z "$P" ]; then echo "AFK Clipper wasn't running."; exit 0; fi
kill $(for p in $P; do ps -o command= -p "$p" | grep -q start.sh && echo "$p"; done) 2>/dev/null
kill -INT $P 2>/dev/null; echo "Stopping AFK Clipper..."
sleep 4; P="$(mine)"; [ -n "$P" ] && kill $P 2>/dev/null; echo "Stopped."
