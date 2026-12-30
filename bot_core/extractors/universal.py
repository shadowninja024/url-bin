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
from .kbj import _find_streams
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
    candidates += re.findall(r"""https?://[^\s"'<>\\]+/embed/[^\s"'<>\\]+""", text)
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


async def _rank_media(
    media_urls: list[str], referer: str
) -> tuple[list[str], list[str], list[str]]:
    """Split candidates into (known-long, unknown-duration, known-short).

    Ad-network media is dropped entirely. Only known-long candidates
    (>= MIN_REAL_SECONDS) are trusted immediately: an ad whose URL has
    no ad markers and cannot be probed remotely must not win over the
    yt-dlp/browser layers, so unknown-duration candidates are deferred
    until those layers have had their chance, and known-short ones are
    a last resort.
    """
    junk = (".js", ".mjs", ".css", ".html", ".htm", ".json", ".xml", ".map")
    candidates = [
        u for u in media_urls
        if not is_ad_media(u)
        and not urlparse(u).path.lower().endswith(junk)
    ][:8]
    print(f"[universal] rank candidates for {referer}: {candidates}", flush=True)
    if not candidates:
        return [], [], []
    durations = await asyncio.gather(*(_probe_duration(u, referer) for u in candidates))
    long_enough = [u for u, d in zip(candidates, durations) if d is not None and d >= MIN_REAL_SECONDS]
    unknown = [u for u, d in zip(candidates, durations) if d is None]
    short = [u for u, d in zip(candidates, durations) if d is not None and d < MIN_REAL_SECONDS]
    return long_enough, unknown, short


VIDEO_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v"}


async def _probe_local_duration(path: Path) -> float | None:
    try:
        proc = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration", "-of", "csv=p=0", str(path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=30)
        return float(out.decode().strip().splitlines()[0])
    except Exception:
        return None


async def _verified(files: list[Path], errors: list[str], label: str) -> list[Path] | None:
    """Reject a layer's result if it is only a short clip (ad/preview).

    Returns the files to accept, or None (files deleted) so the next
    layer gets its chance. Non-video results (image albums) and
    unprobeable files are accepted.
    """
    junk_suffixes = {".js", ".mjs", ".css", ".html", ".htm", ".json", ".xml", ".map"}
    junk = [f for f in files if f.suffix.lower() in junk_suffixes]
    if junk:
        print(f"[universal] {label}: rejecting junk files {[f.name for f in junk]}", flush=True)
        for f in junk:
            f.unlink(missing_ok=True)
        files = [f for f in files if f not in junk]
        if not files:
            errors.append(f"{label}: only junk files (JS/CSS/HTML), rejected")
            return None
    videos = [f for f in files if f.suffix.lower() in VIDEO_SUFFIXES]
    if not videos:
        return files
    tiny = [f for f in videos if f.stat().st_size < 512 * 1024]
    if tiny and len(tiny) == len(videos):
        errors.append(f"{label}: only tiny segment file(s) {[f.name for f in tiny]}, rejected")
        for f in files:
            f.unlink(missing_ok=True)
        return None
    durations = await asyncio.gather(*(_probe_local_duration(f) for f in videos))
    print(f"[universal] {label}: {[f.name for f in files]} durations={durations}", flush=True)
    if any(d is None or d >= MIN_REAL_SECONDS for d in durations):
        return files
    errors.append(
        f"{label}: downloaded only a {max(durations):.0f}s clip (ad/preview), rejected"
    )
    for f in files:
        f.unlink(missing_ok=True)
    return None


def _clear(job_dir: Path) -> None:
    for f in job_dir.glob("*"):
        if f.is_file():
            f.unlink(missing_ok=True)


async def _download_with_stall_guard(coro, progress, stall_seconds=90):
    """Cancel a layer that makes no download progress for stall_seconds."""
    task = asyncio.ensure_future(coro)
    last_done, last_change = -1, asyncio.get_event_loop().time()
    while not task.done():
        await asyncio.sleep(5)
        done = progress.done if progress else 0
        now = asyncio.get_event_loop().time()
        if done != last_done:
            last_done, last_change = done, now
        elif now - last_change > stall_seconds:
            task.cancel()
            raise RuntimeError(f"download stalled (no progress for {stall_seconds}s)")
    return task.result()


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
    unknown_fallback: list[tuple[str, str]] = []  # duration could not be probed

    # 1) Page scrape for embedded stream/file links
    try:
        page_html = await _fetch_html(url, domain=urlparse(url).hostname or "")
        title = _page_title(page_html, url)
        embeds = find_embeds(page_html, url)
        media_urls, unknown, short = await _rank_media(find_media_urls(page_html, url), url)
        unknown_fallback += [(u, url) for u in unknown]
        short_fallback += [(u, url) for u in short]
        for media_url in media_urls[:3]:
            try:
                files = await _download_with_stall_guard(_download_media(media_url, url, title, job_dir, max_bytes, progress), progress)
                verified = await _verified(files, errors, "page scrape")
                if verified:
                    return verified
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

    # 2) Embedded players (iframe / og:video), followed recursively:
    # players often nest (site -> embed host -> player host -> m3u8)
    visited_embeds: set[str] = set()

    async def try_embed(embed: str, referer: str, depth: int) -> list[Path] | None:
        if embed in visited_embeds or depth > 3:
            return None
        visited_embeds.add(embed)
        # 2a) yt-dlp knows most embed hosts
        try:
            files = await asyncio.to_thread(_ytdlp_extract, embed, job_dir, max_bytes, progress)
            if files:
                verified = await _verified(files, errors, "embed yt-dlp")
                if verified:
                    return verified
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            errors.append(f"embed yt-dlp ({urlparse(embed).hostname}): {clean_error(str(exc), 200)}")
        _clear(job_dir)
        # 2b) scrape the embed page itself
        try:
            embed_html = await _fetch_html(
                embed, domain=urlparse(embed).hostname or "", referer=referer
            )
            print(f"[universal] embed {embed} html={len(embed_html)} bytes", flush=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            errors.append(f"embed fetch ({urlparse(embed).hostname}): {clean_error(str(exc), 200)}")
            return None
        embed_media, embed_unknown, embed_short = await _rank_media(
            find_media_urls(embed_html, embed), embed
        )
        unknown_fallback.extend((u, embed) for u in embed_unknown)
        short_fallback.extend((u, embed) for u in embed_short)
        for media_url in embed_media[:2]:
            try:
                files = await _download_with_stall_guard(_download_media(media_url, embed, title, job_dir, max_bytes, progress), progress)
                verified = await _verified(files, errors, "embed scrape")
                if verified:
                    return verified
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                errors.append(f"embed stream: {clean_error(str(exc), 200)}")
        # 2c) nested player inside this embed
        for sub_embed in find_embeds(embed_html, embed):
            files = await try_embed(sub_embed, embed, depth + 1)
            if files:
                return files
        return None

    for embed in embeds:
        files = await try_embed(embed, url, 1)
        if files:
            return files

    # 3) yt-dlp on the page (dedicated extractors + generic)
    try:
        files = await asyncio.to_thread(_ytdlp_extract, url, job_dir, max_bytes, progress)
        if files:
            verified = await _verified(files, errors, "yt-dlp")
            if verified:
                return verified
        else:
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
            verified = await _verified(files, errors, "gallery-dl")
            if verified:
                return verified
        errors.append(f"gallery-dl: {clean_error(gdl_err, 200) or 'no files'}")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        errors.append(f"gallery-dl: {clean_error(str(exc), 200)}")
    _clear(job_dir)

    # 5) Headless-browser stream sniffing (KBJ engine). Collects every
    # stream the player requests (ad first, real video after), then
    # tries them duration-ranked and verified.
    try:
        sniffed = await _find_streams(url)
        referer = sniffed[0][1] if sniffed else url
        long_streams, unknown_streams, short_streams = await _rank_media(
            [stream for stream, _ref, _kind in sniffed], referer
        )
        short_fallback += [(u, referer) for u in short_streams]
        for stream in long_streams + unknown_streams:
            try:
                files = await _download_media(stream, referer, title, job_dir, max_bytes, progress)
                verified = await _verified(files, errors, "browser sniff")
                if verified:
                    return verified
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                errors.append(f"browser sniff stream: {clean_error(str(exc), 200)}")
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

    # 5a) Deferred unknown-duration candidates from the page/embeds:
    # every smarter layer has failed, so try them now (verified, so a
    # short ad still cannot be the final answer if a short-clip
    # fallback or direct file remains)
    for media_url, referer in unknown_fallback[:3]:
        try:
            files = await _download_media(media_url, referer, title, job_dir, max_bytes, progress)
            verified = await _verified(files, errors, "deferred candidate")
            if verified:
                return verified
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            errors.append(f"deferred candidate: {clean_error(str(exc), 200)}")

    # Known-short clips are NEVER sent: on ad-heavy sites they are ads,
    # and a clean failure beats delivering an ad. (A legit <40s video
    # will fail here with this note instead.)
    if short_fallback:
        errors.append(
            f"only short clips (<{MIN_REAL_SECONDS}s, likely ads) were found; not sending them"
        )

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
