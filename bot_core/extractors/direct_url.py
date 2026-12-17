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
