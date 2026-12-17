import asyncio
import os
import re
import shutil
import time
import uuid
from itertools import count
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv
from pyrogram import Client, filters
from pyrogram.enums import ChatType, ParseMode
from pyrogram.errors import FloodWait
from pyrogram.types import Message

from bot_core.extractors import (
    download_bunkr,
    download_direct,
    download_social,
    download_torrent,
)
from bot_core.jobs import JOBS, Job, Progress, human_size, human_time
from bot_core.media import VIDEO_EXTS, prepare_video
from bot_core.router import SourceType, classify_url
from bot_core.sysinfo import status_text

load_dotenv()

BOT_TOKEN = os.environ["BOT_TOKEN"]
API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
MAX_FILE_BYTES = int(os.getenv("MAX_FILE_BYTES", str(2 * 1024 * 1024 * 1024)))
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "downloads")).resolve()
ALLOWED_USERS = {
    int(uid.strip())
    for uid in os.getenv("ALLOWED_USERS", "").split(",")
    if uid.strip().isdigit()
}

URL_PATTERN = re.compile(r"(https?://\S+|magnet:\?\S+)", re.IGNORECASE)
EDIT_INTERVAL = 3  # seconds between progress-message edits (Telegram flood-safe)
_ids = count(1)

app = Client(
    name="url_bin_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    workdir=".",
)

# Serialize heavy downloads/uploads so 1 GB RAM + 10 GB disk aren't overwhelmed
job_lock = asyncio.Lock()


def is_authorized(message: Message) -> bool:
    if not ALLOWED_USERS:
        return True
    return bool(message.from_user and message.from_user.id in ALLOWED_USERS)


async def safe_edit(msg: Message, text: str) -> None:
    try:
        await msg.edit_text(text[:3900], parse_mode=ParseMode.DISABLED)
    except FloodWait as e:
        await asyncio.sleep(e.value)
    except Exception:
        pass  # "message not modified" etc. - never fatal


async def ticker(job: Job, status: Message) -> None:
    """Refresh the single status message with a live bar / speed / ETA."""
    last = ""
    while True:
        await asyncio.sleep(EDIT_INTERVAL)
        job.progress.tick()
        text = job.render()
        if text != last:
            last = text
            await safe_edit(status, text)


async def upload_files(chat_id: int, files: list[Path], job: Job) -> int:
    p = job.progress
    files = [f for f in sorted(files) if f.is_file()]
    sent = 0

    async def on_progress(current: int, total: int) -> None:
        p.done, p.total = current, total

    for i, fp in enumerate(files, 1):
        tag = f" ({i}/{len(files)})" if len(files) > 1 else ""
        if fp.stat().st_size > MAX_FILE_BYTES:
            continue

        video = None
        if fp.suffix.lower() in VIDEO_EXTS:
            p.set("convert", name=fp.name + tag)
            video = await prepare_video(fp, p)
            if video:
                fp = video.path
                if fp.stat().st_size > MAX_FILE_BYTES:
                    continue

        p.set("upload", name=fp.name + tag)
        if video:
            await app.send_video(
                chat_id=chat_id,
                video=str(fp),
                caption=fp.name,
                parse_mode=ParseMode.DISABLED,
                duration=video.duration,
                width=video.width,
                height=video.height,
                thumb=str(video.thumb) if video.thumb else None,
                supports_streaming=True,
                progress=on_progress,
            )
        else:
            await app.send_document(
                chat_id=chat_id,
                document=str(fp),
                caption=fp.name,
                parse_mode=ParseMode.DISABLED,
                progress=on_progress,
            )
        sent += 1
    return sent


async def run_extractor(source_type: SourceType, target: str, job_dir: Path, p: Progress) -> list[Path]:
    if source_type == SourceType.TORRENT:
        return await download_torrent(target, job_dir, MAX_FILE_BYTES, progress=p)
    if source_type == SourceType.BUNKR:
        return await download_bunkr(target, job_dir, MAX_FILE_BYTES, progress=p)
    if source_type == SourceType.SOCIAL:
        return await download_social(target, job_dir, MAX_FILE_BYTES, progress=p)
    if source_type == SourceType.DIRECT:
        return await download_direct(target, job_dir, MAX_FILE_BYTES, progress=p)
    raise ValueError(f"Unsupported source type: {source_type}")


def describe(source_type: SourceType, target: str) -> str:
    host = (urlparse(target).hostname or "").removeprefix("www.")
    return {
        SourceType.TORRENT: "Torrent / magnet link",
        SourceType.BUNKR: "Bunkr link",
        SourceType.SOCIAL: f"Social media link ({host})",
        SourceType.DIRECT: f"Direct link ({host})",
    }.get(source_type, "Link")


async def process_job(message: Message, source_type: SourceType, target: str) -> None:
    label = describe(source_type, target)
    job = Job(id=next(_ids), url=target if source_type != SourceType.TORRENT or target.startswith("magnet") else "torrent file", label=label)
    JOBS[job.id] = job
    ahead = len(JOBS) - 1

    status = await message.reply_text(
        f"🔗 Link detected: {label}\n"
        + (f"⏳ {ahead} job(s) ahead of you - queued." if ahead else "⬇️ Starting download…"),
        quote=True,
        parse_mode=ParseMode.DISABLED,
    )
    job_dir = DOWNLOAD_DIR / uuid.uuid4().hex
    job_dir.mkdir(parents=True, exist_ok=True)
    tick_task = None

    try:
        async with job_lock:
            job.progress.set("download")
            job.created = time.time()
            tick_task = asyncio.create_task(ticker(job, status))
            files = await run_extractor(source_type, target, job_dir, job.progress)
            if not files:
                raise RuntimeError("No downloadable files within the 2 GB limit were found.")
            sent = await upload_files(message.chat.id, files, job)
        tick_task.cancel()
        await safe_edit(status, f"✅ Done - {sent} file(s) sent.\n⏱ Total time {human_time(time.time() - job.created)}")
    except Exception as exc:
        if tick_task:
            tick_task.cancel()
        err = str(exc).strip() or exc.__class__.__name__
        await safe_edit(status, f"❌ Failed: {err[-1500:]}")
    finally:
        if tick_task:
            tick_task.cancel()
        JOBS.pop(job.id, None)
        shutil.rmtree(job_dir, ignore_errors=True)


@app.on_message(filters.command("start"))
async def start_handler(_, message: Message) -> None:
    chat_mode = "private chat" if message.chat.type == ChatType.PRIVATE else "this group"
    await message.reply_text(
        f"**url-bin** is ready.\nSend a direct link, social media URL, Bunkr link, "
        f"magnet link, or `.torrent` file and I'll upload files (up to 2 GB) to {chat_mode}.\n"
        f"Use /status to see server health and ongoing downloads."
    )


@app.on_message(filters.command("status"))
async def status_handler(_, message: Message) -> None:
    if not is_authorized(message):
        return
    await message.reply_text(await status_text(DOWNLOAD_DIR), parse_mode=ParseMode.DISABLED)


@app.on_message(filters.text & ~filters.command(["start", "status"]))
async def url_handler(_, message: Message) -> None:
    if not is_authorized(message):
        return
    match = URL_PATTERN.search(message.text or "")
    if not match:
        return
    target = match.group(1).strip().rstrip(".,;)")
    source_type = classify_url(target)
    if source_type == SourceType.UNKNOWN:
        await message.reply_text("That doesn't look like a supported link.")
        return
    await process_job(message, source_type, target)


@app.on_message(filters.document)
async def torrent_file_handler(_, message: Message) -> None:
    if not is_authorized(message):
        return
    doc = message.document
    if not doc or not (doc.file_name or "").lower().endswith(".torrent"):
        return

    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    torrent_dir = DOWNLOAD_DIR / f"{uuid.uuid4().hex}_torrent"
    torrent_dir.mkdir(parents=True, exist_ok=True)
    try:
        torrent_path = await message.download(file_name=str(torrent_dir / "input.torrent"))
        await process_job(message, SourceType.TORRENT, str(torrent_path))
    finally:
        shutil.rmtree(torrent_dir, ignore_errors=True)


if __name__ == "__main__":
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    app.run()
