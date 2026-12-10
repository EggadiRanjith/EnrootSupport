@echo off
cd /d "%~dp0"
py -3 -m venv .venv
if errorlevel 1 (
    echo Failed to create virtual environment. Check Python installation.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if not exist ".env" copy ".env.example" ".env"
echo.
echo Setup complete.
echo Configure .env and add google-service-account.json as described in README.md.
echo Then run start.bat.
pause
