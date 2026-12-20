@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
    set "PYI=.venv\Scripts\pyinstaller.exe"
) else (
    set "PY=python"
    set "PYI=pyinstaller"
)

if not exist "assets\tailglass.ico" (
    "%PY%" "assets\generate_icon.py" || exit /b 1
)

"%PYI%" --noconfirm --clean "TailGlass.spec" || exit /b 1

echo.
if exist "dist\TailGlass.exe" (
    echo Build succeeded: dist\TailGlass.exe
) else (
    echo Build failed.
    exit /b 1
)
