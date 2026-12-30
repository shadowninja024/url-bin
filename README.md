# url-bin — Telegram URL downloader bot

Send the bot a link, it downloads the file and uploads it to you on Telegram.
Supports Bunkr (files + albums), YouTube (quality picker with sizes, audio-only
option — never auto-chooses), Instagram/TikTok/X/Facebook and other social
sites (yt-dlp), torrents (aria2), direct file links, BornToBeFuck,
BoldWebSeries, and a universal fallback for other sites (ads/junk are
filtered and never sent). Videos get a 4x4 contact-sheet thumbnail.
Downloaded files are deleted from disk right after upload (permanent,
not Recycle Bin).

## Run on Windows PC/laptop (easiest)

1. Create your bot: Telegram `@BotFather` → `/newbot` → copy the token.
2. Download `INSTALL-PC.bat` from this repo and double-click it.
   It installs **everything** in one run — Python, Git, ffmpeg, aria2,
   Deno, the bot code, all Python packages (incl. fast TgCrypto),
   headless Firefox — then verifies each piece and prints OK lines.
3. Open `%USERPROFILE%\url-bin-pc`, copy `.env.example` to `.env`, fill:
   ```
   BOT_TOKEN=<token from BotFather>
   API_ID=<from my.telegram.org>
   API_HASH=<from my.telegram.org>
   ALLOWED_USERS=<your Telegram user id>
   ```
4. Double-click `START-BOT.bat` in that folder. Keep the window open.
5. Send `/start` to your bot — it replies with the version. Send a link.

Update later: double-click `UPDATE-BOT.bat`, then `START-BOT.bat`.

Notes: bot works only while PC is on/awake. One bot token = one running
copy; use a separate BotFather bot per machine. Optional login cookies:
export with the Firefox "cookies.txt" add-on (Current Site) and place as
`cookies.txt` / `cookies-youtube.txt` / `cookies-instagram.txt` /
`cookies-twitter.txt` / `cookies-tiktok.txt` / `cookies-facebook.txt`
in the bot folder. Never commit `.env` or cookie files.

## Run on Linux VPS

```bash
apt update && apt install -y python3 python3-venv git ffmpeg aria2 curl unzip
curl -fsSL https://deno.land/install.sh | sh
git clone https://github.com/shadowninja024/url-bin.git /opt/url-bin
cd /opt/url-bin && python3 -m venv .venv
.venv/bin/pip install -U -r requirements.txt curl_cffi yt-dlp-ejs
.venv/bin/python -m playwright install --with-deps firefox
cp .env.example .env   # fill BOT_TOKEN/API_ID/API_HASH/ALLOWED_USERS
.venv/bin/python -m bot_core.main
```
Update: `cd /opt/url-bin && git pull && systemctl restart url-bin`
(if running as a systemd service). Restarting clears queued jobs.

## Commands
- `/start` — version + ready check
- `/status` — uptime, CPU, RAM, disk, network, ongoing links

## Known limits
- Bunkr signing (`glb-apisign.cdn.cr`) blocks some IPs with 403
  (datacenter/VPS and some others). The bot tries native, browser and
  gallery-dl routes, plus optional `BUNKR_PROXY` / `BUNKR_SIGN_RELAY`
  in `.env`. If your IP is blocked, no code change fixes it — use a
  residential proxy for signing or another network.
- YouTube needs Deno (installed above) and may need fresh
  `cookies-youtube.txt` (private-window export; cookies rotate).
- DRM, captchas and premium content without an account cannot download.

Version history: see `CHANGELOG.md`. Current version is shown by `/start`.
