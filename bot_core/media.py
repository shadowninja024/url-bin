"""Make videos Telegram-streamable: H.264/AAC MP4 + faststart, plus thumbnail/duration/size."""
import asyncio
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .jobs import Progress

VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".flv", ".wmv", ".ts", ".3gp", ".mpg", ".mpeg"}
_KV = re.compile(r"^[a-z_0-9]+=\S*$")


@dataclass
class VideoInfo:
    path: Path
    duration: int
    width: int
    height: int
    thumb: Path | None
    preview: Path | None = None


async def _probe(path: Path) -> dict | None:
    proc = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
    )
    out, _ = await proc.communicate()
    try:
        return json.loads(out)
    except Exception:
        return None


def _dims(video: dict) -> tuple[int, int]:
    w, h = int(video.get("width") or 0), int(video.get("height") or 0)
    rot = (video.get("tags") or {}).get("rotate")
    for sd in video.get("side_data_list") or []:
        rot = sd.get("rotation", rot)
    try:
        if rot is not None and abs(int(float(rot))) % 180 == 90:
            w, h = h, w
    except ValueError:
        pass
    return w, h


async def _ffmpeg(args: list[str], progress: Progress | None, duration: float) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-y", "-nostdin", "-v", "error", "-progress", "pipe:1", *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    tail: list[str] = []
    async for raw in proc.stdout:
        line = raw.decode("utf-8", "ignore").strip()
        if line.startswith(("out_time_us=", "out_time_ms=")) and progress and duration:
            try:
                secs = int(line.split("=")[1]) / 1_000_000
                progress.pct = min(99.0, secs * 100 / duration)
            except ValueError:
                pass
        elif line and not _KV.match(line):
            tail.append(line)
    await proc.wait()
    return proc.returncode, "\n".join(tail[-5:])


def _moov_first(path: Path) -> bool:
    """True if the MP4 moov box sits before mdat (already faststart)."""
    try:
        with path.open("rb") as fh:
            while True:
                header = fh.read(8)
                if len(header) < 8:
                    return False
                size = int.from_bytes(header[:4], "big")
                kind = header[4:8]
                if kind == b"moov":
                    return True
                if kind == b"mdat":
                    return False
                if size == 1:  # 64-bit size follows
                    size = int.from_bytes(fh.read(8), "big")
                    fh.seek(size - 16, 1)
                elif size == 0:
                    return False
                else:
                    fh.seek(size - 8, 1)
    except OSError:
        return False


async def _thumb(video: Path, duration: float) -> Path | None:
    """Bunkr-style contact sheet: 4x4 grid of frames across the whole video.

    Fast path: 16 input seeks (decode 16 frames, not the whole video).
    """
    out = video.parent / f".{video.stem}.thumb.jpg"
    if duration >= 20:
        times = [duration * (0.02 + 0.96 * i / 15) for i in range(16)]
        args: list[str] = []
        for t in times:
            args += ["-ss", f"{t:.2f}", "-i", str(video)]
        fc = ";".join(f"[{i}:v]scale=320:-2[s{i}]" for i in range(16))
        fc += ";" + ";".join(
            "".join(f"[s{r*4+c}]" for c in range(4)) + f"hstack=inputs=4[row{r}]"
            for r in range(4))
        fc += ";[row0][row1][row2][row3]vstack=inputs=4"
        rc, _ = await _ffmpeg(
            [*args, "-filter_complex", fc, "-frames:v", "1", "-q:v", "3", str(out)], None, 0,
        )
        if rc == 0 and out.exists() and out.stat().st_size > 0:
            return out
    # short video or contact sheet failed: single frame
    scale = "scale='if(gt(iw,ih),320,-2)':'if(gt(iw,ih),-2,320)'"
    for ts in (min(duration * 0.1, 10), 0):
        rc, _ = await _ffmpeg(["-ss", f"{ts:.2f}", "-i", str(video), "-frames:v", "1", "-vf", scale, "-q:v", "4", str(out)], None, 0)
        if rc == 0 and out.exists() and out.stat().st_size > 0:
            return out
    return None


async def prepare_video(path: Path, progress: Progress | None = None) -> VideoInfo | None:
    """Returns None if the file isn't a real video (caller sends it as a document)."""
    info = await _probe(path)
    if not info:
        return None
    streams = info.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic") != 1), None)
    if not v:
        return None
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = float(info.get("format", {}).get("duration") or v.get("duration") or 0)

    v_ok = v.get("codec_name") == "h264"
    a_ok = a is None or a.get("codec_name") in ("aac", "mp3")
    if v_ok and a_ok:
        codec = ["-c", "copy"]                       # just remux + faststart (fast)
    elif v_ok:
        codec = ["-c:v", "copy", "-c:a", "aac", "-b:a", "128k"]
    else:  # hevc/vp9/av1: NO re-encode (1080p libx264 on 1-core VPS took
        # 24+ min and ate RAM). Remux copy only; Telegram may show it as
        # file instead of stream, but it arrives in seconds and plays in
        # any player. Set OPTIMIZE_REENCODE=1 in .env to restore old way.
        if os.getenv("OPTIMIZE_REENCODE") == "1":
            codec = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                     "-pix_fmt", "yuv420p", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                     "-threads", "1", "-c:a", "aac", "-b:a", "128k"]
        elif v.get("codec_name") == "h264":
            codec = ["-c:v", "copy", "-c:a", "aac", "-b:a", "128k"]
        else:
            codec = ["-c", "copy"]

    # Already streamable (H.264/AAC MP4 with moov first): skip the rewrite
    # entirely -- most Instagram/Bunkr files land here, saving ~1 min each.
    if v_ok and a_ok and path.suffix.lower() in (".mp4", ".m4v") and _moov_first(path):
        if progress:
            progress.pct = 100.0
        w, h = _dims(v)
        thumb = await _thumb(path, duration)
        return VideoInfo(path, int(duration), w, h, thumb)

    tmp = path.with_name(f"{path.stem}.__stream.mp4")
    rc, err = await _ffmpeg(
        ["-i", str(path), "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn", *codec,
         "-movflags", "+faststart", str(tmp)],
        progress, duration,
    )
    final = path
    if rc == 0 and tmp.exists() and tmp.stat().st_size > 0:
        final = path.with_suffix(".mp4")
        if path != final:
            path.unlink(missing_ok=True)
        os.replace(tmp, final)
    else:
        tmp.unlink(missing_ok=True)  # keep the original; still send it as a video

    out = await _probe(final) or info
    ov = next((s for s in out.get("streams", []) if s.get("codec_type") == "video"), v)
    w, h = _dims(ov)
    duration = float(out.get("format", {}).get("duration") or duration or 0)
    thumb = await _thumb(final, duration)
    return VideoInfo(final, int(duration), w, h, thumb)
