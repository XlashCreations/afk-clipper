#!/usr/bin/env bash
# Double-click: starts the clipper in this Terminal window (you can watch its log) and opens the review page.
cd "$(dirname "$0")" || exit 1
if [ ! -x .venv/bin/python ]; then echo "Not installed yet: double-click install.command first."; read -r -p "Press Enter to close."; exit 1; fi
PORT="$(sed -n 's/^review_port *= *\([0-9][0-9]*\).*/\1/p' config.toml | head -1)"; PORT="${PORT:-8765}"
if pgrep -f "afkclipper run" >/dev/null; then
  echo "AFK Clipper is already running. Opening the review page."
  open "http://localhost:$PORT"; exit 0
fi
( for _ in $(seq 1 60); do
    c="$(curl -s -o /dev/null -m 2 -w '%{http_code}' "http://127.0.0.1:$PORT/api/control")"
    if [ -n "$c" ] && [ "$c" != "000" ]; then open "http://localhost:$PORT"; break; fi; sleep 1
  done ) &
echo "Starting AFK Clipper. Review page: http://localhost:$PORT  (close this window or press Ctrl+C twice to stop)"
exec /bin/bash ./start.sh
