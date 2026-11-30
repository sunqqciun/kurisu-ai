@echo off
REM Launch Kurisu desktop (Electron shell).
REM
REM Clears ELECTRON_RUN_AS_NODE / NODE_OPTIONS, which some IDEs set and
REM would make Electron run in pure-Node mode (crash on startup).

setlocal
cd /d "%~dp0"

set "ELECTRON_RUN_AS_NODE="
set "NODE_OPTIONS="

if not exist "node_modules\electron\dist\electron.exe" (
  echo [Error] Electron not found. Run "npm install" first.
  echo.
  echo Tip: you can run WITHOUT Electron:
  echo   cd ..
  echo   python desktop_server.py
  echo then open http://127.0.0.1:8899 in a browser.
  echo.
  pause
  exit /b 1
)

echo Starting Kurisu...
"node_modules\electron\dist\electron.exe" .
endlocal
