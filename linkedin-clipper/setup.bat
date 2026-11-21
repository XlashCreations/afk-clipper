@echo off
rem One-time setup on Windows. Double-click it.
cd /d "%~dp0"
echo Setting up LinkedIn Clipper...
where python >nul 2>nul || (
  winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
  echo Python installed. Close this window and double-click setup.bat again.
  pause
  exit /b
)
where ffmpeg >nul 2>nul || (
  winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
  echo ffmpeg installed. Close this window and double-click setup.bat again.
  pause
  exit /b
)
if not exist .venv python -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip -q
.venv\Scripts\python.exe -m pip install -r requirements.txt -q
if not exist config.toml copy config.example.toml config.toml >nul
echo.
.venv\Scripts\python.exe -m bizclip check
echo.
echo Done. Open config.toml to add your name and colors, then ask Claude: "run the LinkedIn clipper".
pause
