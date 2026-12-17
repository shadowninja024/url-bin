import asyncio
import importlib
import re
import sys
from argparse import Namespace
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import aiohttp
from bs4 import BeautifulSoup

from .direct_url import download_direct

MEDIA_EXTENSIONS = (
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v",
    ".jpg", ".jpeg", ".png", ".gif", ".webp",
    ".zip", ".rar", ".7z",
)


def _has_bunkr_src() -> bool:
    try:
        importlib.import_module("src.downloaders.album_downloader")
        importlib.import_module("src.crawlers.crawler_utils")
        return True
    except ImportError:
        return False


def _build_bunkr_args(job_dir: Path, max_retries: int = 3) -> Namespace:
    return Namespace(
        url="",
        custom_path=str(job_dir),
        no_album_folder=True,
        no_download_folder=True,
        clean_name=True,
        disable_disk_check=True,
        max_retries=max_retries,
        rate_limit=None,
        disable_ui=True,
        dry_run=False,
    )


def _run_bunkr_src_sync(url: str, job_dir: Path, max_bytes: int) -> list[Path]:
    """Run BunkrDownloader's src pipeline into job_dir without Rich TUI."""
    # Ensure repo root is on sys.path when launched via `python -m bot_core.main`
    repo_root = str(Path(__file__).resolve().parents[2])
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)

    from src.crawlers.crawler_utils import extract_all_album_item_pages, get_download_info
    from src.downloaders.album_downloader import AlbumDownloader, MediaDownloader
    from src.managers.live_manager import initialize_managers
    from src.managers.session_manager import configure_session
    from src.misc.general_utils import fetch_page
    from src.misc.url_utils import get_host_page, get_identifier, normalize_url, resolve_url_type
    from src.models import AlbumInfo, DownloadInfo, RetryConfig, SessionInfo, UrlInfo

    async def _async_runner() -> None:
        args = _build_bunkr_args(job_dir=job_dir)
        configure_session(args)
        live_manager = initialize_managers(disable_ui=True)

        validated_url = normalize_url(url)
        soup = await fetch_page(validated_url)
        if soup is None:
            raise RuntimeError(f"Could not fetch Bunkr page: {validated_url}")

        url_type = resolve_url_type(validated_url)
        url_info = UrlInfo(url=validated_url, url_type=url_type, soup=soup)
        identifier = get_identifier(url_info.url, soup=url_info.soup)

        session_info = SessionInfo(
            args=args,
            bunkr_status={},
            download_path=str(job_dir),
            rate_limiter=None,
        )

        if url_info.is_album:
            host_page = get_host_page(url_info.url)
            item_pages, item_dates = await extract_all_album_item_pages(
                url_info.soup,
                host_page,
                url_info.url,
            )
            album_info = AlbumInfo(
                album_id=identifier,
                item_pages=item_pages,
                item_dates=item_dates,
            )
            downloader = AlbumDownloader(
                session_info=session_info,
                album_info=album_info,
                live_manager=live_manager,
                cached_items={},
            )
            await downloader.download_album(max_retries=args.max_retries)
        else:
            download_link, filename, item_date = await get_download_info(
                url_info.url,
                url_info.soup,
                clean_name=True,
            )
            if not download_link:
                raise RuntimeError(f"Could not resolve download link for {url_info.url}")

            live_manager.add_overall_task(identifier, num_tasks=1)
            task = live_manager.add_task()
            media_downloader = MediaDownloader(
                session_info=session_info,
                download_info=DownloadInfo(
                    item_url=url_info.url,
                    download_link=download_link,
                    filename=filename,
                    task=task,
                    item_date=item_date,
                ),
                live_manager=live_manager,
                retry_config=RetryConfig(retries=args.max_retries),
            )
            await asyncio.to_thread(media_downloader.download)

    asyncio.run(_async_runner())

    collected: list[Path] = []
    for file_path in sorted(job_dir.rglob("*")):
        if not file_path.is_file():
            continue
        if file_path.suffix.lower() in {".part", ".tmp", ".json"}:
            continue
        if file_path.stat().st_size <= max_bytes:
            collected.append(file_path)
    return collected


def _extract_candidate_urls(html: str, base_url: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    candidates: list[str] = []

    for tag in soup.find_all(["video", "source", "a", "img"]):
        for attr in ("src", "href", "data-src"):
            val = tag.get(attr)
            if not val or not isinstance(val, str):
                continue
            full = urljoin(base_url, val.strip())
            parsed = urlparse(full)
            if parsed.scheme not in ("http", "https"):
                continue
            path_lower = parsed.path.lower()
            if any(path_lower.endswith(ext) for ext in MEDIA_EXTENSIONS) or "/d/" in path_lower:
                if full not in candidates:
                    candidates.append(full)

    for match in re.findall(r"https?://[^\s\"'<>]+", html):
        cleaned = match.rstrip("\\").rstrip(",")
        path_lower = urlparse(cleaned).path.lower()
        if any(path_lower.endswith(ext) for ext in MEDIA_EXTENSIONS) and cleaned not in candidates:
            candidates.append(cleaned)

    return candidates


async def _fallback_http_bunkr(url: str, job_dir: Path, max_bytes: int) -> list[Path]:
    if any(urlparse(url).path.lower().endswith(ext) for ext in MEDIA_EXTENSIONS):
        return await download_direct(url, job_dir, max_bytes)

    timeout = aiohttp.ClientTimeout(total=120, sock_connect=20, sock_read=60)
    headers: dict[str, Any] = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Referer": url,
    }

    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url, allow_redirects=True) as resp:
            resp.raise_for_status()
            html = await resp.text(errors="ignore")

    media_urls = _extract_candidate_urls(html, str(resp.url))
    if not media_urls:
        raise ValueError("No downloadable media links found on Bunkr page/album.")

    downloaded: list[Path] = []
    for media_url in media_urls:
        try:
            files = await download_direct(media_url, job_dir, max_bytes)
            downloaded.extend(files)
        except Exception:
            continue
        await asyncio.sleep(0.5)

    return downloaded


async def download_bunkr(url: str, job_dir: Path, max_bytes: int) -> list[Path]:
    """Download a Bunkr album or media item into job_dir, enforcing max_bytes."""
    job_dir.mkdir(parents=True, exist_ok=True)
    if _has_bunkr_src():
        files = await asyncio.to_thread(_run_bunkr_src_sync, url, job_dir, max_bytes)
        if files:
            return files

    return await _fallback_http_bunkr(url, job_dir, max_bytes)
  
