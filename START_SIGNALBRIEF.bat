@echo off
setlocal
cd /d "%~dp0"
echo ==========================================
echo          SignalBrief News Website
echo ==========================================
if not exist ".venv\Scripts\python.exe" (
  echo Creating Python environment...
  py -m venv .venv
  if errorlevel 1 (
    echo Could not create the environment. Please install Python 3.10 or newer.
    pause
    exit /b 1
  )
)
echo Installing/checking required packages...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
  echo Package installation failed. Check your internet connection.
  pause
  exit /b 1
)
echo.
echo Starting SignalBrief...
echo Open http://127.0.0.1:5000 in Chrome.
echo Keep this window open while using the site.
echo.
".venv\Scripts\python.exe" app.py
pause
