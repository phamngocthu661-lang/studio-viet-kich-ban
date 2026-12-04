@echo off
chcp 65001 >nul
cd /d "D:\STUDIO_VIET_KICH_BAN"

set "PY_EXE=python"
if exist "C:\Users\hungp\AppData\Local\Programs\Python\Python311\python.exe" (
    set "PY_EXE=C:\Users\hungp\AppData\Local\Programs\Python\Python311\python.exe"
) else if exist "python_path.txt" (
    set /p CUSTOM_PY=<python_path.txt
    if exist "%CUSTOM_PY%" set "PY_EXE=%CUSTOM_PY%"
)

"%PY_EXE%" "D:\STUDIO_VIET_KICH_BAN\main.py" --port 8900
if errorlevel 1 pause
