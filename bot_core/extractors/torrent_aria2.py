import asyncio
import re
from collections import deque
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ..jobs import Progress

# aria2 summary line:  [#a1b2c3 12MiB/100MiB(12%) CN:5 SD:3 DL:1.2MiB ETA:1m]
ENTRY = re.compile(r"\[#\w+ ([\d.]+)([KMGT]?)i?B/([\d.]+)([KMGT]?)i?B")
CN = re.compile(r"CN:(\d+)")   # connections
SD = re.compile(r"SD:(\d+)")   # connected seeders
UNITS = {"": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4}


async def download_torrent(
    target: str,
    job_dir: Path,
    max_bytes: int,
    progress: Progress | None = None,
    timeout_seconds: int = 3600,
) -> list[Path]:
    cmd = [
        "aria2c",
        "--dir", str(job_dir),
        "--seed-time=0",
        "--max-connection-per-server=16",
        "--split=16",
        "--bt-stop-timeout=300",       # give up only after 5 min with zero speed
        "--bt-max-peers=80",
        "--enable-dht=true",
        "--enable-peer-exchange=true",
        "--bt-enable-lpd=true",
        "--file-allocation=none",
        "--follow-torrent=mem",
        "--summary-interval=1",
        "--console-log-level=warn",
        "--human-readable=true",
    ]

    is_file = target.lower().endswith(".torrent") and Path(target).is_file()
    if is_file:
        cmd.extend(["--torrent-file", target])
    else:
        cmd.append(target)
        if progress:
            dn = parse_qs(urlparse(target).query).get("dn")
            progress.name = dn[0] if dn else "Fetching torrent metadata…"

    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    tail: deque[str] = deque(maxlen=6)

    async def pump() -> None:
        async for raw in proc.stdout:
            line = raw.decode("utf-8", "ignore").strip()
            hits = ENTRY.findall(line)
            if hits and progress:
                progress.done = int(sum(float(d) * UNITS[du] for d, du, _, _ in hits))
                progress.total = int(sum(float(t) * UNITS[tu] for _, _, t, tu in hits))
                cn = CN.findall(line)
                if cn:
                    seeds = sum(int(x) for x in SD.findall(line))
                    progress.seeds = seeds
                    progress.peers = max(sum(int(x) for x in cn) - seeds, 0)
            elif line and not line.startswith(("***", "===", "FILE:", "Status Legend", "(OK)", "gid")):
                tail.append(line)

    try:
        await asyncio.wait_for(pump(), timeout=timeout_seconds)
        await proc.wait()
    except asyncio.CancelledError:  # user pressed Cancel
        proc.kill()
        await proc.wait()
        raise
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise TimeoutError("Torrent download timed out.")

    if proc.returncode != 0:
        hint = ""
        if proc.returncode == 7:
            hint = "\n(no peers/seeds found or download stalled - dead torrent, or the server firewall blocks torrent ports)"
        raise RuntimeError(f"aria2c failed (code {proc.returncode}): {chr(10).join(tail)[-400:]}{hint}")

    source_torrent = Path(target) if is_file else None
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
