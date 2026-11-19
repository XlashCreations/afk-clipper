#!/usr/bin/env bash
# Opens AFK Clipper (used by "AFK Clipper.app"):
#   1. if the review window is already open in Chrome, just brings it to the front
#   2. otherwise starts the clipper if needed (through the background job com.afkclipper when it is set up,
#      never a second copy), waits for the review page, and opens it in its own window
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1
PORT="$(sed -n 's/^review_port *= *\([0-9][0-9]*\).*/\1/p' config.toml 2>/dev/null | head -1)"
PORT="${PORT:-8765}"
URL="http://localhost:$PORT"
LABEL="com.afkclipper"
UIDN="$(id -u)"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

page_up() {   # any HTTP answer counts (401 = up but password-protected)
  local code
  code="$(curl -s -o /dev/null -m 2 -w '%{http_code}' "http://127.0.0.1:$PORT/api/control" 2>/dev/null)"
  [ -n "$code" ] && [ "$code" != "000" ]
}
notify() { osascript -e "display notification \"$1\" with title \"AFK Clipper\"" >/dev/null 2>&1 || true; }

focus_existing() {   # bring an already-open review window to the front (only if Chrome is running)
  pgrep -xq "Google Chrome" || return 1
  [ "$(osascript 2>/dev/null <<OSA
tell application "Google Chrome"
  repeat with w in windows
    repeat with t in tabs of w
      if (URL of t) starts with "$URL" or (URL of t) starts with "http://127.0.0.1:$PORT" then
        set index of w to 1
        activate
        return "found"
      end if
    end repeat
  end repeat
end tell
return "none"
OSA
)" = "found" ]
}

if ! page_up; then
  notify "Starting the clipper..."
  if launchctl print "gui/$UIDN/$LABEL" >/dev/null 2>&1; then
    launchctl kickstart "gui/$UIDN/$LABEL" >/dev/null 2>&1          # the background job (no second copy)
  elif [ -f "$PLIST" ]; then
    launchctl bootstrap "gui/$UIDN" "$PLIST" >/dev/null 2>&1          # set up but not loaded: load it
  elif ! pgrep -f "afkclipper run" >/dev/null 2>&1; then
    if [ ! -x .venv/bin/python ]; then
      osascript -e 'display alert "AFK Clipper is not installed yet" message "Double-click install.command in the AFK Clipper folder first."' >/dev/null 2>&1
      exit 1
    fi
    mkdir -p clips
    nohup /bin/bash ./start.sh >> clips/console.log 2>&1 &
  fi
  for _ in $(seq 1 60); do page_up && break; sleep 1; done
  if ! page_up; then
    osascript -e "display alert \"AFK Clipper didn't start\" message \"Check the log: $DIR/clips/afkclipper.log\"" >/dev/null 2>&1
    exit 1
  fi
fi

focus_existing && exit 0
if [ -d "/Applications/Google Chrome.app" ] || [ -d "$HOME/Applications/Google Chrome.app" ]; then
  open -na "Google Chrome" --args --app="$URL"
else
  open "$URL"
fi
