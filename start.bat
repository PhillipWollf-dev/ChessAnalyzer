@echo off
rem Double-click to start the analyzer. The first run sets up the Python packages.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Setting up, this happens once...
  python -m venv .venv || goto failed
)
".venv\Scripts\python.exe" -c "import chess" 2>nul || ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
".venv\Scripts\python.exe" app.py %*
if errorlevel 1 goto failed
exit /b 0
:failed
echo.
echo The analyzer could not start. The message above says why.
pause
exit /b 1
