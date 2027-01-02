# url-bin changelog

## v1.7.5 — 2027-01-02
- Optimising no longer re-encodes video (1080p libx264 took 24+ min
  at 29% and ate RAM on 1-core VPS). Remux copy only, seconds.
  OPTIMIZE_REENCODE=1 in .env restores re-encode (ultrafast).

## v1.7.4 — 2027-01-02
- KBJ popup ads: auto-close popup tabs, click player centre only
  (corner clicks hit ad overlays); repeated centre clicks burn
  through ad popups to real play.

## v1.7.3 — 2027-01-02
- KBJ: do not abort stream requests (aborting ad prevented player
  reaching real stream); settle 25s -> 45s so pre-roll finishes.

## v1.7.2 — 2027-01-02
- KBJ: always open player embed directly (kbj-dl repo method);
  main page only serves pre-roll ad streams, embed serves real one.

## v1.7.1 — 2027-01-02
- KBJ ad fix: collect all player streams (was first only = pre-roll
  ad, sent 570 KB ad file), drop ad-network URLs, ffprobe duration
  rank longest first, refuse if only short/ad streams found.

## v1.7.0 — 2027-01-01
- Bunkr mid-download drop (ContentLengthError): attempts 3 -> 5
  with longer backoff, honest CDN-drop/rate-limit error instead of
  stale signing/IP-block message.

## v1.6.9 — 2027-01-01
- Bunkr CDN 429 fix: range parts 16 -> 4 (BunkrDownloader repo
  uses max 3 concurrent), 429 retry with 10-40s backoff, honest
  rate-limit error message.

## v1.6.8 — 2026-12-30
- /getcookies sends this bot's cookie files to owner; sending or
  forwarding a cookies*.txt file to a bot saves it automatically
  (active immediately). Sync cookies PC <-> VPS via Telegram.

## v1.6.7 — 2026-12-30
- curl_cffi added to requirements (yt-dlp chrome impersonation on
  PC bot failed without it); impersonation only when importable.

## v1.6.6 — 2026-12-30
- Pipelined album upload deletes each file right after Telegram
  upload, so big albums cannot fill the VPS disk. Download pauses
  when more than 4 uploads are queued (backpressure).

## v1.6.5 — 2026-12-30
- Fix /update restart on Windows (execv path-with-spaces error):
  spawn new process and exit instead.

## v1.6.4 — 2026-12-30
- Fix /update: missing sys import.

## v1.6.3 — 2026-12-30
- Album status shows files uploading right now (pipeline uploads
  were running but invisible until first file finished).

## v1.6.2 — 2026-12-30
- /update command: git pull + pip install + restart bot in place
  from Telegram (VPS and PC), no need to touch the machine.
  Queued jobs lost on restart, like any restart.

## v1.6.1 — 2026-12-30
- /cleanup command clears old download folders (active jobs safe)
  and reports freed space; auto-cleanup every 6 hours + on boot.

## v1.6.0 — 2026-12-30
- Bunkr album pipelined upload: each file uploads to Telegram as
  soon as its download finishes (2 parallel), status shows uploaded
  count, instead of waiting for whole album then uploading.

## v1.5.9 — 2026-12-30
- Album progress: status shows [current/total] file, album
  downloaded/remaining count, album bytes so far; final Done
  message shows files sent, total size, total time.

## v1.5.8 — 2026-12-30
- Bunkr album fix: albumFiles parsing used last occurrence (0 ids on
  pages mentioning it again -> slow gallery-dl fallback, stuck 0 B).
  Now parses from first occurrence, signs album files 8-parallel,
  signer discovery cached per run.

## v1.5.7 — 2026-12-30
- Parallel downloading (reel Sagar shared: servers limit per
  connection, many connections = faster): direct + Bunkr range
  workers 8 -> 16, aria2 connections/split 8 -> 16. yt-dlp already
  16 concurrent fragments, upload already 8 parallel.

## v1.5.6 — 2026-12-30
- Universal stall guard: a download layer with no progress for 90s
  is cancelled and next layer tries, instead of hanging on a tiny
  template/segment file at 0 B/s.

## v1.5.5 — 2026-12-30
- Universal: HLS init segments disguised as .mp4 (media=hls in URL)
  deprioritised below plain MP4; tiny (<512 KB) video results
  rejected as segments instead of being sent (lesbify 17.7 KB file).

## v1.5.4 — 2026-12-30
- Bunkr downloads use 8 parallel range connections for files >=8 MB
  (CDN throttles single connection to ~100 KB/s). Falls back to
  single connection when server does not accept ranges.

## v1.5.3 — 2026-12-30
- Bunkr signer auto-discovery: before signing, scan dl.bunkr.cr file
  page + bunkr.cr for current *.cdn.cr sign/api hosts and try those
  first, then known hosts. A future signer move should self-heal.

## v1.5.2 — 2026-12-30
- Bunkr signer host corrected to sign-1sze5u7f.cdn.cr (from
  BunkrDownloader repo Sagar shared; verified 200 vs glb-apisign
  403 from same IP). glb-apisign kept as fallback host.

## v1.5.1 — 2026-12-30
- Bunkr browser-sign like a manual download: stay on dl.bunkr.cr/file
  page and fetch the sign URL in-page (cookies/referer/CORS context),
  fallback click Download button and capture signed URL. Previous
  top-level navigation to sign URL lost context and got 403 even on
  home IP where manual browser download works.

## v1.5.0 — 2026-12-30
- Final standalone release: INSTALL-PC.bat at repo root (complete
  one-run Windows setup + verification), full README (Windows + VPS
  setup, .env, cookies, commands, known limits) so anyone can run
  the bot from the repo alone without help.

## v1.4.7 — 2026-12-30
- Complete one-run Windows installer: all winget tools, code,
  venv, packages, Playwright Firefox, shortcuts, then verifies
  imports/fast crypto/ffmpeg/aria2/deno/git/headless Firefox and
  .env presence in the same run. UPDATE-BOT same verify step.

## v1.4.6 — 2026-12-30
- UPDATE-BOT.bat also installs Playwright Firefox (installer step
  was skipped when package install failed earlier, so browser-sign
  fallback had no browser).

## v1.4.5 — 2026-12-30
- /status real values on Windows via psutil (CPU, RAM, network,
  server uptime) instead of n/a. Linux /proc path unchanged.

## v1.4.4 — 2026-12-30
- /status no longer crashes on Windows (sysinfo read Linux /proc).
  CPU/RAM/network show n/a there; disk/uptime/jobs still shown.

## v1.4.3 — 2026-12-30
- Windows fast crypto: TgCrypto-pyrofork (prebuilt win_amd64 wheel
  for Python 3.12, verified on PyPI) instead of pure-Python AES.
  Upload encryption no longer the bottleneck on PC bot.

## v1.4.2 — 2026-12-30
- tgcrypto skipped on Windows (no wheel for Python 3.12, needs
  Visual C++ Build Tools to compile; failure blocked whole package
  install incl. dotenv). Pyrogram works without it, slightly slower
  crypto. VPS/Linux unchanged.

## v1.4.1 — 2026-12-30
- Windows installer fix: packages install via .venv\Scripts\python
  -m pip explicitly (activate/pip could target wrong Python, leaving
  dotenv missing), with import check and clear error stop.

## v1.4.0 — 2026-12-30
- Windows PC/laptop edition: windows/install-url-bin-pc.bat installs
  Python/Git/ffmpeg/aria2/Deno, clones the bot, sets up venv +
  packages + headless Firefox, creates START-BOT/UPDATE-BOT.
  Run as a second bot (own BotFather token) on home IP so Bunkr
  signing passes; VPS bot stays untouched.

## v1.3.7 — 2026-12-29
- Bunkr sign relay: set BUNKR_SIGN_RELAY to a Cloudflare Worker
  (relay/bunkr-sign-worker.js) so signing leaves from a Cloudflare
  IP instead of the blocked VPS IP.

## v1.3.6 — 2026-12-29
- Bunkr self-heal: on resolve failure the bot upgrades its own
  gallery-dl + curl_cffi in the venv and retries once automatically.
  No manual pip step. Error now names the sign-IP block plainly.

## v1.3.5 — 2026-12-29
- Bunkr sign 403: curl_cffi Chrome/Firefox TLS impersonation for the
  signer; browser fallback navigates straight to the sign URL
  (in-page fetch died with NetworkError/CORS).

## v1.3.4 — 2026-12-29
- Bunkr sign 403: signer now tries plain / dl.bunkr.cr / bunkr.cr /
  full-browser header shapes, then a real headless-browser fetch.

## v1.3.3 — 2026-12-29
- Bunkr failure message now includes the native resolver's own error
  reason (was only in journalctl), so the failing layer is visible in chat.

## v1.3.2 — 2026-12-29
- Native Bunkr resolver (page file ids -> dl.bunkr.cr/api/_001_v2 ->
  glb-apisign.cdn.cr/sign, mirror-domain fallback on Cloudflare
  challenge). Bunkr no longer depends on the VPS gallery-dl version;
  gallery-dl remains as fallback only.

## v1.3.1 — 2026-12-29
- Bunkr /sign 404 (Bunkr moved signing to glb-apisign.cdn.cr; old
  gallery-dl calls dead bunkr.fi/bunkr.by hosts, every file fails) now
  reported as outdated gallery-dl with the exact update command, instead
  of the misleading CDN-refused message. requirements: gallery-dl>=1.32.23.

## v1.3.0 — 2026-12-27
- Upload speed: Pyrogram `max_concurrent_transmissions` 1 (default) -> 8
  (`UPLOAD_PARALLEL` in .env to tune), workers=8. Multiple jobs/files now
  upload to Telegram in parallel instead of one at a time. Startup log
  shows whether fast tgcrypto AES is active (pure-Python fallback is slow).
- Download speed: yt-dlp concurrent fragments 8 -> 16 (social + KBJ HLS),
  direct-link parallel range workers 4 -> 8, aria2 split/connections 4 -> 8.

## v1.2.0 — 2026-12-26
- Bunkr album links (/a/...) download every file in the album (already
  supported via gallery-dl resolving; same-named album files no longer
  overwrite each other).

## v1.1.0 — 2026-12-26
- Per-site cookie files: `cookies-youtube.txt`, `cookies-twitter.txt`,
  `cookies-instagram.txt`, `cookies-tiktok.txt`, `cookies-facebook.txt`
  (each wins over shared `cookies.txt` for its site; gallery-dl included).
- YouTube picker: "Audio only (MP3)" always offered; restricted 360p-only
  lists retry via TV/VR clients for full qualities.
- Version shown in /start.

## v1.0.0 — 2026-12-25
- Bunkr fix (IPv4, fresh-link retries, host-naming errors).
- BornToBeFuck + BoldWebSeries extractors; universal fallback for any site
  (page scrape, embeds, yt-dlp, gallery-dl, browser sniffing; ads/junk
  rejected, short clips never sent).
- Speed: concurrent fragments + parallel range downloads.
- 4x4 contact-sheet video thumbnails (thumbnail only, no preview photo);
  fast-path stream optimizing.
- YouTube quality picker (qualities + sizes as buttons, user selects);
  needs Deno + yt-dlp-ejs on the VPS and cookies-youtube.txt exported from
  a private window.
