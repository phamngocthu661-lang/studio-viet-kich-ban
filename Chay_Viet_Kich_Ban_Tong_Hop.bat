@echo off
chcp 65001 >nul
setlocal EnableExtensions DisableDelayedExpansion
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"
cd /d "%APP_DIR%"

set "PY_EXE="
if exist "%APP_DIR%\python_path.txt" (
    set /p CUSTOM_PY=<"%APP_DIR%\python_path.txt"
    call set "CUSTOM_PY=%%CUSTOM_PY:"=%%"
    if defined CUSTOM_PY if exist "%CUSTOM_PY%" (
        set "PY_EXE=%CUSTOM_PY%"
        goto :RUN_APP
    )
)
if exist "%APP_DIR%\.venv\Scripts\python.exe" (
    set "PY_EXE=%APP_DIR%\.venv\Scripts\python.exe"
    goto :RUN_APP
)
if exist "%APP_DIR%\venv\Scripts\python.exe" (
    set "PY_EXE=%APP_DIR%\venv\Scripts\python.exe"
    goto :RUN_APP
)
if exist "%LOCALAPPDATA%\Programs\Python\Python311\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    goto :RUN_APP
)
if exist "C:\Program Files\Python311\python.exe" (
    set "PY_EXE=C:\Program Files\Python311\python.exe"
    goto :RUN_APP
)
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    goto :RUN_APP
)
for /f "delims=" %%P in ('py -3.11 -c "import sys; print(sys.executable)" 2^>nul') do (
    if exist "%%P" (
        set "PY_EXE=%%P"
        goto :RUN_APP
    )
)
for /f "delims=" %%P in ('where python 2^>nul') do (
    if exist "%%P" (
        set "PY_EXE=%%P"
        goto :RUN_APP
    )
)

echo [LOI] Khong tim thay Python 3.11+ tren may nay!
echo Vui long cai Python 3.11 hoac dien duong dan python.exe vao file python_path.txt trong thu muc app.
pause
exit /b 1

:RUN_APP
"%PY_EXE%" "%APP_DIR%\main.py" --port 8900
if errorlevel 1 pause
