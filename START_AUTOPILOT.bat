@echo off
title AI Sports Betting Autopilot 24/7
echo ======================================================
echo   AI SPORTS BETTING AUTOPILOT 24/7 (100 EUR -> 500 EUR)
echo ======================================================
if "%GEMINI_API_KEY%"=="" (
    set /p GEMINI_API_KEY="Paste your free GEMINI_API_KEY (or press Enter for live-score only mode): "
)
echo Installing required packages...
pip install -q google-genai requests feedparser
start "" http://localhost:8080
python autopilot.py --mode daemon
pause
