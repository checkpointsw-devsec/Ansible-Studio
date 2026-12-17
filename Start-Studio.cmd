@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Preparing the Playbook Studio environment...
  python -m venv .venv
  if errorlevel 1 goto failed
)
"%PY%" -B -c "import yaml, ruamel.yaml, jinja2" >nul 2>nul
if errorlevel 1 (
  "%PY%" -m pip install -r requirements.txt
  if errorlevel 1 goto failed
)
echo Keep this window open while editing. Press Ctrl+C to stop the server.
"%PY%" -B server.py --port 0 %*
if errorlevel 1 goto failed
popd
exit /b 0

:failed
echo Playbook Studio could not start. Check the message above.
popd
pause
exit /b 1
