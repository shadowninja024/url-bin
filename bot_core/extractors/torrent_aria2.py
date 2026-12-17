import asyncio
from pathlib import Path


async def download_torrent(
    target: str,
    job_dir: Path,
    max_bytes: int,
    timeout_seconds: int = 2400,
) -> list[Path]:
    cmd = [
        "aria2c",
        "--dir",
        str(job_dir),
        "--seed-time=0",
        "--max-connection-per-server=4",
        "--split=4",
        "--bt-stop-timeout=120",
        "--summary-interval=0",
        "--console-log-level=warn",
    ]

    if target.lower().endswith(".torrent") and Path(target).is_file():
        cmd.extend(["--torrent-file", target])
    else:
        cmd.append(target)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise TimeoutError("Torrent download timed out.")

    if proc.returncode != 0:
        err_text = stderr.decode("utf-8", errors="ignore").strip()
        raise RuntimeError(f"aria2c failed (code {proc.returncode}): {err_text[-400:]}")

    source_torrent = Path(target) if target.lower().endswith(".torrent") else None
    results: list[Path] = []

    for path in sorted(job_dir.rglob("*")):
        if not path.is_file():
            continue
        if source_torrent and path.resolve() == source_torrent.resolve():
            continue
        if path.suffix == ".aria2":
            continue
        if path.stat().st_size <= max_bytes:
            results.append(path)

    return results
  
