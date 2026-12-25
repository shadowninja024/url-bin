"""BornToBeFuck (borntobefuck.com) extractor.

Video pages look like https://borntobefuck.com/watch/<id> and stream
over HLS (.m3u8 playlist + .ts segments) from a separate streaming
domain. There is no yt-dlp/gallery-dl extractor for the site, so:

1) Fetch the page HTML and look for the stream link (.m3u8 / .mp4)
   embedded in it -> download that (yt-dlp/ffmpeg for HLS, direct
   download for plain files), with the page as Referer.
2) If the HTML has no stream link, let yt-dlp's generic extractor
   try the page URL itself.
3) Last resort: sniff the stream with the headless browser, exactly
   like the KBJ extractor (reuses its _find_stream + downloaders,
   including the fake-header segment fallback).

Known site limits (not fixable in code):
- The site warns videos will not play with a VPN/ad-blocker; a
  datacenter VPS IP may be treated the same way and get 403s.
- Some videos are premium-only, and some pages only link out to
  Telegram instead of hosting a playable stream.
- If you have a logged-in account, a cookies.txt in the bot folder
  (same one the social extractor uses) is sent with page requests.
"""
import asyncio
import html as html_lib
import re
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

import aiohttp

from ..jobs import Progress
from ._common import clean_error, collect_files, cookies_path
from .direct_url import download_direct
from .kbj import _download_stripped, _find_stream, _run_ytdlp

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

MEDIA_RE = re.compile(
    r"""(?:https?:)?//[^\s"'<>\\]+?\.(?:m3u8|mp4|webm|mov)(?:\?[^\s"'<>\\]*)?"""
    r"""|/[^\s"'<>\\]+?\.(?:m3u8|mp4|webm|mov)(?:\?[^\s"'<>\\]*)?""",
    re.I,
)
TITLE_RES = (
    re.compile(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)', re.I),
    re.compile(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']', re.I),
    re.compile(r"<title[^>]*>([^<]+)</title>", re.I),
)


def _video_id(url: str) -> str:
    path = urlparse(url).path.rstrip("/")
    tail = path.rsplit("/", 1)[-1] if path else ""
    return re.sub(r"[^\w\-]", "_", unquote(tail))[:40] or "video"


def _page_title(page_html: str, url: str) -> str:
    for pattern in TITLE_RES:
        match = pattern.search(page_html)
        if match:
            title = html_lib.unescape(match.group(1)).strip()
            title = re.sub(r"\s*[-|]\s*(BornToBeFuck|BTBF).*$", "", title, flags=re.I)
            title = re.sub(r"[^\w.\- ()]", "_", title).strip(" ._-")
            if title:
                return title[:80]
    return f"btbf_{_video_id(url)}"


# Ad networks / ad markers: media from these is an ad, not the video.
AD_MEDIA_HINTS = (
    "exoclick", "exosrv", "exdynsrv", "juicyads", "trafficjunky", "trafficstars",
    "adsterra", "popads", "popcash", "doubleclick", "googlesyndication",
    "adnxs", "adsrvr", "smartadserver", "adform", "criteo", "taboola",
    "outbrain", "mgid", "revcontent", "adcash", "hilltopads", "clickadu",
    "propellerads", "monetag", "yllix", "admaven", "ad-maven", "galaksion",
    "plugrush", "eroadvertising", "twinred", "adnium", "syndication",
    "adserver", "adnetwork", "adservice", "adskeeper", "adspyglass",
    "vast", "vpaid", "preroll", "pre-roll", "midroll", "banner",
    "advert", "sponsor", "popup", "popunder", "/ads/", "/ad/",
)


def is_ad_media(media_url: str) -> bool:
    low = media_url.lower()
    return any(hint in low for hint in AD_MEDIA_HINTS)


def _media_score(media_url: str) -> int:
    low = media_url.lower()
    if is_ad_media(media_url):
        return -1000
    score = 0
    if ".m3u8" in low:
        score += 50
        if "master" in low:
            score += 40  # master playlist lets yt-dlp pick the best quality
        elif any(k in low for k in ("index", "playlist", "main")):
            score += 10
    for res, points in (("2160", 40), ("1440", 35), ("1080", 30), ("720", 20), ("480", 10), ("360", 5)):
        if res in low:
            score += points
            break
    if any(k in low for k in ("preview", "trailer", "thumb", "sample", "teaser", "poster")):
        score -= 100
    return score


def find_media_urls(page_html: str, base_url: str) -> list[str]:
    """All stream/file links embedded in the page, best first."""
    text = html_lib.unescape(page_html).replace("\\/", "/")
    found: list[str] = []
    for match in MEDIA_RE.finditer(text):
        candidate = match.group(0).rstrip(").,;")
        absolute = urljoin(base_url, candidate)
        if absolute.startswith("http") and absolute not in found:
            found.append(absolute)
    return sorted(found, key=_media_score, reverse=True)


def _cookie_header(domain: str = "borntobefuck.com") -> str | None:
    """Netscape cookies.txt -> Cookie header for `domain`, if present."""
    path = cookies_path()
    if not path:
        return None
    pairs = []
    try:
        for line in path.read_text("utf-8", "ignore").splitlines():
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7 and domain and domain in parts[0].lstrip("."):
                pairs.append(f"{parts[5]}={parts[6]}")
    except OSError:
        return None
    return "; ".join(pairs) or None


async def _fetch_html(url: str, domain: str = "borntobefuck.com", referer: str = "") -> str:
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    if referer:
        headers["Referer"] = referer
    cookie = _cookie_header(domain)
    if cookie:
        headers["Cookie"] = cookie
    timeout = aiohttp.ClientTimeout(total=60, sock_connect=20, sock_read=30)
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        async with session.get(url, allow_redirects=True) as resp:
            resp.raise_for_status()
            return await resp.text(errors="ignore")


async def _download_media(
    media_url: str,
    referer: str,
    title: str,
    job_dir: Path,
    max_bytes: int,
    progress: Progress | None,
) -> list[Path]:
    if ".m3u8" in media_url.lower() or media_url.lower().split("?")[0].endswith(".mpd"):
        out_path = job_dir / f"{title}.mp4"
        try:
            await _run_ytdlp(media_url, referer, out_path, job_dir, progress)
        except RuntimeError as first_err:
            for f in job_dir.glob("*"):
                if f.is_file():
                    f.unlink(missing_ok=True)
            try:
                await _download_stripped(media_url, referer, out_path, job_dir, progress)
            except Exception as second_err:
                raise RuntimeError(
                    f"Stream download failed: {second_err}\n\nFirst attempt: {str(first_err)[-300:]}"
                ) from None
        files = collect_files(job_dir, max_bytes)
        if not files:
            raise RuntimeError("Stream download finished but produced no file within the size limit.")
        return files
    return await download_direct(
        media_url, job_dir, max_bytes, headers={"Referer": referer}, progress=progress
    )


async def download_btbf(
    url: str, job_dir: Path, max_bytes: int, progress: Progress | None = None
) -> list[Path]:
    """BornToBeFuck video page (/watch/<id>)."""
    job_dir.mkdir(parents=True, exist_ok=True)
    url = url.strip()
    errors: list[str] = []
    title = f"btbf_{_video_id(url)}"
    telegram_only = False

    # 1) Page HTML -> embedded stream link
    try:
        page_html = await _fetch_html(url)
        title = _page_title(page_html, url)
        telegram_only = "t.me/" in page_html and not find_media_urls(page_html, url)
        for media_url in find_media_urls(page_html, url)[:3]:
            try:
                return await _download_media(media_url, url, title, job_dir, max_bytes, progress)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                errors.append(f"embedded stream: {clean_error(str(exc), 300)}")
        if not find_media_urls(page_html, url):
            errors.append("no stream link found in page HTML")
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
    for f in job_dir.glob("*"):  # clear partials before the browser attempt
        if f.is_file():
            f.unlink(missing_ok=True)

    # 3) Headless-browser stream sniffing (same engine as KBJ)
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

    hint = ""
    joined = " ".join(errors).lower()
    if telegram_only:
        hint = "\n\nThis video looks Telegram-only on the site (no playable stream on the page)."
    elif any(k in joined for k in ("403", "forbidden", "vpn", "blocked")):
        hint = (
            "\n\nThe site blocks VPN/datacenter IPs, so your VPS may be refused. "
            "A cookies.txt from a logged-in browser in the bot folder may help; "
            "otherwise this site may not download from the VPS at all."
        )
    elif any(k in joined for k in ("premium", "login", "sign in", "vip")):
        hint = "\n\nThis video may be premium/login-only. A cookies.txt from a logged-in browser may help."
    raise RuntimeError("BornToBeFuck download failed.\n" + "\n".join(errors) + hint)
