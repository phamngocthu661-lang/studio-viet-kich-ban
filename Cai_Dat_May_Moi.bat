@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
chcp 65001 >nul
title Studio Viet Kich Ban Tong Hop - Cai Dat Cho May Moi

echo ================================================================================
echo       STUDIO VIET KICH BAN TONG HOP - CAI DAT TU DONG CHO MAY MOI
echo ================================================================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command "Get-ChildItem -Path '%~dp0' -Recurse -File -ErrorAction SilentlyContinue | Unblock-File -ErrorAction SilentlyContinue" >nul 2>&1

if not exist "%~dp0main.py" (
    echo [LOI] Khong tim thay main.py!
    echo Vui long GIAI NEN toan bo file .ZIP ra o dia ^(VD: D:\STUDIO_VIET_KICH_BAN^) truoc khi chay!
    pause
    exit /b 1
)

echo [BUOC 1/3] Dang kiem tra Python 3.11+ tren may tinh...
set "PYTHON_EXE="

if exist "%~dp0python_path.txt" (
    set /p SAVED_PY=<"%~dp0python_path.txt"
    call set "SAVED_PY=%%SAVED_PY:"=%%"
    if defined SAVED_PY if exist "!SAVED_PY!" set "PYTHON_EXE=!SAVED_PY!"
)
if defined PYTHON_EXE goto :VERIFY_PYTHON

if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
if defined PYTHON_EXE goto :VERIFY_PYTHON
if exist "C:\Program Files\Python311\python.exe" set "PYTHON_EXE=C:\Program Files\Python311\python.exe"
if defined PYTHON_EXE goto :VERIFY_PYTHON
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PYTHON_EXE goto :VERIFY_PYTHON
if exist "C:\Program Files\Python312\python.exe" set "PYTHON_EXE=C:\Program Files\Python312\python.exe"
if defined PYTHON_EXE goto :VERIFY_PYTHON

for /f "delims=" %%P in ('py -3.11 -c "import sys; print(sys.executable)" 2^>nul') do (
    if not defined PYTHON_EXE if exist "%%P" set "PYTHON_EXE=%%P"
)
if defined PYTHON_EXE goto :VERIFY_PYTHON

for /f "delims=" %%P in ('where python 2^>nul') do (
    echo "%%P" | find /i "WindowsApps" >nul
    if errorlevel 1 (
        if not defined PYTHON_EXE set "PYTHON_EXE=%%P"
    )
)

:VERIFY_PYTHON
if not defined PYTHON_EXE goto :INSTALL_PYTHON
"%PYTHON_EXE%" -c "import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 (
    set "PYTHON_EXE="
    goto :INSTALL_PYTHON
)
goto :PYTHON_READY

:INSTALL_PYTHON
echo [!] May tinh chua co Python 3.11+. Dang tu dong tai Python 3.11.9 chinh thuc...
set "PY_INSTALLER=%TEMP%\python_3119_amd64.exe"
if exist "%PY_INSTALLER%" del /f /q "%PY_INSTALLER%" >nul 2>&1

if exist "%SystemRoot%\System32\curl.exe" (
    "%SystemRoot%\System32\curl.exe" -fSL --retry 3 --connect-timeout 20 -o "%PY_INSTALLER%" "https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe"
)
if not exist "%PY_INSTALLER%" (
    powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -UseBasicParsing -Uri 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe' -OutFile '%PY_INSTALLER%'"
)
if not exist "%PY_INSTALLER%" (
    echo [LOI] Khong tai duoc bo cai Python 3.11.9. Vui long kiem tra Internet!
    pause
    exit /b 1
)

echo [+] Dang cai dat Python 3.11.9... Vui long doi hoan tat...
"%PY_INSTALLER%" /passive InstallAllUsers=0 PrependPath=1 Include_test=0 Include_pip=1 TargetDir="%LOCALAPPDATA%\Programs\Python\Python311"
del /f /q "%PY_INSTALLER%" >nul 2>&1

if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" (
    set "PYTHON_EXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
) else if exist "C:\Program Files\Python311\python.exe" (
    set "PYTHON_EXE=C:\Program Files\Python311\python.exe"
)

if not defined PYTHON_EXE (
    echo [LOI] Cai dat Python chua hoan tat. Vui long chay lai Cai_Dat_May_Moi.bat!
    pause
    exit /b 1
)

:PYTHON_READY
for %%D in ("%PYTHON_EXE%") do set "PY_DIR=%%~dpD"
set "PATH=%PY_DIR%;%PY_DIR%Scripts;%PATH%"

echo [OK] Python: "%PYTHON_EXE%"
"%PYTHON_EXE%" --version
echo.

echo [BUOC 2/3] Dang cai dat thu vien Studio Viet Kich Ban...
"%PYTHON_EXE%" "%~dp0install_setup.py"
if errorlevel 1 (
    echo.
    echo [CANH BAO] Co loi khi cai thu vien. Vui long kiem tra mang va chay lai!
    pause
    exit /b 1
)

echo.
echo [BUOC 3/3] Khoi chay Studio Viet Kich Ban Tong Hop...
if exist "%~dp0Studio_Viet_Kich_Ban.exe" (
    start "" "%~dp0Studio_Viet_Kich_Ban.exe"
) else (
    start "" "%~dp0Chay_Viet_Kich_Ban_Tong_Hop.bat"
)
exit /b 0
