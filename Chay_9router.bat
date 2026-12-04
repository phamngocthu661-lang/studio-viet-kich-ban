@echo off
title 9router AI Gateway - Check Trung Mexico (Port 20128)
cd /d "D:\9router_app"

if not exist "D:\9router_data" mkdir "D:\9router_data"
set "DATA_DIR=D:\9router_data"
set "PORT=20128"
set "NEXT_PUBLIC_PORT=20128"
set "HOSTNAME=127.0.0.1"

echo [9router] Dang khoi dong 9router tai http://127.0.0.1:20128 ...
call npx --no-install 9router
if %ERRORLEVEL% NEQ 0 (
    echo Khong tim thay 9router trong D:\9router_app, thu goi toan cuc...
    9router
)
pause
