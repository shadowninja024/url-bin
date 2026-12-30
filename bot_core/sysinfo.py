"""/status command: uptime, CPU, RAM, disk, network speed, ongoing jobs (stdlib only, Linux)."""
import asyncio
import os
import shutil
import time
from pathlib import Path

from .jobs import BOOT_TIME, JOBS, human_size, human_time


def _cpu() -> tuple[int, int]:
    if os.name != "posix":  # Windows: psutil
        import psutil
        t = psutil.cpu_times()
        return (int(sum(t) * 100), int((t.idle) * 100))
    with open("/proc/stat") as f:
        vals = [int(x) for x in f.readline().split()[1:]]
    return sum(vals), vals[3] + vals[4]  # total, idle(+iowait)


def _net() -> tuple[int, int]:
    if os.name != "posix":
        import psutil
        n = psutil.net_io_counters()
        return (n.bytes_recv, n.bytes_sent)
    rx = tx = 0
    with open("/proc/net/dev") as f:
        for line in f.readlines()[2:]:
            name, data = line.split(":", 1)
            if name.strip() == "lo":
                continue
            cols = data.split()
            rx, tx = rx + int(cols[0]), tx + int(cols[8])
    return rx, tx


def _mem() -> tuple[int, int]:
    if os.name != "posix":
        import psutil
        m = psutil.virtual_memory()
        return (m.total, m.available)
    info = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            info[k] = int(v.split()[0]) * 1024
    return info["MemTotal"], info.get("MemAvailable", info["MemFree"])


async def status_text(download_dir: Path) -> str:
    c0, n0 = _cpu(), _net()
    await asyncio.sleep(1)
    c1, n1 = _cpu(), _net()
    dt, di = c1[0] - c0[0], c1[1] - c0[1]
    cpu = 100 * (dt - di) / dt if dt else 0.0
    load = " ".join(f"{x:.2f}" for x in os.getloadavg()) if hasattr(os, "getloadavg") else "n/a"
    total, avail = _mem()
    path = download_dir if download_dir.exists() else Path(".")
    disk = shutil.disk_usage(path)
    try:
        if os.name == "posix":
            with open("/proc/uptime") as f:
                sys_up = human_time(float(f.read().split()[0]))
        else:
            import psutil
            sys_up = human_time(time.time() - psutil.boot_time())
    except Exception:
        sys_up = "n/a"

    out = [
        "📊 url-bin status",
        f"🤖 Bot uptime: {human_time(time.time() - BOOT_TIME)}",
        f"🖥 Server uptime: {sys_up}",
        f"⚙️ CPU: {cpu:.0f}% ({os.cpu_count()} cores) · load {load}",
        f"🧠 RAM: {human_size(total - avail)} / {human_size(total)} used" if total else "🧠 RAM: n/a",
        f"💽 Disk: {human_size(disk.free)} free of {human_size(disk.total)}",
        f"🌐 Network: ⬇ {human_size(n1[0] - n0[0])}/s · ⬆ {human_size(n1[1] - n0[1])}/s",
        "",
    ]
    if JOBS:
        out.append(f"📥 Ongoing links ({len(JOBS)}):")
        for i, job in enumerate(JOBS.values(), 1):
            out.append(f"{i}. {job.line()}")
            out.append(f"   {job.url[:70]}{'…' if len(job.url) > 70 else ''}")
    else:
        out.append("📥 Ongoing links: none (idle)")
    return "\n".join(out)
