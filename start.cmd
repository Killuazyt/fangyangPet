@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0release\fangyangPet-2.4.0\fangyangPet.exe" (
    start "" "%~dp0release\fangyangPet-2.4.0\fangyangPet.exe" --config "%~dp0config.json" %*
) else if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "" "%~dp0.venv\Scripts\pythonw.exe" -m gpu_rowlet --config "%~dp0config.json" %*
) else (
    echo Please install the project dependencies first. See README.md
    pause
    exit /b 1
)
