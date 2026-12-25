"""Universal extractor: the fallback for every site without its own script.

Routing order in the bot: Bunkr / BornToBeFuck / BoldWebSeries / KBJ /
social domains get their dedicated extractors, plain file links
(.mp4, .zip, ...) go to the direct downloader, and EVERYTHING else
lands here. Layers, fastest first:

1) Page scrape: fetch the HTML and look for embedded stream/file
   links (.m3u8, .mpd, .mp4, .webm). Ad-network media is dropped
   and candidates are duration-probed with ffprobe: ads/previews
   are seconds long, the actual video is minutes, so only
   known-long (or unprobeable) candidates are downloaded here;
   short ones are kept only as a last-resort fallback.
2) Embedded players: <iframe> embeds and og:video / twitter:player
   URLs are followed one level (yt-dlp knows most embed hosts like
   DoodStream/FileMoon/Streamtape; otherwise scrape the embed page).
3) yt-dlp on the page URL: covers ~1800 sites with dedicated
   extractors plus a generic extractor, best format + merge.
4) gallery-dl on the page: albums/galleries and sites yt-dlp misses.
5) Headless-browser stream sniffing (KBJ engine): opens the page,
   clicks play, captures the stream the player requests.
6) Direct download of the URL itself, if it turns out to be a file
   served without a file extension (checked via Content-Type).

cookies.txt in the bot folder (if present) is used by the page
fetch, yt-dlp and gallery-dl, so login-only sites can work too.
"""
import asyncio
import html as html_lib
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

import aiohttp

from ..jobs import Progress
from ._common import clean_error, collect_files, run_gallery_dl
from .btbf import USER_AGENT, _download_media, _fetch_html, _page_title, find_media_urls, is_ad_media
from .direct_url import download_direct
from .kbj import _find_stream
from .social_ytdlp import _extract_sync as _ytdlp_extract

IFRAME_RE = re.compile(r"""<iframe[^>]+src=["']([^"']+)["']""", re.I)
META_EMBED_RES = (
    re.compile(r'<meta[^>]+property=["\'](?:og:video(?::url)?|twitter:player)["\'][^>]+content=["\']([^"\']+)', re.I),
    re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\'](?:og:video(?::url)?|twitter:player)["\']', re.I),
)
# iframe hosts that are ads/trackers/widgets, never the video player
JUNK_EMBED_HINTS = (
    "doubleclick", "googlesyndication", "google-analytics", "googletagmanager",
    "exoclick", "juicyads", "trafficjunky", "popads", "popcash", "adsterra",
    "recaptcha", "disqus", "facebook.com/plugins", "platform.twitter",
    "ads.", "adservice", "analytics", "histats", "histats", "cloudflareinsights",
)


def find_embeds(page_html: str, base_url: str) -> list[str]:
    """Embedded-player URLs from the page, ads/trackers filtered out."""
    text = html_lib.unescape(page_html).replace("\\/", "/")
    candidates: list[str] = []
    for pattern in META_EMBED_RES:
        candidates += pattern.findall(text)
    candidates += IFRAME_RE.findall(text)
    embeds: list[str] = []
    for candidate in candidates:
        absolute = urljoin(base_url, candidate.strip())
        if not absolute.startswith("http"):
            continue
        low = absolute.lower()
        if any(hint in low for hint in JUNK_EMBED_HINTS):
            continue
        if absolute.rstrip("/") == base_url.rstrip("/"):
            continue
        if absolute not in embeds:
            embeds.append(absolute)
    return embeds[:4]


async def _head_content_type(url: str) -> str:
    headers = {"User-Agent": USER_AGENT}
    timeout = aiohttp.ClientTimeout(total=30, sock_connect=15, sock_read=15)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.head(url, allow_redirects=True) as resp:
            return (resp.headers.get("Content-Type") or "").lower()


# Ads/previews are seconds long; the actual video is usually minutes.
# Anything probed shorter than this is treated as ad/preview and only
# used as a last resort if every other layer fails.
MIN_REAL_SECONDS = 40


async def _probe_duration(media_url: str, referer: str) -> float | None:
    """Duration in seconds via ffprobe, or None if it cannot be probed."""
    headers = f"Referer: {referer}\r\nUser-Agent: {USER_AGENT}\r\n"
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-headers", headers,
            "-show_entries", "format=duration", "-of", "csv=p=0", media_url,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=25)
        return float(out.decode().strip().splitlines()[0])
    except Exception:
        return None


async def _rank_media(media_urls: list[str], referer: str) -> tuple[list[str], list[str]]:
    """Split candidates into (real-video candidates, short/ad fallback).

    Ad-network media is dropped entirely. The rest are duration-probed:
    known-long (>= MIN_REAL_SECONDS) first in original score order, then
    unprobeable ones; known-short ones go to the fallback list.
    """
    candidates = [u for u in media_urls if not is_ad_media(u)][:8]
    if not candidates:
        return [], []
    durations = await asyncio.gather(*(_probe_duration(u, referer) for u in candidates))
    long_enough = [u for u, d in zip(candidates, durations) if d is not None and d >= MIN_REAL_SECONDS]
    unknown = [u for u, d in zip(candidates, durations) if d is None]
    short = [u for u, d in zip(candidates, durations) if d is not None and d < MIN_REAL_SECONDS]
    return long_enough + unknown, short


def _clear(job_dir: Path) -> None:
    for f in job_dir.glob("*"):
        if f.is_file():
            f.unlink(missing_ok=True)


async def download_universal(
    url: str, job_dir: Path, max_bytes: int, progress: Progress | None = None
) -> list[Path]:
    """Any site without a dedicated extractor."""
    job_dir.mkdir(parents=True, exist_ok=True)
    url = url.strip()
    errors: list[str] = []
    title = "video"
    embeds: list[str] = []
    short_fallback: list[tuple[str, str]] = []  # (media_url, referer) probed <40s

    # 1) Page scrape for embedded stream/file links
    try:
        page_html = await _fetch_html(url, domain=urlparse(url).hostname or "")
        title = _page_title(page_html, url)
        embeds = find_embeds(page_html, url)
        media_urls, short = await _rank_media(find_media_urls(page_html, url), url)
        short_fallback += [(u, url) for u in short]
        for media_url in media_urls[:3]:
            try:
                return await _download_media(media_url, url, title, job_dir, max_bytes, progress)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                errors.append(f"embedded stream: {clean_error(str(exc), 250)}")
        if not media_urls:
            errors.append("no real-video stream link in page HTML (only ads/previews or none)")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        errors.append(f"page fetch: {clean_error(str(exc), 250)}")

    # 2) Embedded players (iframe / og:video), one level deep
    for embed in embeds:
        # 2a) yt-dlp knows most embed hosts
        try:
            files = await asyncio.to_thread(_ytdlp_extract, embed, job_dir, max_bytes, progress)
            if files:
                return files
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            errors.append(f"embed yt-dlp ({urlparse(embed).hostname}): {clean_error(str(exc), 200)}")
        _clear(job_dir)
        # 2b) scrape the embed page itself
        try:
            embed_html = await _fetch_html(embed, domain=urlparse(embed).hostname or "")
            embed_media, embed_short = await _rank_media(find_media_urls(embed_html, embed), embed)
            short_fallback += [(u, embed) for u in embed_short]
            for media_url in embed_media[:2]:
                try:
                    return await _download_media(media_url, embed, title, job_dir, max_bytes, progress)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    errors.append(f"embed stream: {clean_error(str(exc), 200)}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            errors.append(f"embed fetch: {clean_error(str(exc), 200)}")

    # 3) yt-dlp on the page (dedicated extractors + generic)
    try:
        files = await asyncio.to_thread(_ytdlp_extract, url, job_dir, max_bytes, progress)
        if files:
            return files
        errors.append("yt-dlp produced no file")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        errors.append(f"yt-dlp: {clean_error(str(exc), 300)}")
    _clear(job_dir)

    # 4) gallery-dl (albums/galleries, sites yt-dlp misses)
    try:
        files, gdl_err = await run_gallery_dl(url, job_dir, max_bytes, progress=progress)
        if files:
            return files
        errors.append(f"gallery-dl: {clean_error(gdl_err, 200) or 'no files'}")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        errors.append(f"gallery-dl: {clean_error(str(exc), 200)}")
    _clear(job_dir)

    # 5) Headless-browser stream sniffing (KBJ engine)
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
            errors.append(f"browser sniff: {clean_error(msg, 250)}")

    # 5b) Last resort: a short clip found earlier (may be a legit short
    # video; only reached when every real-video layer above failed)
    for media_url, referer in short_fallback[:2]:
        try:
            return await _download_media(media_url, referer, title, job_dir, max_bytes, progress)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            errors.append(f"short clip fallback: {clean_error(str(exc), 200)}")

    # 6) The URL itself is a file without an extension?
    try:
        content_type = await _head_content_type(url)
        if content_type and "text/html" not in content_type:
            return await download_direct(url, job_dir, max_bytes, progress=progress)
        errors.append(f"URL serves {content_type or 'unknown type'}, not a file")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        errors.append(f"direct check: {clean_error(str(exc), 200)}")

    hint = ""
    joined = " ".join(errors).lower()
    if any(k in joined for k in ("403", "forbidden", "login", "sign in", "cookies", "private", "premium")):
        hint = (
            "\n\nThis site may need login or may block datacenter/VPS IPs. "
            "A cookies.txt from a logged-in browser in the bot folder may help."
        )
    raise RuntimeError(
        "Universal download failed for this link. Tried page scrape, embeds, "
        "yt-dlp, gallery-dl and browser sniffing.\n" + "\n".join(errors) + hint
    )
