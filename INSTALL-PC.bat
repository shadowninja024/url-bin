@echo off
setlocal EnableExtensions
title url-bin PC bot - complete installer
echo ============================================
echo  url-bin PC bot - COMPLETE one-click setup
echo  Installs and verifies EVERYTHING in one run.
echo ============================================
set "BOTDIR=%USERPROFILE%\url-bin-pc"

echo [1/8] Tools via winget: Python, Git, ffmpeg, aria2, Deno...
winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
winget install -e --id Git.Git --accept-source-agreements --accept-package-agreements
winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
winget install -e --id aria2.aria2 --accept-source-agreements --accept-package-agreements
winget install -e --id DenoLand.Deno --accept-source-agreements --accept-package-agreements
set "PATH=%LOCALAPPDATA%\Programs\Python\Python312;%LOCALAPPDATA%\Programs\Python\Python312\Scripts;%ProgramFiles%\Git\cmd;%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"

echo [2/8] Bot code...
if exist "%BOTDIR%\.git" (cd /d "%BOTDIR%" && git pull) else (git clone https://github.com/shadowninja024/url-bin.git "%BOTDIR%" && cd /d "%BOTDIR%")

echo [3/8] Python environment...
if not exist .venv\Scripts\python.exe (py -3.12 -m venv .venv 2>nul || python -m venv .venv)

echo [4/8] All packages incl. fast crypto + psutil...
.venv\Scripts\python -m pip install -U pip
.venv\Scripts\python -m pip install -U -r requirements.txt curl_cffi yt-dlp-ejs

echo [5/8] Headless Firefox for browser sites/signing...
.venv\Scripts\python -m playwright install firefox

echo [6/8] Shortcuts...
copy /Y windows\start-url-bin-pc.bat "%BOTDIR%\START-BOT.bat" >nul
copy /Y windows\update-url-bin-pc.bat "%BOTDIR%\UPDATE-BOT.bat" >nul

echo [7/8] Verifying everything...
.venv\Scripts\python -c "import dotenv,pyrogram,yt_dlp,gallery_dl,psutil,curl_cffi;import tgcrypto;print('packages + fast crypto OK')"
where ffmpeg && where aria2c && where deno && where git
.venv\Scripts\python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); b=p.firefox.launch(headless=True); b.close(); p.stop(); print('headless Firefox OK')"

echo [8/8] Config check...
if exist .env (echo .env found) else (echo .env MISSING - copy .env.example to .env and fill BOT_TOKEN/API_ID/API_HASH/ALLOWED_USERS)
echo.
echo DONE. Double-click START-BOT.bat in %BOTDIR%
pause
