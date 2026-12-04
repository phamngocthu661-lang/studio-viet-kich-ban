@echo off
title 9router AI Gateway - Check Trung Mexico (Port 20128)
setlocal EnableExtensions
set "APP_DIR=%~dp0"
if "%APP_DIR:~-1%"=="\" set "APP_DIR=%APP_DIR:~0,-1%"

if exist "%APP_DIR%\..\9router_app" (
    cd /d "%APP_DIR%\..\9router_app"
) else if exist "D:\9router_app" (
    cd /d "D:\9router_app"
) else if exist "C:\9router_app" (
    cd /d "C:\9router_app"
) else (
    cd /d "%APP_DIR%"
)

set "DATA_DIR=%LOCALAPPDATA%\9router_data"
if exist "D:\" set "DATA_DIR=D:\9router_data"
if not exist "%DATA_DIR%" mkdir "%DATA_DIR%"
set "PORT=20128"
set "NEXT_PUBLIC_PORT=20128"
set "HOSTNAME=127.0.0.1"

echo [9router] Dang khoi dong 9router tai http://127.0.0.1:20128 ...
call npx --no-install 9router
if %ERRORLEVEL% NEQ 0 (
    echo Khong tim thay 9router cuc bo, thu goi toan cuc...
    9router
)
pause
