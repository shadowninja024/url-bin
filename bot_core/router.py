import os
import re
from enum import Enum
from urllib.parse import urlparse


class SourceType(str, Enum):
    TORRENT = "torrent"
    BUNKR = "bunkr"
    BTBF = "btbf"
    BOLDWEBSERIES = "boldwebseries"
    KBJ = "kbj"
    SOCIAL = "social"
    DIRECT = "direct"
    UNIVERSAL = "universal"
    UNKNOWN = "unknown"


# Registered domains (no "www."). Sub-domains (m., vm., mobile., ...) match too.
SOCIAL_DOMAINS = {
    "youtube.com",
    "youtu.be",
    "instagram.com",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "reddit.com",
    "redd.it",
    "vimeo.com",
    "streamable.com",
    "facebook.com",
    "fb.watch",
    "twitch.tv",
    "dailymotion.com",
    "pinterest.com",
    "pin.it",
    "threads.net",
    "snapchat.com",
    "soundcloud.com",
}


# KBJ page URLs end like ".../some-title_abc_123" (same pattern the extractor uses for file names)
KBJ_PATH = re.compile(r"_\w+_\d+/?$")

# Plain file links go straight to the direct downloader; every other
# page link falls through to the universal extractor.
FILE_EXTENSIONS = (
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".mp3", ".m4a", ".flac",
    ".wav", ".ogg", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".zip", ".rar",
    ".7z", ".tar", ".gz", ".pdf", ".apk", ".exe", ".iso", ".bin",
)


# Optional: force extra domains to the KBJ extractor via .env: KBJ_DOMAINS=example.com,other.com
def _kbj_domains() -> set[str]:
    # read lazily: .env is loaded by main.py *after* this module is imported
    return {
        d.strip().lower().removeprefix("www.")
        for d in os.getenv("KBJ_DOMAINS", "").split(",")
        if d.strip()
    }


def _matches(host: str, domains: set[str]) -> bool:
    return any(host == d or host.endswith("." + d) for d in domains)


def classify_url(url: str) -> SourceType:
    cleaned = url.strip()
    if cleaned.lower().startswith("magnet:?"):
        return SourceType.TORRENT

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return SourceType.UNKNOWN

    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]

    if "bunkr" in host:
        return SourceType.BUNKR

    if host == "borntobefuck.com" or host.endswith(".borntobefuck.com"):
        return SourceType.BTBF

    if host == "boldwebseries.com" or host.endswith(".boldwebseries.com"):
        return SourceType.BOLDWEBSERIES

    kbj = _kbj_domains()
    if kbj and _matches(host, kbj):
        return SourceType.KBJ

    if _matches(host, SOCIAL_DOMAINS):
        return SourceType.SOCIAL

    if KBJ_PATH.search(parsed.path):
        return SourceType.KBJ

    if parsed.path.lower().endswith(FILE_EXTENSIONS):
        return SourceType.DIRECT

    return SourceType.UNIVERSAL
