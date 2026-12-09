@echo off
setlocal
cd /d "%~dp0"

set "MODEL_DIR=models\vosk-model-small-en-us-0.15"
set "MODEL_ZIP=%TEMP%\vosk-model-small-en-us-0.15.zip"

where python >nul 2>nul
if errorlevel 1 (
  echo Python 3 was not found. Install Python and try again.
  goto :failed
)

if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv
  if errorlevel 1 goto :failed
)

if not exist ".venv\.setup_complete_v2" (
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 goto :failed
  type nul > ".venv\.setup_complete_v2"
  if errorlevel 1 goto :failed
)

if exist "%MODEL_DIR%\conf\model.conf" goto :run_app

echo Downloading the Vosk wake-word model. This may take a few minutes...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference = 'Stop'; try { New-Item -ItemType Directory -Force -Path 'models' | Out-Null; Invoke-WebRequest -UseBasicParsing -Uri 'https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip' -OutFile $env:MODEL_ZIP; Expand-Archive -LiteralPath $env:MODEL_ZIP -DestinationPath 'models' -Force } finally { Remove-Item -LiteralPath $env:MODEL_ZIP -ErrorAction SilentlyContinue }"
if errorlevel 1 goto :failed
if not exist "%MODEL_DIR%\conf\model.conf" (
  echo The Vosk model download or extraction did not complete.
  goto :failed
)

:run_app
".venv\Scripts\python.exe" main.py
set "APP_EXIT=%ERRORLEVEL%"
pause
exit /b %APP_EXIT%

:failed
echo Setup failed. Check the message above, then run this file again.
pause
exit /b 1
