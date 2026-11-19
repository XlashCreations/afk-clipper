#!/usr/bin/env bash
# Double-click to get the newest version of AFK Clipper from GitHub.
# Your settings (config.toml), keys (.env) and clips are never touched.
cd "$(dirname "$0")" || exit 1
if [ ! -d .git ]; then
  echo "This copy didn't come from GitHub, so it can't update itself."
  echo "Get it with:  git clone <the repo link>   (see CONTRIBUTING.md)"; read -r -p "Press Enter to close."; exit 1
fi
before="$(git rev-parse HEAD)"
git pull --ff-only || { echo; echo "Couldn't update automatically (you probably changed a file yourself)."; echo "Ask Claude: \"update AFK Clipper from GitHub and keep my changes\"."; read -r -p "Press Enter to close."; exit 1; }
[ -f config.toml ] || cp config.example.toml config.toml
if [ -x .venv/bin/pip ] && ! git diff --quiet "$before" HEAD -- requirements.txt; then
  echo "Installing new Python packages..."; .venv/bin/pip install -q -r requirements.txt
fi
echo; echo "Up to date: $(git log -1 --format='%h %s')"
echo "If AFK Clipper is running, it uses the new version after its next restart."
read -r -p "Press Enter to close."
