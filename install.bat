@echo off
rem AFK Clipper installer for Windows. Double-click it. It asks before installing anything.
rem NOTE: not tested on a real Windows PC yet. Tell the person who sent you this if something breaks.
setlocal EnableExtensions
cd /d "%~dp0"
if not exist "config.toml" copy /y "config.example.toml" "config.toml" >nul
echo.
echo === AFK Clipper setup ===
echo Folder: %CD%

rem --- Python 3.11+ ---
set "PY="
for %%P in ("py -3.13" "py -3.12" "py -3.11" "python") do (
  if not defined PY (
    %%~P -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1 && set "PY=%%~P"
  )
)
if not defined PY (
  echo.
  echo Python 3.11 or newer is missing. Will run: winget install -e --id Python.Python.3.12
  choice /M "Install Python 3.12 now"
  if errorlevel 2 goto :manual
  winget install -e --id Python.Python.3.12 || goto :manual
  echo Python installed. Close this window and double-click install.bat again so Windows finds it.
  pause & exit /b 0
)
echo Python: %PY%

rem --- ffmpeg with subtitle support (captions + hook text) ---
ffmpeg -hide_banner -filters 2>nul | findstr /C:" subtitles " >nul
if errorlevel 1 (
  echo.
  echo ffmpeg with subtitle support is missing. Will run: winget install -e --id Gyan.FFmpeg
  choice /M "Install ffmpeg now"
  if errorlevel 2 goto :manual
  winget install -e --id Gyan.FFmpeg || goto :manual
  echo ffmpeg installed. Close this window and double-click install.bat again so Windows finds it.
  pause & exit /b 0
)
echo ffmpeg: OK (subtitles supported)

rem --- Python packages ---
echo.
echo Installing Python packages (a few minutes the first time)...
if not exist ".venv\Scripts\python.exe" %PY% -m venv .venv || goto :fail
".venv\Scripts\python.exe" -m pip install -q --upgrade pip >nul 2>&1
".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || goto :fail

rem --- keys file ---
if not exist ".env" copy ".env.example" ".env" >nul && echo Created .env for your keys. Keep it private.
if not exist "clips" mkdir clips

rem --- desktop shortcut "AFK Clipper" ---
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s=(New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop')+'\AFK Clipper.lnk');" ^
  "$s.TargetPath='powershell.exe';" ^
  "$s.Arguments='-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File \"%~dp0launch.ps1\"';" ^
  "$s.WorkingDirectory='%~dp0'; $s.Description='Open AFK Clipper'; $s.Save()" && echo Made the "AFK Clipper" shortcut on your desktop.

echo.
echo Optional: AI editor (needs a Claude Pro or Max plan and Claude Code).
where claude >nul 2>&1
if errorlevel 1 (
  echo Claude Code is not installed. The clipper works without it. To add it, install Claude Code
  echo from claude.com/claude-code, then run "claude" once in a terminal and type /login.
) else (
  echo Claude Code found. If you haven't signed in: run "claude" in a terminal, type /login, then /exit.
)

echo.
echo === Done! ===
echo  1. Open AFK Clipper: double-click the "AFK Clipper" shortcut on your desktop.
echo  2. On the page that opens, add streamers under "Streamers" and press Start.
echo  3. Clips show up on the same page. Read README.md for the details.
pause
exit /b 0

:manual
echo Install it yourself (python.org / ffmpeg full build with libass), then run install.bat again.
pause & exit /b 1
:fail
echo Something went wrong (see above).
pause & exit /b 1
