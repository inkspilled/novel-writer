@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "APP_PYTHON=%~dp0.venv\Scripts\python.exe"
if exist "%APP_PYTHON%" goto check
where py >nul 2>&1
if errorlevel 1 (
    python -m venv .venv
) else (
    py -3 -m venv .venv
)
if errorlevel 1 goto failed
:check
"%APP_PYTHON%" -c "import sys; assert sys.version_info >= (3, 10), 'Python 3.10 or newer is required'"
if errorlevel 1 goto failed
"%APP_PYTHON%" -c "import importlib.util as u; assert all(u.find_spec(m) for m in ['novel_writer', 'PySide6', 'openai', 'anthropic', 'httpx', 'certifi', 'reportlab', 'PIL'])" >nul 2>&1
if not errorlevel 1 goto launch
"%APP_PYTHON%" -m pip install -e .
if errorlevel 1 goto failed
:launch
"%APP_PYTHON%" main.py
if errorlevel 1 goto failed
exit /b 0
:failed
echo.
echo [ERROR] Novel Writer could not start. Check the error above.
echo Install Python 3.10 or newer, or run: .venv\Scripts\python.exe -m pip install -e .
pause
exit /b 1
