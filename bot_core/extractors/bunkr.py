import asyncio
import sys
from pathlib import Path
from urllib.parse import urlparse

from ..jobs import Progress
from ._common import clean_error, cookies_path, run_gallery_dl
from .direct_url import download_direct

MEDIA_EXTENSIONS = (
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v",
    ".jpg", ".jpeg", ".png", ".gif", ".webp",
    ".zip", ".rar", ".7z",
)


async def _resolve_urls(url: str) -> list[str]:
    """Ask gallery-dl for the real CDN links only (no download) so we can show a real progress bar."""
    cmd = [sys.executable, "-m", "gallery_dl", "-g", url]
    cookies = cookies_path()
    if cookies:
        cmd[3:3] = ["--cookies", str(cookies)]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    out, _ = await asyncio.wait_for(proc.communicate(), timeout=90)
    return [ln.strip() for ln in out.decode("utf-8", "ignore").splitlines() if ln.strip().startswith("http")]


async def download_bunkr(
    url: str, job_dir: Path, max_bytes: int, progress: Progress | None = None
) -> list[Path]:
    """Bunkr file (/f/, /v/, /i/, /d/) or album (/a/).

    1) gallery-dl -g resolves the CDN link(s) -> we download them ourselves (real % / speed / ETA).
    2) If that fails for any reason, fall back to a plain gallery-dl download (size/speed only).
    """
    job_dir.mkdir(parents=True, exist_ok=True)

    try:
        links = await _resolve_urls(url)
        files: list[Path] = []
        for i, link in enumerate(links, 1):
            got = await download_direct(
                link, job_dir, max_bytes, headers={"Referer": "https://bunkr.cr/"}, progress=progress
            )
            files += got
            if progress and len(links) > 1:
                progress.name = f"({i}/{len(links)}) {progress.name}"
        if files:
            return files
    except Exception:
        for p in job_dir.glob("*"):  # wipe partial files before fallback
            if p.is_file():
                p.unlink(missing_ok=True)

    files, err = await run_gallery_dl(url, job_dir, max_bytes, progress=progress)
    if files:
        return files

    if urlparse(url).path.lower().endswith(MEDIA_EXTENSIONS):
        return await download_direct(
            url, job_dir, max_bytes, headers={"Referer": "https://bunkr.cr/"}, progress=progress
        )

    raise RuntimeError(
        "Bunkr download failed. Try again later, or update with: "
        "pip install -U gallery-dl\n" + (err or "gallery-dl returned no files.")
    )
