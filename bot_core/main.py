import asyncio
import os
import sys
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
from pyrogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot_core.extractors import (
    download_boldwebseries,
    download_btbf,
    download_bunkr,
    download_direct,
    download_kbj,
    download_social,
    list_quality_options_sync,
    download_torrent,
    download_universal,
)
from bot_core.jobs import JOBS, Job, Progress, human_size, human_time
from bot_core.media import VIDEO_EXTS, prepare_video
from bot_core import scheduler
from bot_core.router import SourceType, classify_url
from bot_core.sysinfo import status_text

load_dotenv()

BOT_TOKEN = os.environ["BOT_TOKEN"]
API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
VERSION = "1.7.4"  # bump + CHANGELOG.md entry on every update

MAX_FILE_BYTES = int(os.getenv("MAX_FILE_BYTES", str(2 * 1024 * 1024 * 1024)))
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "downloads")).resolve()
ALLOWED_USERS = {
    int(uid.strip())
    for uid in os.getenv("ALLOWED_USERS", "").split(",")
    if uid.strip().isdigit()
}

URL_PATTERN = re.compile(r"(https?://\S+|magnet:\?\S+)", re.IGNORECASE)
EDIT_INTERVAL = 3  # base seconds between progress-message edits (auto-slows with more active jobs)
MAX_LINKS_PER_MESSAGE = int(os.getenv("MAX_LINKS_PER_MESSAGE", "25"))
CANCELLABLE = {SourceType.TORRENT, SourceType.DIRECT, SourceType.BUNKR, SourceType.BTBF, SourceType.BOLDWEBSERIES, SourceType.KBJ, SourceType.UNIVERSAL}
_ids = count(1)
# YouTube quality picker: token -> {url, options, owner, message}
_pending_quality: dict[str, dict] = {}
_tasks: set[asyncio.Task] = set()  # keep references so background jobs aren't garbage-collected

# Pyrogram defaults to max_concurrent_transmissions=1: only ONE file
# upload/download at a time across the whole bot, which capped upload
# speed far below the VPS line rate. 8 lets jobs/files upload in
# parallel (single big files already use 4 part-workers internally).
# tgcrypto must be installed or AES falls back to slow pure Python.
UPLOAD_PARALLEL = max(1, int(os.getenv("UPLOAD_PARALLEL", "8")))
try:
    import tgcrypto  # noqa: F401
    _crypto = "tgcrypto (fast)"
except ImportError:
    _crypto = "pure-Python AES (SLOW - install tgcrypto!)"
print(f"[url-bin] v{VERSION} crypto={_crypto} upload_parallel={UPLOAD_PARALLEL}", flush=True)

app = Client(
    name="url_bin_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN,
    workdir=".",
    workers=8,
    max_concurrent_transmissions=UPLOAD_PARALLEL,
)


def is_authorized(message: Message) -> bool:
    if not ALLOWED_USERS:
        return True
    return bool(message.from_user and message.from_user.id in ALLOWED_USERS)


async def safe_edit(msg: Message, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    try:
        await msg.edit_text(text[:3900], parse_mode=ParseMode.DISABLED, reply_markup=markup)
    except FloodWait as e:
        await asyncio.sleep(e.value)
    except Exception:
        pass  # "message not modified" etc. - never fatal


def cancel_markup(job: Job) -> InlineKeyboardMarkup | None:
    if not job.cancellable:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ Cancel", callback_data=f"cancel:{job.id}")]])


async def ticker(job: Job, status: Message) -> None:
    """Refresh the status message (bar / speed / ETA / seeds) and keep the Cancel button on it."""
    last = ""
    markup = cancel_markup(job)
    while True:
        # slow the edits down when several jobs are active so Telegram doesn't flood-limit us
        await asyncio.sleep(EDIT_INTERVAL * max(1, scheduler.active_count()))
        job.progress.tick()
        text = job.render()
        if text != last:
            last = text
            await safe_edit(status, text, markup)


async def upload_files(chat_id: int, files: list[Path], job: Job, pipeline: bool = False) -> int:
    p = job.progress
    files = [f for f in sorted(files) if f.is_file()]
    sent = 0
    # Aggregate progress across parallel uploads.
    parts: dict[int, tuple[int, int]] = {}

    def make_progress(key: int):
        async def on_progress(current: int, total: int) -> None:
            parts[key] = (current, total)
            p.done = sum(c for c, _ in parts.values())
            p.total = sum(t for _, t in parts.values())
        return on_progress

    # Up to 4 files of one job upload at once (albums); Pyrogram's
    # max_concurrent_transmissions bounds the bot-wide total.
    sem = asyncio.Semaphore(4)

    async def send_one(i: int, fp: Path) -> bool:
        tag = f" ({i}/{len(files)})" if len(files) > 1 else ""
        if fp.stat().st_size > MAX_FILE_BYTES:
            return False
        async with sem:
            video = None
            if fp.suffix.lower() in VIDEO_EXTS:
                if not pipeline:
                    p.set("convert", name=fp.name + tag)
                video = await prepare_video(fp, p)
                if video:
                    fp = video.path
                    if fp.stat().st_size > MAX_FILE_BYTES:
                        return False
            if not pipeline:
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
                    progress=make_progress(i),
                )
            else:
                await app.send_document(
                    chat_id=chat_id,
                    document=str(fp),
                    caption=fp.name,
                    parse_mode=ParseMode.DISABLED,
                    progress=make_progress(i),
                )
            return True

    if len(files) == 1:
        sent = int(await send_one(1, files[0]))
    else:
        results = await asyncio.gather(
            *(send_one(i, fp) for i, fp in enumerate(files, 1))
        )
        sent = sum(1 for r in results if r)
    return sent


async def run_extractor(source_type: SourceType, target: str, job_dir: Path, p: Progress, format_selector: str | None = None) -> list[Path]:
    if source_type == SourceType.TORRENT:
        return await download_torrent(target, job_dir, MAX_FILE_BYTES, progress=p)
    if source_type == SourceType.BUNKR:
        return await download_bunkr(target, job_dir, MAX_FILE_BYTES, progress=p)
    if source_type == SourceType.BTBF:
        return await download_btbf(target, job_dir, MAX_FILE_BYTES, progress=p)
    if source_type == SourceType.BOLDWEBSERIES:
        return await download_boldwebseries(target, job_dir, MAX_FILE_BYTES, progress=p)
    if source_type == SourceType.KBJ:
        return await download_kbj(target, job_dir, MAX_FILE_BYTES, progress=p)
    if source_type == SourceType.SOCIAL:
        return await download_social(target, job_dir, MAX_FILE_BYTES, progress=p, format_selector=format_selector)
    if source_type == SourceType.DIRECT:
        return await download_direct(target, job_dir, MAX_FILE_BYTES, progress=p)
    if source_type == SourceType.UNIVERSAL:
        return await download_universal(target, job_dir, MAX_FILE_BYTES, progress=p)
    raise ValueError(f"Unsupported source type: {source_type}")


def describe(source_type: SourceType, target: str) -> str:
    host = (urlparse(target).hostname or "").removeprefix("www.")
    return {
        SourceType.TORRENT: "Torrent / magnet link",
        SourceType.BUNKR: "Bunkr link",
        SourceType.BTBF: "BornToBeFuck link",
        SourceType.BOLDWEBSERIES: "BoldWebSeries link",
        SourceType.KBJ: f"KBJ link ({host})",
        SourceType.SOCIAL: f"Social media link ({host})",
        SourceType.DIRECT: f"Direct link ({host})",
        SourceType.UNIVERSAL: f"Universal link ({host})",
    }.get(source_type, "Link")


async def process_job(
    message: Message, source_type: SourceType, target: str, cleanup_dir: Path | None = None,
    format_selector: str | None = None,
) -> None:
    label = describe(source_type, target)
    job = Job(
        id=next(_ids),
        url=target if source_type != SourceType.TORRENT or target.startswith("magnet") else "torrent file",
        label=label,
        owner=message.from_user.id if message.from_user else 0,
        cancellable=source_type in CANCELLABLE,
    )
    job.task = asyncio.current_task()
    job.progress.set("queued")
    JOBS[job.id] = job

    job_dir = DOWNLOAD_DIR / uuid.uuid4().hex
    job.dir = job_dir
    tick_task = None
    status = None
    try:
        status = await message.reply_text(
            f"🔗 Link detected: {label}\n⏳ Checking server resources…",
            quote=True,
            parse_mode=ParseMode.DISABLED,
            reply_markup=cancel_markup(job),
        )
        tick_task = asyncio.create_task(ticker(job, status))
        await scheduler.acquire(job, DOWNLOAD_DIR)  # waits for a free slot + enough RAM + disk

        job_dir.mkdir(parents=True, exist_ok=True)
        job.progress.set("download")
        job.created = time.time()
        # Pipelined album upload: send each Bunkr file as soon as it
        # finishes downloading instead of waiting for the whole album.
        pipelined: set[Path] = set()
        upload_tasks: list[asyncio.Task] = []
        upload_sem = asyncio.Semaphore(2)
        async def _pipe_upload(fp: Path) -> None:
            job.progress.album_uploading += 1
            print(f"[pipeline] uploading {fp.name}", flush=True)
            try:
             async with upload_sem:
                try:
                    n = await upload_files(message.chat.id, [fp], job, pipeline=True)
                    if n:
                        job.progress.album_uploaded += 1
                        fp.unlink(missing_ok=True)  # free disk immediately
                        fp.with_suffix(".mp4").unlink(missing_ok=True)
                except Exception as exc:
                    print(f"[pipeline] upload {fp.name} failed: {exc}", flush=True)
            finally:
                job.progress.album_uploading -= 1
        if source_type == SourceType.BUNKR:
            async def _on_ready(fp: Path) -> None:
                pipelined.add(fp)
                upload_tasks.append(asyncio.create_task(_pipe_upload(fp)))
            job.progress.on_file_ready = _on_ready
        files = await run_extractor(source_type, target, job_dir, job.progress, format_selector)
        if not files:
            raise RuntimeError("No downloadable files within the 2 GB limit were found.")
        remaining = [f for f in files if f not in pipelined]
        sent = await upload_files(message.chat.id, remaining, job) if remaining else 0
        if upload_tasks:
            await asyncio.gather(*upload_tasks, return_exceptions=True)
            sent += job.progress.album_uploaded
        tick_task.cancel()
        total_size = sum(f.stat().st_size for f in files if f.exists())
        await safe_edit(status, f"✅ Done - {sent} file(s) sent.\n💾 Total size {human_size(total_size)}\n⏱ Total time {human_time(time.time() - job.created)}")
    except asyncio.CancelledError:
        if tick_task:
            tick_task.cancel()
        if not job.cancelled:
            raise  # bot is shutting down
        if status:
            await safe_edit(status, "🛑 Cancelled. Temporary files removed.")
    except Exception as exc:
        if tick_task:
            tick_task.cancel()
        err = str(exc).strip() or exc.__class__.__name__
        if status:
            await safe_edit(status, f"❌ Failed: {err[-1500:]}")
    finally:
        if tick_task:
            tick_task.cancel()
        scheduler.release(job)
        JOBS.pop(job.id, None)
        shutil.rmtree(job_dir, ignore_errors=True)
        if cleanup_dir:
            shutil.rmtree(cleanup_dir, ignore_errors=True)


def _is_youtube(target: str) -> bool:
    host = (urlparse(target).hostname or "").removeprefix("www.")
    return host in ("youtube.com", "youtu.be") or host.endswith(".youtube.com")


async def youtube_quality_job(message: Message, target: str) -> None:
    """Check available YouTube qualities and ask the user to pick one."""
    status = await message.reply_text(
        "🔗 YouTube link detected\n⏳ Checking available qualities…",
        quote=True, parse_mode=ParseMode.DISABLED,
    )
    try:
        title, options = await asyncio.to_thread(list_quality_options_sync, target)
    except Exception as exc:
        await safe_edit(status, f"❌ Could not check qualities: {str(exc).strip()[-800:]}")
        return
    if not options:
        await safe_edit(
            status,
            "❌ YouTube offered no downloadable qualities for this link. "
            "This usually means it is blocking the server IP — add YouTube cookies "
            "to cookies.txt (export All Sites from a logged-in browser) and try again.",
        )
        return
    token = uuid.uuid4().hex[:12]
    _pending_quality[token] = {
        "url": target, "options": options, "title": title,
        "owner": message.from_user.id if message.from_user else 0,
        "message": message, "created": time.time(),
    }
    # drop stale pickers so the dict cannot grow forever
    for old in [t for t, v in _pending_quality.items() if time.time() - v["created"] > 3600]:
        _pending_quality.pop(old, None)
    rows: list[list[InlineKeyboardButton]] = []
    for i in range(0, len(options), 2):
        row = []
        for j, opt in enumerate(options[i:i + 2], start=i):
            size = f" • {human_size(opt['size'])}" if opt.get("size") else ""
            row.append(InlineKeyboardButton(f"{opt['label']}{size}", callback_data=f"ytq:{token}:{j}"))
        rows.append(row)
    rows.append([InlineKeyboardButton("❌ Cancel", callback_data=f"ytq:{token}:x")])
    await safe_edit(
        status,
        f"🎬 {title}\n\nWhich quality do you want?",
        InlineKeyboardMarkup(rows),
    )



def spawn(coro) -> None:
    """Run a job in the background so the Telegram handler returns at once (many links in parallel)."""
    task = asyncio.create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


@app.on_message(filters.command("start"))
async def start_handler(_, message: Message) -> None:
    chat_mode = "private chat" if message.chat.type == ChatType.PRIVATE else "this group"
    await message.reply_text(
        f"**url-bin** v{VERSION} is ready.\nSend one or many direct links, social media URLs, Bunkr links, "
        f"magnet links, or `.torrent` files and I'll upload files (up to 2 GB) to {chat_mode}.\n"
        f"Several links run in parallel when RAM and disk allow, the rest wait in a queue.\n"
        f"Use /status for server health, /cleanup to clear old folders, /update to pull latest code + restart."
    )


@app.on_message(filters.command("status"))
async def status_handler(_, message: Message) -> None:
    if not is_authorized(message):
        return
    await message.reply_text(await status_text(DOWNLOAD_DIR), parse_mode=ParseMode.DISABLED)


def _cleanup_downloads(max_age_hours: float = 1.0) -> tuple[int, int]:
    """Delete finished job folders older than max_age_hours.

    Active job folders are never touched. Returns (folders, bytes).
    """
    import shutil as _sh
    active = {str(j.dir) for j in JOBS.values() if j.dir}
    removed = freed = 0
    now = time.time()
    if DOWNLOAD_DIR.exists():
        for child in DOWNLOAD_DIR.iterdir():
            if str(child) in active:
                continue
            try:
                if now - child.stat().st_mtime < max_age_hours * 3600:
                    continue
                size = sum(f.stat().st_size for f in child.rglob("*") if f.is_file()) if child.is_dir() else child.stat().st_size
                _sh.rmtree(child, ignore_errors=True) if child.is_dir() else child.unlink(missing_ok=True)
                removed += 1
                freed += size
            except OSError:
                pass
    return removed, freed


async def _auto_cleanup_loop() -> None:
    """Clear old download folders every 6 hours automatically."""
    while True:
        await asyncio.sleep(6 * 3600)
        try:
            removed, freed = _cleanup_downloads(1.0)
            if removed:
                print(f"[cleanup] removed {removed} old folder(s), freed {human_size(freed)}", flush=True)
        except Exception as exc:
            print(f"[cleanup] failed: {exc}", flush=True)


@app.on_message(filters.command("cleanup"))
async def cleanup_handler(_, message: Message) -> None:
    if not is_authorized(message):
        return
    removed, freed = _cleanup_downloads(0)  # everything not active, now
    await message.reply_text(
        f"🧹 Cleanup done: removed {removed} old folder(s), freed {human_size(freed)}.\n"
        "Active downloads were not touched. Auto-cleanup also runs every 6 hours.",
        parse_mode=ParseMode.DISABLED,
    )


@app.on_message(filters.command("update"))
async def update_handler(_, message: Message) -> None:
    """Pull latest code from GitHub, install deps, restart bot in place.

    Works on VPS (systemd) and PC: process replaces itself, no need
    to touch the machine. Queued jobs are lost on restart.
    """
    if not is_authorized(message):
        return
    status = await message.reply_text(f"⬆️ Updating from v{VERSION}… pulling GitHub", parse_mode=ParseMode.DISABLED)
    root = Path(__file__).resolve().parent.parent
    async def _run(*cmd: str) -> tuple[int, str]:
        proc = await asyncio.create_subprocess_exec(
            *cmd, cwd=str(root),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=600)
        return proc.returncode or 0, out.decode(errors="replace")[-500:]
    try:
        rc, out = await _run("git", "pull")
        if rc != 0:
            await safe_edit(status, f"❌ git pull failed:\n{out}")
            return
        await safe_edit(status, "⬆️ Pulled. Installing requirements…")
        rc, out = await _run(sys.executable, "-m", "pip", "install", "-q", "-r", "requirements.txt")
        if rc != 0:
            await safe_edit(status, f"❌ pip install failed:\n{out}")
            return
        await safe_edit(status, "✅ Updated. Restarting bot… send /start in ~10 seconds to see new version.")
        await asyncio.sleep(1)
        if os.name == "nt":
            # execv mangles paths with spaces on Windows; spawn + exit
            import subprocess as _sp
            _sp.Popen([sys.executable, "-m", "bot_core.main"], cwd=str(root))
            os._exit(0)
        os.execv(sys.executable, [sys.executable, "-m", "bot_core.main"])
    except Exception as exc:
        await safe_edit(status, f"❌ Update failed: {exc}")


@app.on_message(filters.command("getcookies"))
async def getcookies_handler(_, message: Message) -> None:
    """Send this bot's cookie files to owner (to forward to other bot)."""
    if not is_authorized(message):
        return
    root = Path(__file__).resolve().parent.parent
    files = sorted(root.glob("cookies*.txt"))
    if not files:
        await message.reply_text("No cookie files found on this bot.")
        return
    for f in files:
        await message.reply_document(str(f), caption=f.name, parse_mode=ParseMode.DISABLED)
    await message.reply_text(
        "⚠️ Cookie files = login sessions. Forward only to your other bot, "
        "never share with anyone else. Other bot saves them automatically "
        "when you forward/send the file to it.")


@app.on_callback_query(filters.regex(r"^cancel:(\d+)$"))
async def cancel_handler(_, cb: CallbackQuery) -> None:
    job = JOBS.get(int(cb.matches[0].group(1)))
    if not job:
        await cb.answer("This download has already finished.")
        return
    uid = cb.from_user.id if cb.from_user else 0
    if uid != job.owner and uid not in ALLOWED_USERS:
        await cb.answer("Only the person who sent this link can cancel it.", show_alert=True)
        return
    if job.cancelled:
        await cb.answer("Already cancelling…")
        return
    job.cancelled = True
    await cb.answer("Cancelling…")
    if job.task:
        job.task.cancel()


@app.on_callback_query(filters.regex(r"^ytq:([0-9a-f]+):(\d+|x)$"))
async def youtube_quality_handler(_, cb: CallbackQuery) -> None:
    token, choice = cb.matches[0].group(1), cb.matches[0].group(2)
    pending = _pending_quality.get(token)
    if not pending:
        await cb.answer("This quality picker has expired. Send the link again.", show_alert=True)
        return
    uid = cb.from_user.id if cb.from_user else 0
    if uid != pending["owner"] and uid not in ALLOWED_USERS:
        await cb.answer("Only the person who sent this link can choose.", show_alert=True)
        return
    _pending_quality.pop(token, None)
    if choice == "x":
        await cb.answer("Cancelled.")
        await safe_edit(cb.message, "🛑 Cancelled.")
        return
    opt = pending["options"][int(choice)]
    await cb.answer(f"Downloading {opt['label']}…")
    await safe_edit(cb.message, f"🎬 {pending['title']}\n⬇️ Quality selected: {opt['label']}")
    spawn(process_job(pending["message"], SourceType.SOCIAL, pending["url"],
                      format_selector=opt["selector"]))

@app.on_message(filters.text & ~filters.command(["start", "status", "cleanup", "update", "getcookies"]))
async def url_handler(_, message: Message) -> None:
    if not is_authorized(message):
        return
    raw = [m.strip().rstrip(".,;)") for m in URL_PATTERN.findall(message.text or "")]
    links = list(dict.fromkeys(raw))  # de-duplicate, keep order
    if not links:
        return

    extra = max(len(links) - MAX_LINKS_PER_MESSAGE, 0)
    started = unsupported = 0
    for target in links[:MAX_LINKS_PER_MESSAGE]:
        source_type = classify_url(target)
        if source_type == SourceType.UNKNOWN:
            unsupported += 1
            continue
        if source_type == SourceType.SOCIAL and _is_youtube(target):
            spawn(youtube_quality_job(message, target))  # ask quality first
        else:
            spawn(process_job(message, source_type, target))
        started += 1
        await asyncio.sleep(0.4)  # stagger so Telegram doesn't flood-limit the status replies

    notes = []
    if unsupported:
        notes.append(f"{unsupported} link(s) not supported")
    if extra:
        notes.append(f"{extra} link(s) skipped (max {MAX_LINKS_PER_MESSAGE} per message)")
    if notes and not started:
        await message.reply_text("That doesn't look like a supported link.\n" + "\n".join(notes))
    elif notes:
        await message.reply_text("ℹ️ " + " · ".join(notes))


@app.on_message(filters.document)
async def torrent_file_handler(_, message: Message) -> None:
    if not is_authorized(message):
        return
    doc = message.document
    name = (doc.file_name or "") if doc else ""
    if name.lower().startswith("cookies") and name.lower().endswith(".txt"):
        root = Path(__file__).resolve().parent.parent
        dest = root / Path(name).name
        await message.download(file_name=str(dest))
        await message.reply_text(
            f"🍪 Saved {dest.name} ({human_size(dest.stat().st_size)}). "
            "Active immediately, no restart needed.")
        return
    if not doc or not name.lower().endswith(".torrent"):
        return

    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    torrent_dir = DOWNLOAD_DIR / f"{uuid.uuid4().hex}_torrent"
    torrent_dir.mkdir(parents=True, exist_ok=True)
    try:
        torrent_path = await message.download(file_name=str(torrent_dir / "input.torrent"))
    except Exception:
        shutil.rmtree(torrent_dir, ignore_errors=True)
        raise
    # job removes torrent_dir itself when it finishes / is cancelled
    spawn(process_job(message, SourceType.TORRENT, str(torrent_path), cleanup_dir=torrent_dir))


if __name__ == "__main__":
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    _cleanup_downloads(1.0)
    import threading as _th
    def _cleanup_timer():
        _cleanup_downloads(1.0)
        _th.Timer(6 * 3600, _cleanup_timer).start()
    _th.Timer(6 * 3600, _cleanup_timer).start()
    app.run()
