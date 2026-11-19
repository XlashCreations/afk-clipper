@echo off
rem Runs the clipper in this window and restarts it if it crashes. Keys come from .env.
cd /d "%~dp0"
if not exist "config.toml" copy /y "config.example.toml" "config.toml" >nul
if not exist ".venv\Scripts\python.exe" (echo Not installed yet: double-click install.bat first. & pause & exit /b 1)
:loop
".venv\Scripts\python.exe" -m afkclipper run
echo Clipper stopped. Restarting in 10 seconds (close this window to quit)...
timeout /t 10 >nul
goto loop
