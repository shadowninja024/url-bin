"""KBJ pages: headless browser sniffs the video stream behind the embedded player, then downloads it."""
import asyncio
import os
import re
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from urllib.parse import urljoin, urlparse

from ..jobs import Progress
from ._common import clean_error, collect_files

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0"
)
PLAYER_SELECTOR = ".responsive-player iframe"
BLOCKED_RESOURCES = {"image", "font", "media"}   # saves bandwidth/RAM; the m3u8 is an XHR/fetch
NAME_RE = re.compile(r".*_(\w+_\d+)/?$")         # ".../title_abc_123" -> "abc_123"
BROWSER = os.getenv("KBJ_BROWSER", "firefox")    # firefox | chromium
MAX_MISSING_PCT = float(os.getenv("KBJ_MAX_MISSING_PCT", "5"))  # pieces allowed to stay missing


def _output_name(url: str) -> str:
    match = NAME_RE.search(url.strip())
    return match.group(1) if match else f"kbj_{uuid.uuid4().hex[:8]}"


async def _apply_stealth(page) -> None:
    """Works with playwright-stealth 2.x (Stealth class) and 1.x (stealth_async)."""
    try:
        from playwright_stealth import Stealth

        await Stealth().apply_stealth_async(page)
        return
    except ImportError:
        pass
    try:
        from playwright_stealth import stealth_async

        await stealth_async(page)
    except ImportError:
        pass  # stealth is optional


FILE_EXTS = (".mp4", ".webm", ".mkv", ".mov", ".m4v")
IFRAME_SELECTORS = (PLAYER_SELECTOR, "iframe[src*='embed']", "iframe[src*='player']", "iframe[src^='http']")
PLAY_SELECTORS = (
    "video", ".jw-display-icon-container", ".vjs-big-play-button", ".plyr__control--overlaid",
    "[class*='play-button']", "[class*='playbtn']", "[aria-label*='lay']",
)


def _classify_request(url: str, resource_type: str) -> str | None:
    """'hls' for playlists, 'file' for direct video files, else None."""
    low = url.lower()
    if low.startswith(("blob:", "data:")):
        return None
    path = low.split("?")[0]
    if ".m3u8" in low or path.endswith(".mpd"):
        return "hls"
    if path.endswith(FILE_EXTS) or (resource_type == "media" and not path.endswith((".ts", ".m4s"))):
        return "file"
    return None


STREAM_URL_RE = re.compile(r"https?:\\?/\\?/[^\"'\s<>\\]+?\.(?:m3u8|mpd|mp4|webm)(?:\?[^\"'\s<>\\]*)?", re.I)


def _urls_in_text(text: str) -> list[str]:
    """Find stream URLs inside an API reply (JSON often escapes slashes as \\/)."""
    return [m.replace("\\/", "/") for m in STREAM_URL_RE.findall(text.replace("\\/", "/"))]


async def _click_play(page, stop: asyncio.Future) -> None:
    """Headless browsers don't autoplay: poke the player every few seconds until a stream shows up."""
    await asyncio.sleep(3)
    while not stop.done():
        for frame in page.frames:
            try:  # age-gate / consent walls
                await frame.get_by_text(
                    re.compile(r"i am (over )?18|enter|agree|continue|yes,? i", re.I)
                ).first.click(timeout=500)
            except Exception:
                pass
            for sel in PLAY_SELECTORS:
                try:
                    await frame.click(sel, timeout=600, force=True)
                except Exception:
                    pass
        for x, y in ((640, 360), (320, 180), (960, 540)):
            try:
                await page.mouse.click(x, y)
            except Exception:
                pass
        await asyncio.sleep(4)


async def _find_streams(
    url: str, timeout: int = 60, settle: int = 25
) -> list[tuple[str, str, str]]:
    """Open the page, find the player, collect every stream it requests.

    Returns [(stream_url, referer, kind), ...] in request order. The
    first stream is often a pre-roll ad, so after the first one shows
    up we keep collecting for `settle` more seconds (aborting each
    stream request, which usually makes the player skip to content).
    """
    from playwright.async_api import async_playwright

    streams: list[tuple[str, str]] = []  # (url, kind)
    first_found = asyncio.Event()
    stop_clicking: asyncio.Future = asyncio.get_running_loop().create_future()
    seen: list[str] = []
    origin_page = [""]  # URL of the frame (player page) that produced the first stream

    async with async_playwright() as pw:
        browser = await getattr(pw, BROWSER).launch(headless=True)
        clicker = None
        try:
            context = await browser.new_context(user_agent=USER_AGENT, viewport={"width": 1280, "height": 720})
            page = await context.new_page()
            await _apply_stealth(page)

            async def close_popup(popup) -> None:   # ad tabs opened by our play-clicks
                try:
                    await popup.close()
                except Exception:
                    pass

            context.on("page", lambda pg: asyncio.create_task(close_popup(pg)) if pg != page else None)

            def note(entry: str) -> None:
                seen.append(entry)
                del seen[:-10]          # keep only the latest 10 for the error message

            def add_stream(stream_url: str, kind: str, frame_url: str) -> None:
                if stream_url not in [u for u, _ in streams]:
                    if not streams:
                        origin_page[0] = frame_url
                    streams.append((stream_url, kind))
                    first_found.set()

            async def on_route(route) -> None:
                try:
                    req = route.request
                    kind = _classify_request(req.url, req.resource_type)
                    if kind:
                        add_stream(req.url, kind, req.frame.url)
                        await route.abort()
                    elif req.resource_type in BLOCKED_RESOURCES:
                        await route.abort()
                    else:
                        if req.resource_type in ("xhr", "fetch", "websocket", "eventsource"):
                            note(f"{req.resource_type}:{req.url[:100]}")
                        await route.continue_()
                except Exception:
                    pass  # page/context already closed

            async def on_response(resp) -> None:
                """Fallback detection, only while nothing was found the normal way: streams whose URL has
                no .m3u8/.mp4 (caught by content type) or that only appear inside an API reply."""
                if streams:
                    return
                try:
                    ctype = (resp.headers.get("content-type") or "").lower()
                    if "mpegurl" in ctype:
                        add_stream(resp.url, "hls", resp.frame.url)
                    elif ctype.startswith("video/") and "mp2t" not in ctype:
                        add_stream(resp.url, "file", resp.frame.url)
                    elif resp.request.resource_type in ("xhr", "fetch") and ("json" in ctype or "text" in ctype):
                        body = (await resp.text())[:300_000]
                        urls = _urls_in_text(body)
                        if urls:
                            add_stream(urls[0], _classify_request(urls[0], "") or "hls", resp.frame.url)
                        elif len(body) < 2000:
                            note(f"reply {resp.url[:60]}: {body[:150]}")
                except Exception:
                    pass

            page.on("response", lambda r: asyncio.create_task(on_response(r)))

            await page.route("**/*", on_route)

            await page.goto(url, wait_until="domcontentloaded", timeout=45_000)
            referer = url
            if not streams:
                # find the player iframe (main selector first, then looser ones); none = video is on the page itself
                embed_url = ""
                for sel in IFRAME_SELECTORS:
                    try:
                        await page.wait_for_selector(sel, state="attached", timeout=8_000 if sel != IFRAME_SELECTORS[0] else 20_000)
                    except Exception:
                        continue
                    embed_url = await page.eval_on_selector(sel, "el => el.src") or ""
                    if embed_url.startswith("http"):
                        break
                    embed_url = ""
                if embed_url and not streams:
                    await page.goto(embed_url, wait_until="domcontentloaded", timeout=45_000, referer=url)
                    referer = embed_url

            clicker = asyncio.create_task(_click_play(page, stop_clicking))
            try:
                await asyncio.wait_for(first_found.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                hint = "; ".join(seen[-6:]) or "none"
                raise RuntimeError(f"No video stream was requested by the player (timed out). Page requests seen: {hint}")
            # Keep collecting: the real stream often follows the ad.
            await asyncio.sleep(settle)
            ref = origin_page[0] or referer
            return [(stream, ref, kind) for stream, kind in streams]
        finally:
            if not stop_clicking.done():
                stop_clicking.set_result(True)
            if clicker:
                clicker.cancel()
            await browser.close()


async def _find_stream(url: str, timeout: int = 60) -> tuple[str, str, str]:
    """First stream only (KBJ/BTBF/BoldWebSeries behaviour)."""
    streams = await _find_streams(url, timeout=timeout, settle=0)
    return streams[0]


async def _run_ytdlp(
    m3u8: str, referer: str, out_path: Path, job_dir: Path,
    progress: Progress | None, timeout: int = 4 * 3600,
) -> None:
    origin = "{0.scheme}://{0.netloc}".format(urlparse(referer))
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--no-playlist", "--no-warnings", "--newline",
        # native HLS downloader fetches segments in parallel;
        # the ffmpeg downloader is single-connection and slow
        "--concurrent-fragments", "16",
        "--user-agent", USER_AGENT,
        "--referer", referer,
        "--add-headers", f"Origin:{origin}",
        "-o", str(out_path),
        m3u8,
    ]
    if progress:
        progress.name = out_path.name
        progress.watch_dir = job_dir   # ticker measures bytes/speed from the folder
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.CancelledError:  # user pressed Cancel
        proc.kill()
        await proc.wait()
        raise
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise TimeoutError("yt-dlp timed out.")
    if proc.returncode != 0:
        raise RuntimeError("yt-dlp failed:\n" + clean_error(out.decode("utf-8", "ignore")))


# ---------------------------------------------------------------------------
# Fallback for streams whose segments start with a fake image header
# (ffmpeg then thinks the video is a "webp" picture and finds no streams).
# We download the segments ourselves, cut off the junk before the real
# MPEG-TS data (0x47 sync bytes) and join them.
# ---------------------------------------------------------------------------
def _http_get(url: str, headers: dict[str, str]) -> bytes:
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} for {url[:220]}") from None


def _strip_junk(data: bytes) -> bytes | None:
    """Cut off fake-image bytes before the first MPEG-TS packet run (0x47 every 188 bytes).

    Returns None when the data contains no video (e.g. a tiny placeholder image).
    """
    pos = data.find(b"\x47")
    while pos != -1:
        if pos + 564 <= len(data) and data[pos + 188] == 0x47 and data[pos + 376] == 0x47:
            return data[pos:]
        pos = data.find(b"\x47", pos + 1)
    return None


def _fetch_any(url: str, header_sets: list[dict[str, str]], pref: list[int]) -> bytes:
    """Fetch one piece; if the CDN rejects the headers, try the other header sets.

    pref[0] remembers which header set worked last (shared between pieces).
    """
    order = [pref[0]] + [i for i in range(len(header_sets)) if i != pref[0]]
    last: Exception | None = None
    for i in order:
        try:
            data = _http_get(url, header_sets[i])
            pref[0] = i
            return data
        except RuntimeError as exc:
            last = exc
    raise last  # type: ignore[misc]


def _fetch_piece(
    url: str, header_sets: list[dict[str, str]], pref: list[int], tries: int = 5
) -> tuple[bytes | None, bytes]:
    """Fetch one piece with retries. Returns (video_bytes_or_None, raw).

    The CDN sometimes answers 404 or a tiny placeholder image for a piece that works a moment
    later, so errors and placeholders are retried with a growing pause.
    """
    last: Exception | None = None
    raw = b""
    for attempt in range(tries):
        try:
            raw = _fetch_any(url, header_sets, pref)
            clean = _strip_junk(raw)
            if clean is not None:
                return clean, raw
            last = None                      # got a placeholder image: retry, keep it as the answer
        except RuntimeError as exc:
            last = exc
        if attempt < tries - 1:
            time.sleep(0.8 * (attempt + 1))
    if last is not None:
        raise last
    return None, raw


async def _hls_segments(m3u8: str, headers: dict[str, str]) -> list[str]:
    text = (await asyncio.to_thread(_http_get, m3u8, headers)).decode("utf-8", "ignore")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if any(ln.startswith("#EXT-X-KEY") and "METHOD=NONE" not in ln for ln in lines):
        raise RuntimeError("Stream is encrypted; fallback downloader can't handle it.")
    if any(ln.startswith("#EXT-X-MAP") for ln in lines):
        raise RuntimeError("fMP4 stream; fallback downloader can't handle it.")

    if any(ln.startswith("#EXT-X-STREAM-INF") for ln in lines):  # master playlist: pick best variant
        best_bw, best_url, bw = -1, "", 0
        for ln in lines:
            if ln.startswith("#EXT-X-STREAM-INF"):
                m = re.search(r"BANDWIDTH=(\d+)", ln)
                bw = int(m.group(1)) if m else 0
            elif not ln.startswith("#") and bw >= best_bw:
                best_bw, best_url = bw, urljoin(m3u8, ln)
        return await _hls_segments(best_url, headers)

    return [urljoin(m3u8, ln) for ln in lines if not ln.startswith("#")]


async def _download_stripped(
    m3u8: str, referer: str, out_path: Path, job_dir: Path, progress: Progress | None
) -> None:
    origin = "{0.scheme}://{0.netloc}".format(urlparse(referer))
    base = {"User-Agent": USER_AGENT, "Accept": "*/*", "Accept-Language": "en-US,en;q=0.5"}
    header_sets = [
        {**base, "Referer": referer, "Origin": origin},
        {**base, "Referer": referer},
        base,
    ]
    segments = await _hls_segments(m3u8, header_sets[0])
    if not segments:
        raise RuntimeError("Playlist has no segments.")

    ts_path = job_dir / "joined.ts"
    if progress:
        progress.name = out_path.name
        progress.watch_dir = job_dir
    pref = [0]
    batch = 4  # pieces fetched in parallel (kept low: the CDN throttles); written in order
    video = images = failed = 0
    errors: dict[str, int] = {}
    fail_idx: list[int] = []
    sample = ""
    with ts_path.open("wb") as f:
        for i in range(0, len(segments), batch):
            results = await asyncio.gather(
                *[asyncio.to_thread(_fetch_piece, u, header_sets, pref) for u in segments[i : i + batch]],
                return_exceptions=True,
            )
            for k, res in enumerate(results):
                if isinstance(res, Exception):
                    failed += 1
                    fail_idx.append(i + k)
                    key = str(res).split(" for ")[0][:40]
                    errors[key] = errors.get(key, 0) + 1
                    continue
                clean, raw = res
                if clean:
                    f.write(clean)
                    video += 1
                else:                       # placeholder image / decoy piece: skip
                    images += 1
                    sample = sample or f"{len(raw)} bytes, starts with {raw[:16].hex()}"

    summary = (
        f"{len(segments)} pieces: {video} video, {images} placeholder images"
        f"{' (' + sample + ')' if sample else ''}, {failed} failed {errors if errors else ''}"
        f"{' at ' + str(fail_idx[:15]) if fail_idx else ''}"
    )
    if video == 0 or failed > max(2, len(segments) * MAX_MISSING_PCT / 100):  # tolerate a few bad pieces
        ts_path.unlink(missing_ok=True)
        raise RuntimeError("Stream has no usable video. " + summary)

    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-loglevel", "error", "-f", "mpegts", "-i", str(ts_path),
        "-c", "copy", str(out_path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await proc.communicate()
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise
    finally:
        ts_path.unlink(missing_ok=True)
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg remux failed:\n" + clean_error(out.decode("utf-8", "ignore")))


async def download_kbj(
    url: str, job_dir: Path, max_bytes: int, progress: Progress | None = None
) -> list[Path]:
    job_dir.mkdir(parents=True, exist_ok=True)
    url = url.strip()

    try:
        stream, referer, kind = await _find_stream(url)
    except ImportError:
        raise RuntimeError("playwright is not installed on the server (pip install playwright playwright-stealth).")
    except Exception as exc:
        msg = str(exc)
        if "Executable doesn't exist" in msg:
            raise RuntimeError(f"Browser missing on the server. Run: playwright install --with-deps {BROWSER}")
        raise

    if kind == "file":      # plain .mp4/.webm file: the bot's normal direct downloader handles it
        from .direct_url import download_direct

        return await download_direct(stream, job_dir, max_bytes, headers={"Referer": referer}, progress=progress)

    m3u8 = stream
    out_path = job_dir / f"{_output_name(url)}.mp4"
    try:
        await _run_ytdlp(m3u8, referer, out_path, job_dir, progress)
    except RuntimeError as first_err:
        if ".m3u8" not in m3u8.lower():
            raise
        # clear partial files, then try the fake-header fallback
        for f in job_dir.glob("*"):
            if f.is_file():
                f.unlink(missing_ok=True)
        try:
            await _download_stripped(m3u8, referer, out_path, job_dir, progress)
        except Exception as second_err:
            raise RuntimeError(f"Fallback failed: {second_err}\n\nFirst attempt: {str(first_err)[-350:]}")

    files = collect_files(job_dir, max_bytes)
    if not files:
        raise RuntimeError("Download finished but no file was produced (or it is over the size limit).")
    return files
