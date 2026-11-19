@echo off
rem Double-click to get the newest version of AFK Clipper from GitHub. Your config.toml, .env and clips are never touched.
cd /d "%~dp0"
if not exist ".git" (echo This copy didn't come from GitHub, so it can't update itself. See CONTRIBUTING.md. & pause & exit /b 1)
git pull --ff-only || (echo. & echo Couldn't update automatically. Ask Claude: "update AFK Clipper from GitHub and keep my changes". & pause & exit /b 1)
if not exist "config.toml" copy /y "config.example.toml" "config.toml" >nul
if exist ".venv\Scripts\pip.exe" ".venv\Scripts\pip.exe" install -q -r requirements.txt
echo. & echo Up to date. If AFK Clipper is running, it uses the new version after its next restart.
pause
