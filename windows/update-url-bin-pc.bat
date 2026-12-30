@echo off
title url-bin PC bot update
cd /d "%~dp0"
git pull
call .venv\Scripts\activate.bat
pip install -U -r requirements.txt curl_cffi yt-dlp-ejs
echo Updated. Now double-click START-BOT.bat
pause
