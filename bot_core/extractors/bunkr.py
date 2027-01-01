"""Bunkr extractor (fixed 2026-12-25: CDN "Connection refused" handling).

What changed vs the previous version:
- Forces IPv4 everywhere (gallery-dl --force-ipv4 + aiohttp AF_INET).
  Bunkr CDN hosts sometimes publish an IPv6 address that refuses
  connections while IPv4 works fine.
- Retries up to 5 times (ATTEMPTS), re-resolving a FRESH CDN link each attempt
  (Bunkr rotates CDN hosts; a dead/refusing host may be replaced).
- Album downloads keep files that already succeeded and only retry
  the missing ones, instead of wiping everything and starting over.
  If some files still fail after all retries, the ones that did
  download are returned instead of failing the whole job.
- The final error names the CDN host(s) that refused, so you can tell
  "this file's server is down" apart from "Bunkr is blocking my VPS IP".
- Optional escape hatch: set BUNKR_PROXY=http://user:pass@host:port in
  .env to route Bunkr downloads through a proxy (only needed if Bunkr
  blocks the VPS IP itself; a VPN running ON the same VPS won't help,
  it has the same IP).
- Cancel button works during Bunkr downloads (CancelledError is no
  longer swallowed by the fallback handler).
"""
import asyncio
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse, urlencode

import aiohttp

from ..jobs import Progress
from ._common import clean_error, collect_files, cookies_path
from .direct_url import _safe_filename

MEDIA_EXTENSIONS = (
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v",
    ".jpg", ".jpeg", ".png", ".gif", ".webp",
    ".zip", ".rar", ".7z",
)

ATTEMPTS = 5
RETRY_DELAYS = (5, 15, 30, 60)  # seconds before attempts 2-5
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


def _proxy() -> str | None:
    return os.getenv("BUNKR_PROXY", "").strip() or None


def _referer(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}/" if p.netloc else "https://bunkr.cr/"



# --- Native resolver (2026-12-29) -------------------------------------------
# Bunkr moved signing to glb-apisign.cdn.cr; old gallery-dl versions call
# dead bunkr.<tld>/sign hosts (404 on every file). Resolve natively so the
# bot no longer depends on the VPS gallery-dl version for Bunkr.
import re as _re

_BUNKR_MIRRORS = ("bunkr.cr", "bunkr.si", "bunkr.ci", "bunkr.sk", "bunkr.ph",
                  "bunkr.ps", "bunkr.lv", "bunkr.ws", "bunkr.black",
                  "bunkr.red", "bunkr.media", "bunkr.site", "bunkr.ac")
_API_ROOT = "https://dl.bunkr.cr"
_SIGN_ROOT = "https://sign-1sze5u7f.cdn.cr"  # current signer (BunkrDownloader repo); glb-apisign 403s
_SIGN_FALLBACK = "https://glb-apisign.cdn.cr"



async def _sign_path(session, fid: str, path: str) -> dict:
    """Get {token, ex} for a media path, trying every known header shape.

    glb-apisign answers 403 to some header/IP combos, so try plain,
    dl.bunkr.cr referer/origin, bunkr.cr referer/origin, full browser
    headers, then a real headless-browser fetch as last resort.
    """
    relay = os.getenv("BUNKR_SIGN_RELAY", "").strip().rstrip("/")
    if relay:
        try:
            headers = {}
            if os.getenv("BUNKR_SIGN_RELAY_KEY"):
                headers["x-relay-key"] = os.environ["BUNKR_SIGN_RELAY_KEY"]
            async with session.get(relay + "/", params={"path": path},
                                   headers=headers) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    if isinstance(data, dict) and data.get("token"):
                        return data
                raise RuntimeError(f"sign relay HTTP {resp.status}")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print(f"[bunkr] sign relay failed, trying direct: {exc}", flush=True)
    variants = [
        {},
        {"Referer": f"{_API_ROOT}/file/{fid}", "Origin": _API_ROOT},
        {"Referer": "https://bunkr.cr/", "Origin": "https://bunkr.cr"},
        {"Referer": f"{_API_ROOT}/file/{fid}",
         "Accept": "application/json, text/plain, */*",
         "Accept-Language": "en-US,en;q=0.9",
         "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors",
         "Sec-Fetch-Site": "cross-site"},
    ]
    # Auto-discover current signer host from Bunkr pages (cached, so
    # albums do not re-probe per file), known hosts as fallback.
    if _sign_hosts_cache[0]:
        sign_hosts = list(_sign_hosts_cache[0])
    else:
        sign_hosts = [_SIGN_ROOT, _SIGN_FALLBACK]
        try:
            for probe in (f"{_API_ROOT}/file/{fid}", "https://bunkr.cr/"):
                async with session.get(probe, proxy=_proxy()) as resp:
                    if resp.status == 200:
                        html = await resp.text()
                        for host in _re.findall(r"https://([a-z0-9-]+\.cdn\.cr)", html):
                            root = f"https://{host}"
                            if root not in sign_hosts and ("sign" in host or "api" in host):
                                sign_hosts.insert(0, root)
        except Exception:
            pass
        _sign_hosts_cache[0] = list(sign_hosts)
    last: Exception | None = None
    for sign_root in sign_hosts:
        for headers in variants:
            try:
                async with session.get(
                    sign_root + "/sign", params={"path": path},
                    headers=headers, proxy=_proxy(),
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json(content_type=None)
                        if isinstance(data, dict) and data.get("token"):
                            return data
                        last = RuntimeError(f"sign 200 but no token: {str(data)[:120]}")
                    else:
                        last = RuntimeError(f"sign HTTP {resp.status}")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last = exc
    # Chrome/Firefox TLS impersonation (sign server 403s plain aiohttp TLS).
    try:
        from curl_cffi.requests import AsyncSession as _CurlSession
        for target in ("chrome", "firefox"):
            try:
                async with _CurlSession(impersonate=target) as cs:
                    resp = await cs.get(
                        _SIGN_ROOT + "/sign", params={"path": path},
                        headers={"User-Agent": USER_AGENT,
                                 "Referer": f"{_API_ROOT}/file/{fid}"},
                        proxy=_proxy(), timeout=30)
                    if resp.status_code == 200:
                        data = resp.json()
                        if isinstance(data, dict) and data.get("token"):
                            return data
                    last = RuntimeError(f"curl_cffi {target} sign HTTP {resp.status_code}")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last = RuntimeError(f"curl_cffi {target}: {exc}")
    except ImportError:
        last = RuntimeError(f"{last}; curl_cffi not installed")
    # Last resort: real browser, navigating straight to the sign URL
    # (in-page fetch hits CORS/NetworkError; top-level navigation does not).
    try:
        from playwright.async_api import async_playwright
        browser_name = os.getenv("KBJ_BROWSER", "firefox")
        async with async_playwright() as pw:
            browser = await getattr(pw, browser_name).launch(headless=True)
            try:
                page = await browser.new_page(user_agent=USER_AGENT)
                await page.goto(f"{_API_ROOT}/file/{fid}",
                                wait_until="domcontentloaded", timeout=45000)
                await page.wait_for_timeout(2000)
                # Sign from inside the dl page, exactly like a manual
                # browser download click does (cookies + referer + CORS
                # context of dl.bunkr.cr). Top-level navigation to the
                # sign URL loses that context and gets 403.
                data = await page.evaluate(
                    """async (signUrl) => {
                        try {
                            const r = await fetch(signUrl, {credentials: 'include'});
                            return {status: r.status, body: await r.text()};
                        } catch (e) {
                            return {status: 0, body: String(e)};
                        }
                    }""",
                    _SIGN_ROOT + "/sign?path=" + __import__("urllib.parse", fromlist=["quote"]).quote(path, safe=""))
                if data.get("status") != 200:
                    # Fallback: click the page download button and
                    # capture the signed URL it navigates/requests.
                    captured = []
                    page.on("request", lambda r: captured.append(r.url))
                    try:
                        await page.click(
                            "a[href*='cdn'], button:has-text('Download'), a:has-text('Download')",
                            timeout=8000)
                        await page.wait_for_timeout(5000)
                    except Exception:
                        pass
                    for u in captured:
                        if "token=" in u and "ex=" in u:
                            from urllib.parse import parse_qs, urlparse as _up
                            q = parse_qs(_up(u).query)
                            return {"token": q["token"][0], "ex": q["ex"][0]}
                if data.get("status") == 200:
                    import json as _json
                    parsed = _json.loads(data["body"])
                    if parsed.get("token"):
                        return parsed
                last = RuntimeError(f"browser sign HTTP {data.get('status')}")
            finally:
                await browser.close()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        last = RuntimeError(f"{last}; browser sign failed: {exc}")
    raise RuntimeError(str(last))


async def _native_resolve(url: str) -> list[str]:
    """Resolve a Bunkr file/album link to signed CDN URLs without gallery-dl."""
    parsed = urlparse(url)
    path = parsed.path
    hosts = []
    if parsed.netloc:
        hosts.append(parsed.netloc)
    hosts += [h for h in _BUNKR_MIRRORS if h not in hosts]

    timeout = aiohttp.ClientTimeout(total=120, sock_connect=20, sock_read=60)
    connector = aiohttp.TCPConnector(family=socket.AF_INET)
    headers = {"User-Agent": USER_AGENT}
    async with aiohttp.ClientSession(
        timeout=timeout, headers=headers, connector=connector
    ) as session:
        file_ids: list[str] = []
        last_exc: Exception | None = None
        for host in hosts:
            try:
                if path.startswith("/a/"):
                    page_url = f"https://{host}{path}?advanced=1"
                else:
                    page_url = f"https://{host}{path}"
                async with session.get(page_url, proxy=_proxy()) as resp:
                    if resp.status >= 400:
                        last_exc = RuntimeError(f"{host} HTTP {resp.status}")
                        continue
                    page = await resp.text()
                if "cloudflare" in page[:2000].lower() and "challenge" in page[:4000].lower():
                    last_exc = RuntimeError(f"{host} Cloudflare challenge")
                    continue
                if path.startswith("/a/"):
                    file_ids = _re.findall(r"\bid:\s*(\d+)", page[page.find("window.albumFiles"):])
                else:
                    m = _re.search(r'data-file-id="(\d+)"', page)
                    file_ids = [m.group(1)] if m else []
                if file_ids:
                    break
                last_exc = RuntimeError(f"{host}: no file ids in page")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_exc = exc
        if not file_ids:
            raise RuntimeError(f"native Bunkr resolve failed: {last_exc}")

        api_headers = {"Referer": _API_ROOT + "/", "Origin": _API_ROOT}
        errors: list[str] = []
        sem = asyncio.Semaphore(8)
        async def _one(fid: str) -> str | None:
            async with sem:
                try:
                    async with session.post(
                        _API_ROOT + "/api/_001_v2", json={"id": fid},
                        headers=api_headers, proxy=_proxy(),
                    ) as resp:
                        resp.raise_for_status()
                        info = await resp.json(content_type=None)
                    sign = await _sign_path(session, fid, info["path"])
                    if info.get("original"):
                        sign["n"] = info["original"]
                    return f"{info['mediafiles']}{info['path']}?{urlencode(sign)}"
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    errors.append(f"id {fid}: {exc}")
                    return None
        resolved = await asyncio.gather(*(_one(fid) for fid in file_ids))
        links = [ln for ln in resolved if ln]
        if not links:
            raise RuntimeError("native Bunkr resolve failed: " + "; ".join(errors[:3]))
        return links


_native_error: list[str] = [""]
_sign_hosts_cache: list[list[str]] = [[]]



_self_healed: list[bool] = [False]


async def _self_heal_tools() -> None:
    """Once per run: upgrade gallery-dl + curl_cffi in this venv.

    Bunkr changed signing 2026-12-27ish; old gallery-dl calls dead
    /sign hosts. The bot fixes its own tools instead of asking the
    user to run pip by hand.
    """
    if _self_healed[0]:
        return
    _self_healed[0] = True
    print("[bunkr] self-heal: pip install -U gallery-dl curl_cffi", flush=True)
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "pip", "install", "-U", "-q",
        "gallery-dl>=1.32.23", "curl_cffi",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=300)
        print("[bunkr] self-heal pip rc=", proc.returncode,
              out.decode(errors="replace")[-300:], flush=True)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        proc.kill(); await proc.wait(); raise

async def _resolve_urls(url: str, _healed: bool = False) -> list[str]:
    """Signed CDN links: native resolver first, gallery-dl as fallback."""
    try:
        return await _native_resolve(url)
    except asyncio.CancelledError:
        raise
    except Exception as native_exc:
        print(f"[bunkr] native resolve failed, trying gallery-dl: {native_exc}", flush=True)
        _native_error[0] = str(native_exc)
    cmd = [sys.executable, "-m", "gallery_dl", "--force-ipv4", "-g", url]
    cookies = cookies_path()
    if cookies:
        cmd[4:4] = ["--cookies", str(cookies)]
    if _proxy():
        cmd[4:4] = ["--proxy", _proxy()]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=90)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        proc.kill()
        await proc.wait()
        raise
    links = [
        ln.strip()
        for ln in out.decode("utf-8", "ignore").splitlines()
        if ln.strip().startswith("http")
    ]
    if not links:
        if not _healed:
            await _self_heal_tools()
            return await _resolve_urls(url, _healed=True)
        detail = clean_error(err.decode("utf-8", "ignore"), 400)
        raise RuntimeError(
            f"Native Bunkr resolve failed: {_native_error[0] or 'unknown'}. "
            f"gallery-dl fallback also failed. {detail}".strip())
    return links


async def _download_cdn(
    link: str,
    job_dir: Path,
    max_bytes: int,
    referer: str,
    progress: Progress | None = None,
) -> Path:
    """Download one CDN link over IPv4 with a real progress bar."""
    timeout = aiohttp.ClientTimeout(total=1800, sock_connect=30, sock_read=120)
    connector = aiohttp.TCPConnector(family=socket.AF_INET)  # IPv4 only
    headers = {"User-Agent": USER_AGENT, "Referer": referer}
    async with aiohttp.ClientSession(
        timeout=timeout, headers=headers, connector=connector
    ) as session:
        async with session.get(link, allow_redirects=True, proxy=_proxy()) as resp:
            resp.raise_for_status()
            if resp.content_length and resp.content_length > max_bytes:
                raise ValueError(
                    f"Remote file is too large ({resp.content_length / (1024**3):.2f} GB > 2.00 GB limit)."
                )
            filename = _safe_filename(str(resp.url), resp.headers.get("Content-Disposition"))
            out_path = job_dir / filename
            # Albums can contain same-named files; never overwrite a sibling.
            stem, suffix, n = out_path.stem, out_path.suffix, 2
            while out_path.exists():
                out_path = job_dir / f"{stem} ({n}){suffix}"
                n += 1
            filename = out_path.name
            total = resp.content_length or 0
            if progress:
                progress.name, progress.done = filename, 0
                progress.total = total
            # Parallel range download: Bunkr CDN throttles single
            # connections hard (~100 KB/s seen); 8 ranges fix speed.
            if total >= 8 * 1024 * 1024 and "bytes" in resp.headers.get("Accept-Ranges", ""):
                final_url = str(resp.url)
                parts = 4  # BunkrDownloader repo uses max 3 concurrent; 16 parts triggered CDN 429
                seg = (total + parts - 1) // parts
                done_bytes = [0]
                async def _part(i: int) -> None:
                    start, end = i * seg, min(total - 1, (i + 1) * seg - 1)
                    for attempt in range(5):
                        async with session.get(
                            final_url, proxy=_proxy(),
                            headers={"Range": f"bytes={start}-{end}"},
                        ) as r:
                            if r.status == 429 and attempt < 4:
                                await asyncio.sleep(10 * (attempt + 1))
                                continue
                            r.raise_for_status()
                            with out_path.open("r+b") as f:
                                f.seek(start)
                                async for chunk in r.content.iter_chunked(1024 * 1024):
                                    if chunk:
                                        f.write(chunk)
                                        done_bytes[0] += len(chunk)
                                        if progress:
                                            progress.done = done_bytes[0]
                            return
                try:
                    with out_path.open("wb") as f:
                        f.truncate(total)
                    await asyncio.gather(*(_part(i) for i in range(parts)))
                except BaseException:
                    out_path.unlink(missing_ok=True)
                    raise
                return out_path
            written = 0
            try:
                with out_path.open("wb") as f:
                    async for chunk in resp.content.iter_chunked(1024 * 1024):
                        if not chunk:
                            continue
                        written += len(chunk)
                        if written > max_bytes:
                            raise ValueError("Download exceeded the 2 GB file size limit and was stopped.")
                        f.write(chunk)
                        if progress:
                            progress.done = written
            except BaseException:
                out_path.unlink(missing_ok=True)
                raise
    return out_path


async def _gallery_dl_fallback(
    url: str, job_dir: Path, max_bytes: int, progress: Progress | None = None
) -> tuple[list[Path], str]:
    """Plain gallery-dl download (IPv4, fewer retries so it fails fast)."""
    cmd = [
        sys.executable, "-m", "gallery_dl",
        "--force-ipv4",
        "--retries", "2",
        "-D", str(job_dir),
        "--filesize-max", str(max_bytes),
        "--no-skip",
    ]
    cookies = cookies_path()
    if cookies:
        cmd += ["--cookies", str(cookies)]
    if _proxy():
        cmd += ["--proxy", _proxy()]
    cmd.append(url)
    if progress:
        progress.watch_dir = job_dir
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=1800)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        proc.kill()
        await proc.wait()
        raise
    return collect_files(job_dir, max_bytes), clean_error(stderr.decode("utf-8", "ignore"))


async def download_bunkr(
    url: str, job_dir: Path, max_bytes: int, progress: Progress | None = None
) -> list[Path]:
    """Bunkr file (/f/, /v/, /i/, /d/) or album (/a/)."""
    job_dir.mkdir(parents=True, exist_ok=True)
    referer = _referer(url)

    done: dict[int, Path] = {}   # link index -> downloaded file
    total_links = 0
    hosts_tried: list[str] = []
    last_error: Exception | None = None

    for attempt in range(1, ATTEMPTS + 1):
        if attempt > 1:
            await asyncio.sleep(RETRY_DELAYS[min(attempt - 2, len(RETRY_DELAYS) - 1)])
        try:
            links = await _resolve_urls(url)  # fresh CDN link(s) every attempt
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # resolve itself failed; retry, then fallback
            last_error = exc
            continue
        total_links = max(total_links, len(links))
        if progress and len(links) > 1:
            progress.album_total = len(links)
            progress.album_done = len(done)
            progress.album_bytes = sum(f.stat().st_size for f in done.values())
        for i, link in enumerate(links):
            if i in done:
                continue
            host = urlparse(link).hostname or link
            if host not in hosts_tried:
                hosts_tried.append(host)
            # Backpressure: do not outrun uploads / fill the disk.
            while progress and getattr(progress, "album_uploading", 0) > 4:
                await asyncio.sleep(5)
            try:
                if progress and len(links) > 1:
                    progress.name = f"[{len(done) + 1}/{len(links)}] downloading…"
                done[i] = await _download_cdn(link, job_dir, max_bytes, referer, progress)
                if progress and len(links) > 1:
                    progress.album_done = len(done)
                    progress.album_bytes = sum(f.stat().st_size for f in done.values())
                    progress.name = f"[{len(done)}/{len(links)}] {done[i].name}"
                    if progress.on_file_ready:
                        await progress.on_file_ready(done[i])
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_error = exc
        if total_links and len(done) >= total_links:
            return [done[i] for i in sorted(done)]

    if done:
        # Partial album: send what we got instead of failing everything.
        return [done[i] for i in sorted(done)]

    # Nothing downloaded directly: last resort is gallery-dl itself.
    files, err = await _gallery_dl_fallback(url, job_dir, max_bytes, progress)
    if files:
        return files

    if urlparse(url).path.lower().endswith(MEDIA_EXTENSIONS):
        return [await _download_cdn(url, job_dir, max_bytes, referer, progress)]

    combined = f"{last_error}\n{err}"
    if "ContentLengthError" in combined or "not completed" in combined:
        raise RuntimeError(
            "Bunkr CDN dropped the connection mid-download (file was "
            "partly downloaded, then cut). Bot retried 5 times with "
            "fresh links. This is CDN rate-limiting/instability after "
            "heavy downloading — wait 10-30 minutes and resend the "
            f"same link. Last error: {last_error}".strip()
        )
    if "429" in combined:
        raise RuntimeError(
            "Bunkr CDN rate-limited this bot (HTTP 429 Too Many Requests) "
            "after heavy downloading. Wait 10-30 minutes and retry the "
            f"same link. Last error: {last_error}".strip()
        )
    if "sign" in combined.lower() and ("403" in combined or "404" in combined):
        # Bunkr moved its signing server (now glb-apisign.cdn.cr); old
        # gallery-dl calls dead bunkr.fi/bunkr.by /sign hosts. Not a CDN
        # refusal and not an IP block: every Bunkr file fails this way.
        raise RuntimeError(
            "Bunkr signing failed (403/404 on /sign). Signer host may "
            "have moved again — bot auto-discovers it from Bunkr pages; "
            "if this persists, signer method changed and needs a code "
            "update.\n"
            f"Last error: {combined}".strip()
        )
    hosts = ", ".join(hosts_tried) or "unknown CDN host"
    raise RuntimeError(
        f"Bunkr's CDN server refused the connection from this VPS "
        f"(host: {hosts}). The link itself resolved fine, so this is "
        f"either that file's Bunkr server being down, or Bunkr blocking "
        f"this VPS IP. Test: open the same link on your phone, and try a "
        f"different Bunkr link in the bot. Only this file failing = "
        f"server down, retry later. Every Bunkr file failing while the "
        f"phone works = VPS IP blocked (needs a proxy via BUNKR_PROXY "
        f"in .env, or wait for the block to lift). Also keep gallery-dl "
        f"updated: pip install -U gallery-dl\n"
        f"Last error: {last_error}\n{err}".strip()
    )
