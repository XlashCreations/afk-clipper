#!/usr/bin/env bash
cd "$(dirname "$0")"
[ -f config.toml ] || cp config.example.toml config.toml
[ -f .venv/bin/activate ] && source .venv/bin/activate
while true; do
  python3 -m afkclipper run
  echo "Clipper stopped. Restarting in 10 seconds (Ctrl+C twice to quit)..."
  sleep 10
done
