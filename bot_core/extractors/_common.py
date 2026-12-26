import asyncio
import os
import re
import sys
from pathlib import Path

from ..jobs import Progress

ROOT = Path(__file__).resolve().parents[2]  # project root (/opt/url-bin)

IGNORED_SUFFIXES = {".part", ".ytdl", ".temp", ".tmp", ".json", ".aria2", ".txt", ".html"}
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def cookies_path() -> Path | None:
    """Return the cookies.txt path if it exists (COOKIES_FILE env or <root>/cookies.txt)."""
    raw = os.getenv("COOKIES_FILE", "cookies.txt")
    p = Path(raw)
    if not p.is_absolute():
        p = ROOT / p
    return p if p.is_file() else None


# Per-site cookie files: <root>/cookies-<site>.txt wins over shared cookies.txt.
# Needed because sites invalidate/rotate exported cookies at different rates
# (YouTube fastest) and one All-Sites export rarely stays valid for all.
_SITE_COOKIE_FILES = (
    (("youtube.com", "youtu.be"), "cookies-youtube.txt"),
    (("twitter.com", "x.com"), "cookies-twitter.txt"),
    (("instagram.com",), "cookies-instagram.txt"),
    (("tiktok.com",), "cookies-tiktok.txt"),
    (("facebook.com", "fb.watch"), "cookies-facebook.txt"),
)


def cookies_path_for(url: str) -> Path | None:
    """Cookies file for a URL (per-site file if present, else cookies.txt).

    YouTube: export from a private window and never browse with that session
    again, or YouTube rotates and kills the exported copy.
    """
    host = (url or "").lower()
    for domains, filename in _SITE_COOKIE_FILES:
        if any(d in host for d in domains):
            site_file = ROOT / filename
            if site_file.is_file():
                return site_file
            break
    return cookies_path()


def clean_error(text: str, limit: int = 700) -> str:
    text = ANSI.sub("", text or "").strip()
    return text[-limit:]


def collect_files(job_dir: Path, max_bytes: int) -> list[Path]:
    out: list[Path] = []
    for p in sorted(job_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() in IGNORED_SUFFIXES:
            continue
        if p.stat().st_size <= max_bytes:
            out.append(p)
    return out


async def run_gallery_dl(
    url: str,
    job_dir: Path,
    max_bytes: int,
    timeout: int = 1800,
    progress: Progress | None = None,
) -> tuple[list[Path], str]:
    """Run gallery-dl into job_dir. Returns (files, stderr_text)."""
    cmd = [
        sys.executable, "-m", "gallery_dl",
        "-D", str(job_dir),                # flat output, no sub-folders
        "--filesize-max", str(max_bytes),
        "--no-skip",
    ]
    cookies = cookies_path_for(url)
    if cookies:
        cmd += ["--cookies", str(cookies)]
    cmd.append(url)

    if progress:
        progress.watch_dir = job_dir
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.CancelledError:  # user pressed Cancel
        proc.kill()
        await proc.wait()
        raise
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise TimeoutError("gallery-dl timed out.")

    return collect_files(job_dir, max_bytes), clean_error(stderr.decode("utf-8", "ignore"))
