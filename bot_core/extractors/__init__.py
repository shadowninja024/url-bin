from .boldwebseries import download_boldwebseries
from .btbf import download_btbf
from .bunkr import download_bunkr
from .direct_url import download_direct
from .kbj import download_kbj
from .social_ytdlp import download_social, list_quality_options_sync
from .torrent_aria2 import download_torrent
from .universal import download_universal

__all__ = [
    "download_boldwebseries",
    "download_btbf",
    "download_bunkr",
    "download_direct",
    "download_kbj",
    "download_social",
    "list_quality_options_sync",
    "download_torrent",
    "download_universal",
]
