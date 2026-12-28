@echo off
setlocal
cd /d "%~dp0"
set "PY=.venv\Scripts\python.exe"
set "PYW=.venv\Scripts\pythonw.exe"

if exist "%PY%" goto launch
echo [BiliSong] First run: creating local Python environment...
where py >nul 2>nul
if not errorlevel 1 (
    py -3 -m venv .venv
) else (
    python -m venv .venv
)
if not exist "%PY%" (
    echo Python 3.10 or newer was not found. Install it from https://www.python.org/downloads/ and run this file again.
    pause
    exit /b 1
)
echo [BiliSong] Installing dependencies...
"%PY%" -m pip install --upgrade pip -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com
"%PY%" -m pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple/ --trusted-host mirrors.aliyun.com
if errorlevel 1 (
    echo Dependency installation failed. Check your network and try again.
    pause
    exit /b 1
)

:launch
start "" "%PYW%" "%~dp0desktop.pyw"
exit /b 0
