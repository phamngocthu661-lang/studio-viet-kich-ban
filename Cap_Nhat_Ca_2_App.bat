@echo off
chcp 65001 >nul
setlocal EnableExtensions DisableDelayedExpansion

if /i "%~1"=="--trampoline" goto :MAIN_START
set "ORIG_DIR=%~dp0"
if "%ORIG_DIR:~-1%"=="\" set "ORIG_DIR=%ORIG_DIR:~0,-1%"
set "TMP_RUN=%TEMP%\studio_ota_runner_%~n0.bat"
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

set "APP1_DIR="
set "APP2_DIR="

if not exist "%ORIG_DIR%\Chay_Viet_Kich_Ban_Tong_Hop.bat" goto :CHECK_APP2_ORIGIN
set "APP1_DIR=%ORIG_DIR%"
if exist "%ORIG_DIR%\..\STUDIO_RENDER_TONG_HOP\Chay_Render_Tong_Hop.bat" (
    for %%I in ("%ORIG_DIR%\..\STUDIO_RENDER_TONG_HOP") do set "APP2_DIR=%%~fI"
    goto :FIND_PY
)
if exist "D:\STUDIO_RENDER_TONG_HOP\Chay_Render_Tong_Hop.bat" set "APP2_DIR=D:\STUDIO_RENDER_TONG_HOP"
goto :FIND_PY

:CHECK_APP2_ORIGIN
if not exist "%ORIG_DIR%\Chay_Render_Tong_Hop.bat" goto :FIND_PY
set "APP2_DIR=%ORIG_DIR%"
if exist "%ORIG_DIR%\..\STUDIO_VIET_KICH_BAN\Chay_Viet_Kich_Ban_Tong_Hop.bat" (
    for %%I in ("%ORIG_DIR%\..\STUDIO_VIET_KICH_BAN") do set "APP1_DIR=%%~fI"
    goto :FIND_PY
)
if exist "D:\STUDIO_VIET_KICH_BAN\Chay_Viet_Kich_Ban_Tong_Hop.bat" set "APP1_DIR=D:\STUDIO_VIET_KICH_BAN"

:FIND_PY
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
set "STAGE_DIR=%TEMP%\studio_ota_pkg_%RANDOM%"
mkdir "%STAGE_DIR%" >nul 2>&1

echo.
echo ====================================================================
echo   CAP NHAT DONG BO CA 2 UNG DUNG TU GITHUB (ED25519 SIGNED OTA)
echo ====================================================================
if defined APP1_DIR echo   [1] App Viet Kich Ban : %APP1_DIR%
if defined APP2_DIR echo   [2] App Render GPU    : %APP2_DIR%
echo.

set "SRC1="
set "SRC2="

if not defined APP1_DIR goto :VERIFY_APP2
echo [1/4] Dang tai va xac thuc chu ky Ed25519 cho Studio Viet Kich Ban...
curl.exe -fSL --noproxy * --connect-timeout 20 --max-time 300 -o "%STAGE_DIR%\app1.zip" "https://codeload.github.com/phamngocthu661-lang/studio-viet-kich-ban/zip/refs/heads/main"
if errorlevel 1 (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing -Uri 'https://codeload.github.com/phamngocthu661-lang/studio-viet-kich-ban/zip/refs/heads/main' -OutFile '%STAGE_DIR%\app1.zip'"
    if errorlevel 1 goto :ERR_DOWNLOAD
)
"%PY_EXE%" -B "%APP1_DIR%\shared\shared_ota.py" extract --zip "%STAGE_DIR%\app1.zip" --dest "%STAGE_DIR%\ext1" > "%STAGE_DIR%\src1.txt"
if errorlevel 1 goto :ERR_VERIFY
set /p SRC1=<"%STAGE_DIR%\src1.txt"
"%PY_EXE%" -B "%APP1_DIR%\shared\shared_ota.py" verify --package "%SRC1%" --root "%APP1_DIR%" --repo "phamngocthu661-lang/studio-viet-kich-ban"
if errorlevel 1 goto :ERR_VERIFY

:VERIFY_APP2
if not defined APP2_DIR goto :STOP_APPS
echo [1/4] Dang tai va xac thuc chu ky Ed25519 cho Studio Render GPU...
curl.exe -fSL --noproxy * --connect-timeout 20 --max-time 300 -o "%STAGE_DIR%\app2.zip" "https://codeload.github.com/phamngocthu661-lang/studio-render-tong-hop/zip/refs/heads/main"
if errorlevel 1 (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing -Uri 'https://codeload.github.com/phamngocthu661-lang/studio-render-tong-hop/zip/refs/heads/main' -OutFile '%STAGE_DIR%\app2.zip'"
    if errorlevel 1 goto :ERR_DOWNLOAD
)
"%PY_EXE%" -B "%APP2_DIR%\shared\shared_ota.py" extract --zip "%STAGE_DIR%\app2.zip" --dest "%STAGE_DIR%\ext2" > "%STAGE_DIR%\src2.txt"
if errorlevel 1 goto :ERR_VERIFY
set /p SRC2=<"%STAGE_DIR%\src2.txt"
"%PY_EXE%" -B "%APP2_DIR%\shared\shared_ota.py" verify --package "%SRC2%" --root "%APP2_DIR%" --repo "phamngocthu661-lang/studio-render-tong-hop"
if errorlevel 1 goto :ERR_VERIFY

:STOP_APPS
echo.
echo [2/4] Chu ky hop le 100%%! Dang tat sach cac ung dung dang chay...
powershell -NoProfile -Command "foreach ($p in @(8900,8899)) { Get-NetTCPConnection -LocalPort $p -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force -ErrorAction SilentlyContinue } }; Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { ($_.Name -in @('python.exe','pythonw.exe') -and ($_.CommandLine -like '*STUDIO_VIET_KICH_BAN*main.py*' -or $_.CommandLine -like '*STUDIO_RENDER_TONG_HOP*main.py*' -or ($_.CommandLine -like '*main.py*' -and ($_.CommandLine -like '*--port 8900*' -or $_.CommandLine -like '*--port 8899*')))) -or ($_.Name -in @('chrome.exe','msedge.exe') -and ($_.CommandLine -like '*--app=http://127.0.0.1:8900*' -or $_.CommandLine -like '*--app=http://127.0.0.1:8899*' -or $_.CommandLine -like '*Studio_Viet_Kich_Ban_Tong_Hop_UI*' -or $_.CommandLine -like '*Studio_Render_Tong_Hop_UI*')) } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
for %%I in (run.exe ffmpeg.exe ffprobe.exe yt-dlp.exe) do taskkill /F /IM %%I /T >nul 2>&1
ping -n 4 127.0.0.1 >nul

echo [3/4] Dang cai dat ma nguon moi (giu nguyen 100%% du lieu va cau hinh)...
if not defined APP1_DIR goto :INSTALL_APP2
"%PY_EXE%" -B "%APP1_DIR%\shared\shared_ota.py" install --package "%SRC1%" --root "%APP1_DIR%" --repo "phamngocthu661-lang/studio-viet-kich-ban"
if errorlevel 1 goto :ERR_INSTALL

:INSTALL_APP2
if not defined APP2_DIR goto :CLEAN_AND_RELAUNCH
"%PY_EXE%" -B "%APP2_DIR%\shared\shared_ota.py" install --package "%SRC2%" --root "%APP2_DIR%" --repo "phamngocthu661-lang/studio-render-tong-hop"
if errorlevel 1 goto :ERR_INSTALL

:CLEAN_AND_RELAUNCH
rmdir /s /q "%STAGE_DIR%" >nul 2>&1

echo [4/4] Dang mo lai cac ung dung sau khi cap nhat...
if defined APP1_DIR start "Studio Viet Kich Ban" /D "%APP1_DIR%" cmd /c "Chay_Viet_Kich_Ban_Tong_Hop.bat"
if defined APP2_DIR start "Studio Render GPU" /D "%APP2_DIR%" cmd /c "Chay_Render_Tong_Hop.bat"

echo.
echo [OK] DA CAP NHAT DONG BO VA MO LAI THANH CONG!
if "%AUTO_MODE%"=="0" timeout /t 4 /nobreak >nul
exit /b 0

:ERR_DOWNLOAD
echo.
echo [LOI] Khong tai duoc goi cap nhat tu GitHub. Ung dung cu duoc giu nguyen.
rmdir /s /q "%STAGE_DIR%" >nul 2>&1
if "%AUTO_MODE%"=="0" pause
exit /b 1

:ERR_VERIFY
echo.
echo [LOI] Goi cap nhat KHONG DAT xac thuc chu ky so Ed25519. Da huy cai dat!
rmdir /s /q "%STAGE_DIR%" >nul 2>&1
if "%AUTO_MODE%"=="0" pause
exit /b 2

:ERR_INSTALL
echo.
echo [LOI] Qua trinh cai dat gap loi (du lieu da duoc tu dong khoi phuc).
rmdir /s /q "%STAGE_DIR%" >nul 2>&1
if "%AUTO_MODE%"=="0" pause
exit /b 3
