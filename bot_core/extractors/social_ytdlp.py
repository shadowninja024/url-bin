import asyncio
from pathlib import Path
from typing import Any

import yt_dlp

from ..jobs import Progress
from ._common import clean_error, collect_files, cookies_path, run_gallery_dl


def _extract_sync(url: str, job_dir: Path, max_bytes: int, progress: Progress | None) -> list[Path]:
    # "?" = keep formats whose size is unknown (most sites don't report it)
    fmt = (
        f"bv*[vcodec^=avc1][filesize<=?{max_bytes}]+ba[ext=m4a][filesize<=?{max_bytes}]"
        f"/bestvideo[filesize<=?{max_bytes}]+bestaudio[filesize<=?{max_bytes}]"
        f"/best[filesize<=?{max_bytes}]/best"
    )
    ydl_opts: dict[str, Any] = {
        "outtmpl": str(job_dir / "%(title).80s-%(id)s.%(ext)s"),
        "format": fmt,
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "max_filesize": max_bytes,
        "retries": 3,
        "concurrent_fragment_downloads": 8,
        "http_chunk_size": 10 * 1024 * 1024,
        # YouTube needs a JS runtime for signatures; use whichever is installed
        "js_runtimes": {"deno": {}, "node": {}},
    }
    def hook(d: dict) -> None:
        if progress is None or d.get("status") != "downloading":
            return
        progress.name = Path(d.get("filename") or "").name or progress.name
        progress.total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
        progress.done = int(d.get("downloaded_bytes") or 0)

    ydl_opts["progress_hooks"] = [hook]
    try:  # browser TLS fingerprint; only when curl_cffi is installed,
        # otherwise yt-dlp errors out instead of downloading
        import curl_cffi  # noqa: F401
        from yt_dlp.networking.impersonate import ImpersonateTarget

        ydl_opts["impersonate"] = ImpersonateTarget.from_str("chrome")
    except Exception:
        pass
    cookies = cookies_path()
    if cookies:
        ydl_opts["cookiefile"] = str(cookies)

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])

    return collect_files(job_dir, max_bytes)


async def download_social(
    url: str, job_dir: Path, max_bytes: int, progress: Progress | None = None
) -> list[Path]:
    job_dir.mkdir(parents=True, exist_ok=True)

    ytdlp_error = ""
    try:
        files = await asyncio.to_thread(_extract_sync, url, job_dir, max_bytes, progress)
        if files:
            return files
        ytdlp_error = "yt-dlp finished but produced no files."
    except Exception as exc:  # yt-dlp raises DownloadError for most failures
        ytdlp_error = clean_error(str(exc))

    # Fallback: gallery-dl (image posts, carousels, tweets with photos, ...)
    try:
        files, gdl_err = await run_gallery_dl(url, job_dir, max_bytes, progress=progress)
        if files:
            return files
    except Exception as exc:
        gdl_err = clean_error(str(exc))

    hint = ""
    low = (ytdlp_error + gdl_err).lower()
    if any(k in low for k in ("login", "cookies", "empty media", "rate-limit", "sign in", "403")):
        hint = (
            "\n\nThis site needs you to be logged in. Put a cookies.txt (exported from a "
            "logged-in browser) in the bot folder and restart the bot."
            if not cookies_path()
            else "\n\nYour cookies.txt may be expired - export a fresh one and restart the bot."
        )
    raise RuntimeError(f"{ytdlp_error}\n\n[gallery-dl] {gdl_err}".strip() + hint)
