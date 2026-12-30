@echo off
title url-bin PC bot update
cd /d "%~dp0"
git pull
.venv\Scripts\python -m pip install -U -r requirements.txt curl_cffi yt-dlp-ejs
.venv\Scripts\python -m playwright install firefox
.venv\Scripts\python -c "import dotenv,pyrogram,yt_dlp,gallery_dl,psutil,curl_cffi;import tgcrypto;print('packages + fast crypto OK')"
echo Updated and verified. Now double-click START-BOT.bat
pause
