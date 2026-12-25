"""BoldWebSeries (boldwebseries.com) extractor.

Episode pages look like
https://boldwebseries.com/<series>-episode-<n>-watch-online-bmaal/
and embed a direct signed MP4 link (cdn.azmaal.com, AWS-style
signature in the query string, valid for days) in the page HTML.
So the fast path is: fetch page -> extract the .mp4 link that
matches this episode -> download it directly with progress.

Fallbacks, same as the BornToBeFuck extractor: yt-dlp's generic
extractor on the page, then headless-browser stream sniffing
(KBJ engine) in case the site moves the link behind JS.
"""
import asyncio
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

from ..jobs import Progress
from ._common import clean_error, collect_files
from .btbf import _download_media, _fetch_html, _page_title, find_media_urls
from .kbj import _find_stream, _run_ytdlp


def _slug_tokens(url: str) -> set[str]:
    slug = urlparse(url).path.strip("/").lower()
    slug = re.sub(r"-watch-online.*$", "", slug)
    return {t for t in re.split(r"[^a-z0-9]+", slug) if t and t not in ("episode", "ep")}


def _pick_media(media_urls: list[str], page_url: str) -> list[str]:
    """Best-first, preferring the file that matches this episode's slug.

    Episode pages may also mention other episodes' files; the one whose
    filename shares the series name + episode number with the page URL
    is the right one.
    """
    tokens = _slug_tokens(page_url)
    episode = re.search(r"episode[- ]?(\d+)", page_url.lower())

    def score(media_url: str) -> int:
        name = unquote(urlparse(media_url).path).lower()
        points = sum(10 for t in tokens if t in name)
        if episode and re.search(rf"episode[- ]?{episode.group(1)}\b", name):
            points += 50
        if ".m3u8" in name:
            points += 5
        return points

    return sorted(media_urls, key=score, reverse=True)


def _title(page_html: str, url: str) -> str:
    title = _page_title(page_html, url)
    title = re.sub(r"\s*Watch Online\s*$", "", title, flags=re.I).strip(" ._-")
    return title or "boldwebseries_video"


async def download_boldwebseries(
    url: str, job_dir: Path, max_bytes: int, progress: Progress | None = None
) -> list[Path]:
    """BoldWebSeries episode page."""
    job_dir.mkdir(parents=True, exist_ok=True)
    url = url.strip()
    errors: list[str] = []
    title = "boldwebseries_video"

    # 1) Page HTML -> embedded signed MP4 (the normal case)
    try:
        page_html = await _fetch_html(url)
        title = _title(page_html, url)
        media_urls = _pick_media(find_media_urls(page_html, url), url)
        for media_url in media_urls[:3]:
            try:
                return await _download_media(media_url, url, title, job_dir, max_bytes, progress)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                errors.append(f"embedded file: {clean_error(str(exc), 300)}")
        if not media_urls:
            errors.append("no video link found in page HTML (send an episode page link, not the homepage/category)")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        errors.append(f"page fetch: {clean_error(str(exc), 300)}")

    # 2) yt-dlp generic extractor on the page itself
    try:
        out_path = job_dir / f"{title}.mp4"
        await _run_ytdlp(url, url, out_path, job_dir, progress)
        files = collect_files(job_dir, max_bytes)
        if files:
            return files
        errors.append("yt-dlp generic produced no file")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        errors.append(f"yt-dlp generic: {clean_error(str(exc), 300)}")
    for f in job_dir.glob("*"):
        if f.is_file():
            f.unlink(missing_ok=True)

    # 3) Headless-browser stream sniffing (KBJ engine)
    try:
        stream, referer, _kind = await _find_stream(url)
        return await _download_media(stream, referer, title, job_dir, max_bytes, progress)
    except asyncio.CancelledError:
        raise
    except ImportError:
        errors.append("playwright is not installed on the server")
    except Exception as exc:
        msg = str(exc)
        if "Executable doesn't exist" in msg:
            errors.append("browser missing on server: run playwright install --with-deps firefox")
        else:
            errors.append(f"browser sniff: {clean_error(msg, 300)}")

    raise RuntimeError("BoldWebSeries download failed.\n" + "\n".join(errors))
