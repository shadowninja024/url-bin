import asyncio
from pathlib import Path
from typing import Any

import yt_dlp

from ..jobs import Progress
from ._common import clean_error, collect_files, cookies_path, cookies_path_for, run_gallery_dl


def _base_opts(url: str = "", alt_clients: bool = False) -> dict[str, Any]:
    opts: dict[str, Any] = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        # YouTube needs a JS runtime for signatures; use whichever is installed
        "js_runtimes": {"deno": {}, "node": {}},
    }
    try:  # browser TLS fingerprint; only when curl_cffi is installed,
        # otherwise yt-dlp errors out instead of downloading
        import curl_cffi  # noqa: F401
        import curl_cffi  # noqa: F401  (impersonate needs it)
        from yt_dlp.networking.impersonate import ImpersonateTarget

        opts["impersonate"] = ImpersonateTarget.from_str("chrome")
    except Exception:
        pass
    cookies = cookies_path_for(url)
    if cookies:
        opts["cookiefile"] = str(cookies)
    if alt_clients:
        # YouTube sometimes serves datacenter IPs only the 360p combined
        # format on the default client; TV/VR clients often still get the
        # full format list (incl. separate audio).
        opts["extractor_args"] = {"youtube": {"player_client": ["tv", "android_vr", "web_safari"]}}
    return opts


def _human_size(n: float | None) -> str:
    if not n:
        return "size unknown"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} GB"


def _format_list_sync(url: str) -> str:
    """Available qualities with sizes, for the failure reply."""
    try:
        with yt_dlp.YoutubeDL(_base_opts(url)) as ydl:
            info = ydl.extract_info(url, download=False, process=False)
    except Exception as exc:
        return f"\n\nCould not list available formats: {clean_error(str(exc))}"
    if info and info.get("entries"):
        info = next((e for e in info["entries"] if e), info)
    formats = (info or {}).get("formats") or []
    if not formats:
        return "\n\nNo downloadable formats were offered for this link."

    seen: set[tuple] = set()
    lines: list[str] = []
    # best quality first; skip storyboards/thumbnails (no real video/audio)
    for f in sorted(formats, key=lambda x: (x.get("height") or 0, x.get("tbr") or 0), reverse=True):
        vcodec, acodec = f.get("vcodec") or "none", f.get("acodec") or "none"
        if vcodec == "none" and acodec == "none":
            continue
        size = f.get("filesize") or f.get("filesize_approx")
        if vcodec != "none":
            quality = f"{f.get('height')}p" if f.get("height") else (f.get("format_note") or "video")
            if f.get("fps") and f["fps"] > 30:
                quality += f"{int(f['fps'])}"
            kind = "video+audio" if acodec != "none" else "video only"
            label = f"{quality} {f.get('ext', '')} ({vcodec.split('.')[0]}, {kind})"
            key = (quality, f.get("ext"), vcodec.split(".")[0], kind)
        else:
            label = f"audio only {f.get('ext', '')} ({acodec.split('.')[0]}, {int(f['abr'])}kbps)" if f.get("abr") else f"audio only {f.get('ext', '')} ({acodec.split('.')[0]})"
            key = ("audio", f.get("ext"), acodec.split(".")[0], f.get("abr"))
        if key in seen:
            continue
        seen.add(key)
        lines.append(f"• {label} — {_human_size(size)}")
        if len(lines) >= 15:
            break
    title = (info or {}).get("title")
    head = f"\n\nAvailable qualities{f' for {title}' if title else ''}:\n"
    return head + "\n".join(lines)


def _options_from_formats(formats: list[dict]) -> list[dict]:
    audios = [f for f in formats if (f.get("vcodec") or "none") == "none"
              and (f.get("acodec") or "none") != "none"]
    # prefer AAC/m4a so the merged MP4 streams in Telegram
    best_audio = max(audios, key=lambda f: ((f.get("acodec") or "").startswith("mp4a"), f.get("abr") or f.get("tbr") or 0), default=None)
    audio_size = (best_audio.get("filesize") or best_audio.get("filesize_approx") or 0) if best_audio else 0

    videos = [f for f in formats if (f.get("vcodec") or "none") != "none" and f.get("height")]
    # one per (height, fps): prefer H.264 (streams in Telegram), then bitrate
    by_quality: dict[tuple, dict] = {}
    for f in videos:
        key = (f["height"], int(f["fps"]) if f.get("fps") and f["fps"] > 30 else 30)
        rank = ((f.get("vcodec") or "").startswith("avc1"), f.get("tbr") or 0)
        cur = by_quality.get(key)
        if cur is None or rank > cur[0]:
            by_quality[key] = (rank, f)

    options: list[dict] = []
    for (height, fps), (_, f) in sorted(by_quality.items(), reverse=True):
        size = (f.get("filesize") or f.get("filesize_approx") or 0)
        combined = (f.get("acodec") or "none") != "none"
        if combined:
            selector = str(f["format_id"])
        elif best_audio:
            selector = f"{f['format_id']}+{best_audio['format_id']}/{f['format_id']}+ba/{f['format_id']}"
            size += audio_size
        else:
            selector = str(f["format_id"])
        label = f"{height}p{fps if fps > 30 else ''}"
        options.append({"label": label, "selector": selector, "size": size or None,
                        "ext": f.get("ext", ""), "codec": (f.get("vcodec") or "").split(".")[0]})
    if best_audio:
        options.append({"label": "Audio only", "selector": str(best_audio["format_id"]),
                        "size": audio_size or None, "ext": best_audio.get("ext", ""),
                        "codec": (best_audio.get("acodec") or "").split(".")[0]})
    elif by_quality:
        # No separate audio track offered (YouTube restricting this IP to
        # combined formats): still offer Audio only by extracting the audio
        # from the smallest combined format after download.
        combined = [f for _, f in by_quality.values() if (f.get("acodec") or "none") != "none"]
        if combined:
            f = min(combined, key=lambda x: x.get("height") or 0)
            options.append({"label": "Audio only (MP3)",
                            "selector": f"audioextract:{f['format_id']}",
                            "size": None, "ext": "mp3", "codec": "mp3"})
    return options[:12]


def list_quality_options_sync(url: str) -> tuple[str, list[dict]]:
    """(title, [{label, selector, size}]) -- one option per quality, best first.

    Used for the YouTube quality picker: the bot asks, the user taps, then
    download_social runs with that exact selector.
    """
    def fetch(alt: bool):
        with yt_dlp.YoutubeDL(_base_opts(url, alt_clients=alt)) as ydl:
            info = ydl.extract_info(url, download=False, process=False)
        if info and info.get("entries"):
            info = next((e for e in info["entries"] if e), info)
        return info or {}

    info = fetch(False)
    formats = info.get("formats") or []
    options = _options_from_formats(formats)
    heights = [f.get("height") or 0 for f in formats]
    if not options or max(heights, default=0) <= 360:
        # Restricted format list (only 360p combined): try TV/VR clients,
        # which often still receive every quality + separate audio.
        try:
            alt_info = fetch(True)
            alt_options = _options_from_formats(alt_info.get("formats") or [])
            if len(alt_options) > len(options):
                info, options = alt_info, alt_options
        except Exception:
            pass
    return info.get("title") or "YouTube video", options


def _extract_sync(url: str, job_dir: Path, max_bytes: int, progress: Progress | None, format_selector: str | None = None) -> list[Path]:
    # "?" = keep formats whose size is unknown (most sites don't report it)
    fmt = (
        f"bv*[vcodec^=avc1][filesize<=?{max_bytes}]+ba[ext=m4a][filesize<=?{max_bytes}]"
        f"/bestvideo[filesize<=?{max_bytes}]+bestaudio[filesize<=?{max_bytes}]"
        f"/best[filesize<=?{max_bytes}]/best"
    )
    extract_audio = bool(format_selector and format_selector.startswith("audioextract:"))
    if extract_audio:
        format_selector = format_selector.split(":", 1)[1]
    ydl_opts: dict[str, Any] = {
        **_base_opts(url),
        "outtmpl": str(job_dir / "%(title).80s-%(id)s.%(ext)s"),
        "format": format_selector or fmt,
        "merge_output_format": "mp4",
        "max_filesize": max_bytes,
        "retries": 3,
        "concurrent_fragment_downloads": 16,
        "http_chunk_size": 10 * 1024 * 1024,
    }
    def hook(d: dict) -> None:
        if progress is None or d.get("status") != "downloading":
            return
        progress.name = Path(d.get("filename") or "").name or progress.name
        progress.total = int(d.get("total_bytes") or d.get("total_bytes_estimate") or 0)
        progress.done = int(d.get("downloaded_bytes") or 0)

    ydl_opts["progress_hooks"] = [hook]
    if extract_audio:
        ydl_opts.pop("merge_output_format", None)
        ydl_opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio", "preferredcodec": "mp3",
            "preferredquality": "192",
        }]
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])
    except Exception as exc:
        if format_selector and "requested format is not available" in str(exc).lower():
            # The picker may have listed formats from the TV/VR clients;
            # retry the exact selector with those clients before failing.
            ydl_opts.update(_base_opts(url, alt_clients=True))
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                ydl.download([url])
            return collect_files(job_dir, max_bytes)
        if format_selector or "requested format is not available" not in str(exc).lower():
            raise
        # Preferred selector matched nothing (e.g. YouTube offering only
        # VP9/AV1 or odd audio): retry with the loosest selector before
        # giving up and listing what IS available.
        ydl_opts["format"] = "bv*+ba/b"
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])

    return collect_files(job_dir, max_bytes)


async def download_social(
    url: str, job_dir: Path, max_bytes: int, progress: Progress | None = None,
    format_selector: str | None = None,
) -> list[Path]:
    job_dir.mkdir(parents=True, exist_ok=True)

    ytdlp_error = ""
    try:
        files = await asyncio.to_thread(_extract_sync, url, job_dir, max_bytes, progress, format_selector)
        if files:
            return files
        ytdlp_error = "yt-dlp finished but produced no files."
    except Exception as exc:  # yt-dlp raises DownloadError for most failures
        ytdlp_error = clean_error(str(exc))

    # Fallback: gallery-dl (image posts, carousels, tweets with photos, ...)
    try:
        files, gdl_err = await run_gallery_dl(url, job_dir, max_bytes, progress=progress)
        if files:
            return files
    except Exception as exc:
        gdl_err = clean_error(str(exc))

    hint = ""
    low = (ytdlp_error + gdl_err).lower()
    if any(k in low for k in ("login", "cookies", "empty media", "rate-limit", "sign in", "403")):
        hint = (
            "\n\nThis site needs you to be logged in. Put a cookies.txt (exported from a "
            "logged-in browser) in the bot folder and restart the bot."
            if not cookies_path()
            else "\n\nYour cookies.txt may be expired - export a fresh one and restart the bot."
        )
    formats_note = ""
    if "requested format is not available" in ytdlp_error.lower():
        formats_note = await asyncio.to_thread(_format_list_sync, url)
    raise RuntimeError(f"{ytdlp_error}\n\n[gallery-dl] {gdl_err}".strip() + formats_note + hint)
