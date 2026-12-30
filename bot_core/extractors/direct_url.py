import asyncio
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

import aiohttp

from ..jobs import Progress


def _safe_filename(url: str, content_disposition: str | None) -> str:
    if content_disposition:
        match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', content_disposition, re.I)
        if match:
            name = Path(unquote(match.group(1))).name
            if name:
                return re.sub(r"[^\w.\- ()]", "_", name)[:120]

    path_name = Path(unquote(urlparse(url).path)).name
    if path_name:
        return re.sub(r"[^\w.\- ()]", "_", path_name)[:120]
    return "downloaded_file"


async def download_direct(
    url: str,
    job_dir: Path,
    max_bytes: int,
    headers: dict[str, str] | None = None,
    progress: Progress | None = None,
    _parallel_tried: bool = False,
) -> list[Path]:
    job_dir.mkdir(parents=True, exist_ok=True)
    timeout = aiohttp.ClientTimeout(total=1800, sock_connect=30, sock_read=120)
    req_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    }
    if headers:
        req_headers.update(headers)

    async with aiohttp.ClientSession(timeout=timeout, headers=req_headers) as session:
        async with session.get(url, allow_redirects=True) as resp:
            resp.raise_for_status()

            if resp.content_length and resp.content_length > max_bytes:
                raise ValueError(
                    f"Remote file is too large ({resp.content_length / (1024**3):.2f} GB > 2.00 GB limit)."
                )

            filename = _safe_filename(str(resp.url), resp.headers.get("Content-Disposition"))
            out_path = job_dir / filename
            written = 0
            if progress:
                progress.name, progress.done = filename, 0
                progress.total = resp.content_length or 0

            # Large file + range support: 8 parallel connections beat
            # one slow connection (many CDNs throttle per-connection).
            total = resp.content_length or 0
            if not _parallel_tried and total >= 8 * 1024 * 1024 and "bytes" in (
                resp.headers.get("Accept-Ranges") or ""
            ).lower():
                final_url = str(resp.url)
                resp.close()
                try:
                    await _download_parallel(
                        session, final_url, out_path, total, progress
                    )
                    return [out_path]
                except asyncio.CancelledError:
                    out_path.unlink(missing_ok=True)
                    raise
                except Exception:
                    out_path.unlink(missing_ok=True)
                    # fall through to the single-connection download
                    return await download_direct(url, job_dir, max_bytes, headers, progress, _parallel_tried=True)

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
            except Exception:
                out_path.unlink(missing_ok=True)
                raise

    return [out_path] if out_path.exists() else []


async def _download_parallel(session, url, out_path, total, progress, workers=16):
    part_size = (total + workers - 1) // workers
    ranges = [
        (i * part_size, min(total - 1, (i + 1) * part_size - 1))
        for i in range(workers)
        if i * part_size < total
    ]
    done = [0]

    async def fetch_part(index, start, end):
        part_path = out_path.with_suffix(out_path.suffix + f".part{index}")
        async with session.get(
            url, headers={"Range": f"bytes={start}-{end}"}
        ) as resp:
            if resp.status != 206:
                raise RuntimeError(f"range request refused ({resp.status})")
            with part_path.open("wb") as f:
                async for chunk in resp.content.iter_chunked(1024 * 1024):
                    f.write(chunk)
                    done[0] += len(chunk)
                    if progress:
                        progress.done = done[0]
        if part_path.stat().st_size != end - start + 1:
            raise RuntimeError("range part size mismatch")
        return part_path

    parts = await asyncio.gather(
        *(fetch_part(i, a, b) for i, (a, b) in enumerate(ranges))
    )
    try:
        with out_path.open("wb") as out:
            for part in parts:
                with part.open("rb") as f:
                    while chunk := f.read(1024 * 1024):
                        out.write(chunk)
    finally:
        for part in parts:
            part.unlink(missing_ok=True)
