from enum import Enum
from urllib.parse import urlparse


class SourceType(str, Enum):
    TORRENT = "torrent"
    BUNKR = "bunkr"
    SOCIAL = "social"
    DIRECT = "direct"
    UNKNOWN = "unknown"


SOCIAL_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
    "instagram.com",
    "www.instagram.com",
    "tiktok.com",
    "www.tiktok.com",
    "vm.tiktok.com",
    "twitter.com",
    "www.twitter.com",
    "x.com",
    "www.x.com",
    "reddit.com",
    "www.reddit.com",
    "v.redd.it",
    "vimeo.com",
    "www.vimeo.com",
    "streamable.com",
    "www.streamable.com",
}


def classify_url(url: str) -> SourceType:
    cleaned = url.strip()
    if cleaned.startswith("magnet:?"):
        return SourceType.TORRENT

    parsed = urlparse(cleaned)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return SourceType.UNKNOWN

    host = parsed.netloc.lower()
    if "bunkr" in host:
        return SourceType.BUNKR

    if host in SOCIAL_HOSTS or any(host.endswith(f".{h.lstrip('www.')}") for h in SOCIAL_HOSTS):
        return SourceType.SOCIAL

    return SourceType.DIRECT
  
