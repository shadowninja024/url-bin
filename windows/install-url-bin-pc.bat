@echo off
setlocal EnableExtensions
title url-bin PC bot installer
echo ============================================
echo  url-bin PC bot - one-click installer
echo  Installs ALL tools, clones the bot, sets up.
echo ============================================
echo.
set "BOTDIR=%USERPROFILE%\url-bin-pc"

echo [1/7] Installing Python, Git, ffmpeg, aria2, Deno via winget...
winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
winget install -e --id Git.Git --accept-source-agreements --accept-package-agreements
winget install -e --id Gyan.FFmpeg --accept-source-agreements --accept-package-agreements
winget install -e --id aria2.aria2 --accept-source-agreements --accept-package-agreements
winget install -e --id DenoLand.Deno --accept-source-agreements --accept-package-agreements

echo [2/7] Refreshing PATH for this window...
set "PATH=%LOCALAPPDATA%\Programs\Python\Python312;%LOCALAPPDATA%\Programs\Python\Python312\Scripts;%ProgramFiles%\Git\cmd;%LOCALAPPDATA%\Microsoft\WinGet\Links;%PATH%"

echo [3/7] Getting bot code into %BOTDIR% ...
if exist "%BOTDIR%\.git" (
  cd /d "%BOTDIR%" && git pull
) else (
  git clone https://github.com/shadowninja024/url-bin.git "%BOTDIR%"
  cd /d "%BOTDIR%"
)

echo [4/7] Creating Python environment...
py -3.12 -m venv .venv 2>nul || python -m venv .venv
if not exist .venv\Scripts\python.exe (
  echo ERROR: Python environment was not created. Install Python 3.12, then run this again.
  pause
  exit /b 1
)

echo [5/7] Installing bot packages (takes a few minutes)...
.venv\Scripts\python -m pip install -U pip
.venv\Scripts\python -m pip install -U -r requirements.txt curl_cffi yt-dlp-ejs
if errorlevel 1 (
  echo ERROR: package install failed. Check internet, then run UPDATE-BOT.bat
  pause
  exit /b 1
)
.venv\Scripts\python -c "import dotenv, pyrogram, yt_dlp, gallery_dl; print('packages OK')"
if errorlevel 1 (
  echo ERROR: packages missing after install. Run UPDATE-BOT.bat
  pause
  exit /b 1
)

echo [6/7] Installing headless Firefox for browser-sniff sites...
.venv\Scripts\python -m playwright install firefox

echo [7/7] Creating start/update shortcuts...
copy /Y windows\start-url-bin-pc.bat "%BOTDIR%\START-BOT.bat" >nul
copy /Y windows\update-url-bin-pc.bat "%BOTDIR%\UPDATE-BOT.bat" >nul

echo.
echo ============================================
echo  DONE. Next:
echo  1. Create a NEW bot in @BotFather (separate from VPS bot)
echo  2. Copy .env.example to .env in %BOTDIR%
echo     Fill BOT_TOKEN (new bot), API_ID, API_HASH, ALLOWED_USERS
echo     Same API_ID/API_HASH as VPS is fine. Never share token in chat.
echo  3. Optional: copy cookies*.txt files from VPS /opt/url-bin
echo     into %BOTDIR% using WinSCP
echo  4. Double-click START-BOT.bat in %BOTDIR%
echo ============================================
pause
