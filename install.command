#!/usr/bin/env bash
# AFK Clipper installer for Mac. Double-click it (or run ./install.command). Safe to run again.
# It asks before installing anything on your Mac.
cd "$(dirname "$0")" || exit 1
[ -f config.toml ] || cp config.example.toml config.toml   # your own settings (never uploaded)
DIR="$(pwd)"
say() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ask() { read -r -p "$1 [y/N] " a; [[ "$a" =~ ^[Yy] ]]; }
pause_exit() { echo; read -r -p "Press Enter to close this window." _; exit "${1:-0}"; }

say "AFK Clipper setup"
echo "Folder: $DIR"

# --- Homebrew (only needed if Python or ffmpeg is missing) ------------------------------------
BREW=""
for b in /opt/homebrew/bin/brew /usr/local/bin/brew "$HOME/.homebrew/bin/brew" "$(command -v brew 2>/dev/null)"; do
  [ -n "$b" ] && [ -x "$b" ] && BREW="$b" && break
done
need_brew() {
  [ -n "$BREW" ] && return 0
  say "Homebrew is needed to install $1"
  echo "Homebrew is the standard free package manager for Mac (https://brew.sh). Installing it runs the"
  echo "official install script from brew.sh, which asks for your Mac password."
  if ask "Install Homebrew now?"; then
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" || pause_exit 1
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && BREW="$b" && break; done
    [ -n "$BREW" ] || { echo "Homebrew didn't install. Install it from https://brew.sh and run this again."; pause_exit 1; }
  else
    echo "OK. Install $1 yourself, then run this installer again."; pause_exit 1
  fi
}

# --- Python 3.11+ -------------------------------------------------------------------------------
PY=""
for p in python3.13 python3.12 python3.11 python3 /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null; then
    PY="$(command -v "$p")"; break
  fi
done
if [ -z "$PY" ]; then
  say "Python 3.11 or newer is missing"
  echo "Will run: brew install python@3.12"
  need_brew "Python"
  ask "Install Python 3.12 with Homebrew now?" || pause_exit 1
  "$BREW" install python@3.12 || pause_exit 1
  PY="$("$BREW" --prefix)/bin/python3.12"
fi
echo "Python: $PY ($("$PY" --version 2>&1))"

# --- ffmpeg with subtitle support (captions + hook text need libass) ------------------------------
has_subs() { [ -x "$1" ] && "$1" -hide_banner -filters 2>/dev/null | grep -q " subtitles "; }
FFDIR=""
for d in "$( [ -n "$BREW" ] && "$BREW" --prefix 2>/dev/null)/opt/ffmpeg-full/bin" /opt/homebrew/opt/ffmpeg-full/bin /usr/local/opt/ffmpeg-full/bin "$(dirname "$(command -v ffmpeg 2>/dev/null || echo /nonexistent/x)")"; do
  has_subs "$d/ffmpeg" && FFDIR="$d" && break
done
if [ -z "$FFDIR" ]; then
  say "ffmpeg with subtitle support is missing"
  echo "Captions and hook text need ffmpeg built with libass. Homebrew's \"ffmpeg-full\" has it"
  echo "(the plain \"ffmpeg\" formula does not). Will run: brew install ffmpeg-full"
  need_brew "ffmpeg"
  ask "Install ffmpeg-full with Homebrew now? (a few minutes)" || pause_exit 1
  "$BREW" install ffmpeg-full || pause_exit 1
  FFDIR="$("$BREW" --prefix)/opt/ffmpeg-full/bin"
  has_subs "$FFDIR/ffmpeg" || { echo "ffmpeg-full installed but has no subtitles filter?"; pause_exit 1; }
fi
echo "ffmpeg: $FFDIR/ffmpeg (subtitles OK)"

# --- Python packages -----------------------------------------------------------------------------
say "Installing Python packages (a few minutes the first time)"
[ -x .venv/bin/python ] || "$PY" -m venv .venv || pause_exit 1
if ! grep -q "AFK Clipper: ffmpeg" .venv/bin/activate; then
  printf '\n# AFK Clipper: ffmpeg with subtitle support first on PATH\nexport PATH="%s:$PATH"\n' "$FFDIR" >> .venv/bin/activate
fi
.venv/bin/python -m pip install -q --upgrade pip >/dev/null 2>&1
.venv/bin/python -m pip install -q -r requirements.txt || { echo "Installing packages failed (see above)."; pause_exit 1; }
echo "Packages installed."

# --- optional: tesseract (reads game banners like WASTED / MISSION PASSED to find action moments) -----
if ! command -v tesseract >/dev/null 2>&1 && [ -n "$BREW" ] && ! "$BREW" list tesseract >/dev/null 2>&1; then
  say "Optional: tesseract"
  echo "Lets the clipper read the game's own banners (WASTED, MISSION PASSED...) to find action moments."
  echo "Without it everything still works, from chat and audio only."
  ask "Install tesseract with Homebrew now?" && "$BREW" install tesseract
fi

# --- keys file -------------------------------------------------------------------------------------
if [ ! -f .env ]; then
  (umask 077; cp .env.example .env); chmod 600 .env
  echo "Created .env for your keys (only your user account can read it)."
fi
mkdir -p clips

# --- the app -------------------------------------------------------------------------------------
./make-app.sh "$DIR" >/dev/null && echo "Made AFK Clipper.app in this folder."

# --- optional: the AI editor (Claude picks and edits the best clips, on your own Claude plan) ------
say "Optional: AI editor (needs a Claude Pro or Max plan)"
if ./tools/claude --version >/dev/null 2>&1; then
  echo "Claude Code found: $(./tools/claude --version 2>/dev/null)"
  echo "If you haven't signed in yet: answer y, type /login, finish in the browser, then type /exit."
  ask "Open Claude Code now to sign in?" && ./tools/claude
else
  echo "Claude Code is not installed. The clipper works without it (no AI editor)."
  echo "To add it later: install the Claude desktop app (claude.ai/download) and open it once, or install"
  echo "Claude Code (claude.com/claude-code). Then run this installer again to sign in."
fi

say "Done!"
cat <<TXT
Next steps:
  1. Open AFK Clipper: double-click "AFK Clipper" in this folder (tip: drag it onto your Dock).
  2. On the page that opens, add the streamers you want under "Streamers" and press Start.
  3. Clips show up on the same page. Read README.md for the details.
  Optional: autostart-install.command makes it start every time you log in.
TXT
pause_exit 0
