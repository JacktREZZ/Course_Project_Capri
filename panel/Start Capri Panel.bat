@echo off
rem Opens the Capri control panel. The first run sets itself up (about a minute).
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo Setting up the Capri panel for the first time...
  python -m venv .venv
  if errorlevel 1 (
    echo.
    echo Python 3 was not found. Install it from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" in the installer, then run this again.
    pause
    exit /b 1
  )
  ".venv\Scripts\python.exe" -m pip install --quiet -r requirements.txt
  if errorlevel 1 (
    echo.
    echo Could not install the panel's requirements. Check your internet connection.
    pause
    exit /b 1
  )
)
start "" ".venv\Scripts\pythonw.exe" -m capri_panel
