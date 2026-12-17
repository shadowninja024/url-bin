from pathlib import Path
from urllib.parse import urlparse

from ._common import run_gallery_dl
from .direct_url import download_direct

MEDIA_EXTENSIONS = (
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v",
    ".jpg", ".jpeg", ".png", ".gif", ".webp",
    ".zip", ".rar", ".7z",
)


async def download_bunkr(url: str, job_dir: Path, max_bytes: int) -> list[Path]:
    """Download a Bunkr file (/f/, /v/, /i/, /d/) or album (/a/) with gallery-dl.

    gallery-dl resolves the real CDN link (Bunkr's API/encryption changes often and
    gallery-dl is kept up to date), so we do NOT scrape the page HTML any more -
    that was what made the bot send every thumbnail/logo on the page.
    """
    job_dir.mkdir(parents=True, exist_ok=True)

    files, err = await run_gallery_dl(url, job_dir, max_bytes)
    if files:
        return files

    # Direct CDN link to a media file that gallery-dl didn't recognise
    if urlparse(url).path.lower().endswith(MEDIA_EXTENSIONS):
        return await download_direct(
            url, job_dir, max_bytes, headers={"Referer": "https://bunkr.cr/"}
        )

    raise RuntimeError(
        "Bunkr download failed. Try again later, or update with: "
        "pip install -U gallery-dl\n" + (err or "gallery-dl returned no files.")
    )
