@echo off
title url-bin PC bot
cd /d "%~dp0"
if not exist .env (
  echo .env missing. Copy .env.example to .env and fill BOT_TOKEN, API_ID, API_HASH, ALLOWED_USERS.
  pause
  exit /b 1
)
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"
echo Starting url-bin PC bot... keep this window open. Ctrl+C stops it.
.venv\Scripts\python -m bot_core.main
pause
