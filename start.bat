@echo off
echo ============================================
echo  Telegram Escrow Bot - Windows Startup
echo ============================================
echo.

if not exist ".env" (
    echo ERROR: .env file not found.
    echo Copy .env.example to .env and fill in your values.
    pause
    exit /b 1
)

echo Installing / verifying dependencies...
pip install -r requirements.txt
if errorlevel 1 (
    echo ERROR: Failed to install dependencies.
    pause
    exit /b 1
)

echo.
echo Starting bot...
python main.py

pause
