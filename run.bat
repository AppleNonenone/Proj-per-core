@echo off
setlocal
cd /d "%~dp0"

rem Usage: run.bat [hardware|assistant|remote|setup]
rem   (no argument) install what is missing, then ask which mode to run
rem   hardware / assistant / remote : skip the menu
rem   setup                : only install packages and the wake-word model

set "MODEL_DIR=models\vosk-model-small-en-us-0.15"
set "MODEL_ZIP=%TEMP%\vosk-model-small-en-us-0.15.zip"
set "KO_MODEL_DIR=models\vosk-model-small-ko-0.22"
set "KO_MODEL_ZIP=%TEMP%\vosk-model-small-ko-0.22.zip"
set "VENV_PY=.venv\Scripts\python.exe"
set "VENV_PYW=.venv\Scripts\pythonw.exe"
set "PY="

rem Fast path for assistant/remote: when everything is already installed, start right away so the
rem console window closes immediately (start_remote.vbs / start_assistant.vbs open no window at all).
if /i "%~1"=="remote" call :ensure_startup remote
if /i "%~1"=="assistant" call :ensure_startup assistant
if /i "%~1"=="remote" goto :fast_check
if /i "%~1"=="assistant" goto :fast_check
goto :after_fast
:fast_check
if not exist "%VENV_PYW%" goto :after_fast
fc /b requirements.txt ".venv\requirements.installed" >nul 2>nul
if errorlevel 1 goto :after_fast
if not exist "%MODEL_DIR%\conf\model.conf" goto :after_fast
if /i "%~1"=="remote" goto :run_remote
goto :run_assistant
:after_fast

rem Try each candidate by actually running it. A bare "python" on PATH can be the
rem Microsoft Store placeholder, which exists but is not a real Python.
for %%C in ("py -3.13" "py -3.12" "py -3.11" "py -3" "python" "python3") do (
  if not defined PY (
    %%~C -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul && set "PY=%%~C"
  )
)
if not defined PY (
  echo Python 3.10 or newer was not found.
  echo.
  echo Install it from https://www.python.org/downloads/ and check "Add python.exe to PATH".
  echo If Python is already installed, disable the Microsoft Store shortcut in
  echo Settings ^> Apps ^> Advanced app settings ^> App execution aliases
  echo ^(turn off "python.exe" and "python3.exe"^), then run this file again.
  goto :failed
)

if not exist "%VENV_PY%" (
  echo Creating virtual environment...
  %PY% -m venv .venv
  if errorlevel 1 goto :failed
)

rem Reinstall packages whenever requirements.txt changes.
fc /b requirements.txt ".venv\requirements.installed" >nul 2>nul
if errorlevel 1 (
  echo Installing packages. This may take a few minutes the first time...
  "%VENV_PY%" -m pip install --disable-pip-version-check -r requirements.txt
  if errorlevel 1 goto :failed
  copy /y requirements.txt ".venv\requirements.installed" >nul
)

if exist "%MODEL_DIR%\conf\model.conf" goto :model_ready

echo Downloading the Vosk wake-word model ^(about 40 MB^)...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference = 'Stop'; try { New-Item -ItemType Directory -Force -Path 'models' | Out-Null; Invoke-WebRequest -UseBasicParsing -Uri 'https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip' -OutFile $env:MODEL_ZIP; Expand-Archive -LiteralPath $env:MODEL_ZIP -DestinationPath 'models' -Force } finally { Remove-Item -LiteralPath $env:MODEL_ZIP -ErrorAction SilentlyContinue }"
if errorlevel 1 goto :failed
if not exist "%MODEL_DIR%\conf\model.conf" (
  echo The Vosk model download or extraction did not complete.
  goto :failed
)

if exist "%KO_MODEL_DIR%\conf\model.conf" goto :model_ready

rem Korean wake-word model (for the Korean name). Optional: failure only disables it.
echo Downloading the Korean wake-word model ^(about 85 MB^)...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference = 'Stop'; try { New-Item -ItemType Directory -Force -Path 'models' | Out-Null; Invoke-WebRequest -UseBasicParsing -Uri 'https://alphacephei.com/vosk/models/vosk-model-small-ko-0.22.zip' -OutFile $env:KO_MODEL_ZIP; Expand-Archive -LiteralPath $env:KO_MODEL_ZIP -DestinationPath 'models' -Force } finally { Remove-Item -LiteralPath $env:KO_MODEL_ZIP -ErrorAction SilentlyContinue }"
if errorlevel 1 echo Korean model download failed. Korean wake word will be disabled; the English wake word still works.

:model_ready
if /i "%~1"=="setup" (
  echo Setup complete.
  exit /b 0
)
if /i "%~1"=="hardware" goto :run_hardware
if /i "%~1"=="assistant" goto :run_assistant
if /i "%~1"=="remote" goto :run_remote

echo.
echo Select run mode:
echo   H - Hardware simulator
echo   A - Windows assistant ^(runs in the system tray^)
echo   R - Remote assistant ^(connects to the APEX assistant running on the server PC^)
choice /C HAR /N /M "Choose H, A or R: "
if errorlevel 3 goto :menu_remote
if errorlevel 2 goto :menu_assistant
goto :run_hardware
:menu_remote
call :ensure_startup remote
goto :run_remote
:menu_assistant
call :ensure_startup assistant
goto :run_assistant

:run_hardware
"%VENV_PY%" main.py --mode hardware
goto :done

:run_assistant
rem Assistant mode runs without a console window: only the tray icon remains.
rem Errors are written to apex_assistant.log.
start "" wscript //nologo start_assistant.vbs
exit /b 0

:run_remote
rem Remote assistant: same window as the assistant, but it finds the server PC on the LAN and
rem sends its requests there. Errors are written to apex_remote.log.
start "" wscript //nologo start_remote.vbs
exit /b 0

:done
set "APP_EXIT=%ERRORLEVEL%"
pause
exit /b %APP_EXIT%

:ensure_startup
rem Register the chosen mode to start with Windows (shortcut in the Startup folder), only if missing.
rem The other mode's shortcut is removed so the two never run together.
set "SU_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "SU_OTHER=assistant"
if /i "%~1"=="assistant" set "SU_OTHER=remote"
if exist "%SU_DIR%\APEX %SU_OTHER%.lnk" del "%SU_DIR%\APEX %SU_OTHER%.lnk"
if exist "%SU_DIR%\APEX %~1.lnk" exit /b 0
set "SU_TARGET=%~dp0start_%~1.vbs"
set "SU_LNK=%SU_DIR%\APEX %~1.lnk"
set "SU_WD=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:SU_LNK); $s.TargetPath=$env:WINDIR+'\System32\wscript.exe'; $s.Arguments='//nologo '+[char]34+$env:SU_TARGET+[char]34; $s.WorkingDirectory=$env:SU_WD; $s.Save()" >nul 2>nul
exit /b 0

:failed
echo.
echo Setup failed. Check the message above, then run this file again.
pause
exit /b 1
