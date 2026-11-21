@echo off
rem Runs LinkedIn Clipper with its own Python (made by setup.bat). Example: clip run
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Not set up yet: double-click setup.bat first
  exit /b 1
)
.venv\Scripts\python.exe -m bizclip %*
