"""Shared job registry + progress tracking/rendering (stdlib only)."""
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BOOT_TIME = time.time()
JOBS: dict[int, "Job"] = {}

PHASES = {
    "queued": "⏳ Queued",
    "download": "⬇️ Downloading",
    "convert": "🎞 Optimizing for streaming",
    "upload": "⬆️ Uploading",
    "done": "✅ Done",
}


def human_size(n: float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def human_time(sec: float) -> str:
    sec = int(max(sec, 0))
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if h:
        return f"{h}h {m:02d}m {s:02d}s"
    return f"{m}m {s:02d}s" if m else f"{s}s"


def bar(pct: float, width: int = 16) -> str:
    pct = min(max(pct, 0.0), 100.0)
    filled = int(round(width * pct / 100))
    return "█" * filled + "░" * (width - filled)


def moving_bar(width: int = 16) -> str:
    """Indeterminate bar (total size unknown) - a block that slides back and forth."""
    pos = int(time.time() * 2) % (width * 2 - 2)
    pos = pos if pos < width else (width * 2 - 2) - pos
    cells = ["░"] * width
    for i in range(pos, min(pos + 4, width)):
        cells[i] = "█"
    return "".join(cells)


def scan_dir(path: Path) -> tuple[int, str]:
    """Total bytes in a folder (incl. .part files) + name of the newest file."""
    total, newest, newest_m = 0, "", 0.0
    try:
        for p in path.rglob("*"):
            if p.is_file():
                st = p.stat()
                total += st.st_size
                if st.st_mtime >= newest_m:
                    newest_m, newest = st.st_mtime, p.name
    except OSError:
        pass
    return total, newest.removesuffix(".part").removesuffix(".ytdl")


@dataclass
class Progress:
    phase: str = "queued"
    name: str = ""
    done: int = 0           # bytes
    total: int = 0          # bytes (0 = unknown)
    pct: float | None = None  # explicit percent (used while converting)
    watch_dir: Path | None = None  # if set, bytes are measured from this folder
    speed: float = 0.0
    album_total: int = 0        # files in album (0 = single file)
    album_done: int = 0         # files fully downloaded
    album_bytes: int = 0        # bytes of finished album files
    album_uploaded: int = 0     # files already sent to Telegram
    album_uploading: int = 0    # files uploading right now
    on_file_ready: object = None  # async callback(Path) for pipelined upload
    seeds: int | None = None   # torrent: connected seeders
    peers: int | None = None   # torrent: connected leechers
    _t: float = 0.0
    _last: int = 0
    _phase: str = ""

    def set(self, phase: str, name: str | None = None) -> None:
        self.phase, self.done, self.total, self.pct, self.speed = phase, 0, 0, None, 0.0
        if name is not None:
            self.name = name

    def tick(self) -> None:
        """Called every few seconds by the status updater: refresh bytes + smoothed speed."""
        now = time.monotonic()
        if self.watch_dir and self.phase == "download":
            size, newest = scan_dir(self.watch_dir)
            self.done = max(self.done, size)
            if newest:
                self.name = newest
        if self._phase != self.phase:
            self._phase, self._t, self._last, self.speed = self.phase, now, self.done, 0.0
            return
        dt = now - self._t
        if dt > 0:
            inst = max(self.done - self._last, 0) / dt
            self.speed = inst if self.speed == 0 else 0.6 * self.speed + 0.4 * inst
        self._t, self._last = now, self.done


@dataclass
class Job:
    id: int
    url: str
    label: str
    progress: Progress = field(default_factory=Progress)
    created: float = field(default_factory=time.time)
    owner: int = 0                 # Telegram user id that sent the link
    cancellable: bool = False      # torrent / direct url / bunkr only
    cancelled: bool = False
    wait_reason: str = ""          # shown while queued
    dir: Path | None = None        # job download folder (for disk accounting)
    task: Any = None               # asyncio.Task running this job

    def line(self) -> str:
        p = self.progress
        if p.phase in ("download", "upload") and p.total:
            pct = f" · {p.done * 100 / p.total:.0f}%"
        elif p.phase == "convert" and p.pct is not None:
            pct = f" · {p.pct:.0f}%"
        else:
            pct = ""
        spd = f" · {human_size(p.speed)}/s" if p.speed and p.phase in ("download", "upload") else ""
        return f"{PHASES.get(p.phase, p.phase)} · {self.label}{pct}{spd}"

    def render(self) -> str:
        p = self.progress
        if p.phase == "queued":  # static text on purpose: no message-edit spam while waiting
            return "\n".join([f"🔗 {self.label}", PHASES["queued"], f"🕒 {self.wait_reason or 'checking server resources…'}"])
        lines = [f"🔗 {self.label}", f"{PHASES.get(p.phase, p.phase)}"]
        if p.name:
            lines.append(f"📄 {p.name[:80]}")
        if p.phase in ("download", "upload"):
            if p.total:
                pct = min(p.done * 100 / p.total, 100)
                lines.append(f"[{bar(pct)}] {pct:.1f}%")
                lines.append(f"💾 {human_size(p.done)} / {human_size(p.total)}")
            else:
                lines.append(f"[{moving_bar()}]")
                lines.append(f"💾 {human_size(p.done)} (total size unknown)")
            spd = f"⚡ {human_size(p.speed)}/s" if p.speed else "⚡ …"
            if p.total and p.speed:
                spd += f" · ⏳ ETA {human_time((p.total - p.done) / p.speed)}"
            lines.append(spd)
            if p.phase == "download" and p.seeds is not None:
                lines.append(f"🌱 Seeds: {p.seeds} · 🧲 Leechers: {p.peers}")
        elif p.phase == "convert":
            pct = p.pct or 0.0
            lines.append(f"[{bar(pct)}] {pct:.0f}%")
        if p.album_total > 1:
            left = p.album_total - p.album_done
            lines.append(f"📦 Album: {p.album_done}/{p.album_total} downloaded · {left} remaining · ⬆️ {p.album_uploaded} uploaded · {p.album_uploading} uploading now")
            lines.append(f"💾 Album total so far: {human_size(p.album_bytes + (p.done if p.phase == 'download' else 0))}")
        lines.append(f"⏱ Elapsed {human_time(time.time() - self.created)}")
        return "\n".join(lines)
