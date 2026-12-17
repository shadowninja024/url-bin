from enum import Enum
from urllib.parse import urlparse


class SourceType(str, Enum):
    TORRENT = "torrent"
    BUNKR = "bunkr"
    SOCIAL = "social"
    DIRECT = "direct"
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

    if _matches(host, SOCIAL_DOMAINS):
        return SourceType.SOCIAL

    return SourceType.DIRECT
