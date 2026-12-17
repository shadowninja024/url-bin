import asyncio
from pathlib import Path
from typing import Any
import yt_dlp


def _extract_sync(url: str, job_dir: Path, max_bytes: int) -> list[Path]:
    ydl_opts: dict[str, Any] = {
        "outtmpl": str(job_dir / "%(title).80s-%(id)s.%(ext)s"),
        "format": f"bestvideo[filesize<={max_bytes}]+bestaudio[filesize<={max_bytes}]/best[filesize<={max_bytes}]/best",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "max_filesize": max_bytes,
        "nocheckcertificate": True,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        ydl.download([url])

    files: list[Path] = []
    for path in sorted(job_dir.iterdir()):
        if not path.is_file():
            continue
        if path.suffix.lower() in {".part", ".ytdl", ".temp"}:
            continue
        if path.stat().st_size <= max_bytes:
            files.append(path)
    return files


async def download_social(url: str, job_dir: Path, max_bytes: int) -> list[Path]:
    return await asyncio.to_thread(_extract_sync, url, job_dir, max_bytes)
  
