@echo off
chcp 65001 >nul
setlocal EnableExtensions DisableDelayedExpansion

if /i "%~1"=="--trampoline" goto :MAIN_START
set "ORIG_DIR=%~dp0"
if "%ORIG_DIR:~-1%"=="\" set "ORIG_DIR=%ORIG_DIR:~0,-1%"
set "TMP_RUN=%TEMP%\studio_ota_single_%~n0.bat"
copy /y "%~f0" "%TMP_RUN%" >nul
if /i "%~1"=="--auto" (
    "%TMP_RUN%" --trampoline "%ORIG_DIR%" --auto
) else (
    "%TMP_RUN%" --trampoline "%ORIG_DIR%"
)
exit /b %errorlevel%

:MAIN_START
set "ORIG_DIR=%~2"
set "AUTO_MODE=0"
if /i "%~3"=="--auto" set "AUTO_MODE=1"

set "PY_EXE="
if exist "%ORIG_DIR%\python_path.txt" (
    set /p CUSTOM_PY=<"%ORIG_DIR%\python_path.txt"
    call set "CUSTOM_PY=%%CUSTOM_PY:"=%%"
    if defined CUSTOM_PY if exist "%CUSTOM_PY%" set "PY_EXE=%CUSTOM_PY%"
)
if not defined PY_EXE if exist "%ORIG_DIR%\.venv\Scripts\python.exe" set "PY_EXE=%ORIG_DIR%\.venv\Scripts\python.exe"
if not defined PY_EXE if exist "%ORIG_DIR%\venv\Scripts\python.exe" set "PY_EXE=%ORIG_DIR%\venv\Scripts\python.exe"
if not defined PY_EXE if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if not defined PY_EXE if exist "C:\Program Files\Python311\python.exe" set "PY_EXE=C:\Program Files\Python311\python.exe"
if not defined PY_EXE if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY_EXE if exist "C:\Program Files\Python312\python.exe" set "PY_EXE=C:\Program Files\Python312\python.exe"
if not defined PY_EXE (
    for /f "delims=" %%P in ('py -3.11 -c "import sys; print(sys.executable)" 2^>nul') do (
        if not defined PY_EXE if exist "%%P" set "PY_EXE=%%P"
    )
)
if not defined PY_EXE (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        echo "%%P" | find /i "WindowsApps" >nul
        if errorlevel 1 if not defined PY_EXE if exist "%%P" set "PY_EXE=%%P"
    )
)
if not defined PY_EXE set "PY_EXE=python"

:INIT_STAGE
set "STAGE_DIR=%TEMP%\studio_ota_one_%RANDOM%"
mkdir "%STAGE_DIR%" >nul 2>&1

echo [1/4] Dang tai va xac thuc Ed25519 cho Studio Viet Kich Ban...
curl.exe -fSL --noproxy * --connect-timeout 20 --max-time 300 -o "%STAGE_DIR%\app.zip" "https://codeload.github.com/phamngocthu661-lang/studio-viet-kich-ban/zip/refs/heads/main"
if errorlevel 1 (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing -Uri 'https://codeload.github.com/phamngocthu661-lang/studio-viet-kich-ban/zip/refs/heads/main' -OutFile '%STAGE_DIR%\app.zip'"
    if errorlevel 1 goto :ERR_FAIL
)
"%PY_EXE%" -B "%ORIG_DIR%\shared\shared_ota.py" extract --zip "%STAGE_DIR%\app.zip" --dest "%STAGE_DIR%\ext" > "%STAGE_DIR%\src.txt"
if errorlevel 1 goto :ERR_FAIL
set /p SRC_DIR=<"%STAGE_DIR%\src.txt"
"%PY_EXE%" -B "%ORIG_DIR%\shared\shared_ota.py" verify --package "%SRC_DIR%" --root "%ORIG_DIR%" --repo "phamngocthu661-lang/studio-viet-kich-ban"
if errorlevel 1 goto :ERR_FAIL

echo [2/4] Dang tat Studio Viet Kich Ban (Port 8900)...
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8900 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue }; Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { ($_.Name -in @('python.exe','pythonw.exe') -and ($_.CommandLine -like '*STUDIO_VIET_KICH_BAN*main.py*' -or ($_.CommandLine -like '*main.py*' -and $_.CommandLine -like '*--port 8900*'))) -or ($_.Name -in @('chrome.exe','msedge.exe') -and ($_.CommandLine -like '*--app=http://127.0.0.1:8900*' -or $_.CommandLine -like '*Studio_Viet_Kich_Ban_Tong_Hop_UI*')) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
ping -n 4 127.0.0.1 >nul

echo [3/4] Dang cai dat ma nguon moi...
"%PY_EXE%" -B "%ORIG_DIR%\shared\shared_ota.py" install --package "%SRC_DIR%" --root "%ORIG_DIR%" --repo "phamngocthu661-lang/studio-viet-kich-ban"
if errorlevel 1 goto :ERR_FAIL

rmdir /s /q "%STAGE_DIR%" >nul 2>&1
echo [4/4] Dang mo lai Studio Viet Kich Ban...
start "Studio Viet Kich Ban" /D "%ORIG_DIR%" cmd /c "Chay_Viet_Kich_Ban_Tong_Hop.bat"
if "%AUTO_MODE%"=="0" timeout /t 3 /nobreak >nul
exit /b 0

:ERR_FAIL
echo [LOI] Cap nhat that bai. Ung dung va du lieu duoc giu nguyen.
rmdir /s /q "%STAGE_DIR%" >nul 2>&1
if "%AUTO_MODE%"=="0" pause
exit /b 1
