import asyncio
import os
import re
import shutil
import uuid
from pathlib import Path

from dotenv import load_dotenv
from pyrogram import Client, filters
from pyrogram.enums import ChatType
from pyrogram.types import Message

from url_bin.router import SourceType, classify_url

load_dotenv()

BOT_TOKEN = os.environ["BOT_TOKEN"]
API_ID = int(os.environ["API_ID"])
API_HASH = os.environ["API_HASH"]
MAX_FILE_BYTES = int(os.getenv("MAX_FILE_BYTES", str(2 * 1024 * 1024 * 1024)))
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "downloads"))
ALLOWED_USERS = {
    int(uid.strip())
    for uid in os.getenv("ALLOWED_USERS", "").split(",")
    if uid.strip().isdigit()
}

URL_PATTERN = re.compile(r"(https?://\S+|magnet:\?\S+)", re.IGNORECASE)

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


async def upload_files(target_chat_id: int, files: list[Path], status_msg: Message) -> None:
    for file_path in sorted(files):
        if not file_path.exists() or not file_path.is_file():
            continue

        size = file_path.stat().st_size
        if size > MAX_FILE_BYTES:
            await status_msg.edit_text(
                f"Skipped `{file_path.name}`: exceeds 2 GB limit ({size / (1024**3):.2f} GB)."
            )
            continue

        await status_msg.edit_text(f"Uploading `{file_path.name}`...")
        await app.send_document(
            chat_id=target_chat_id,
            document=str(file_path),
            caption=file_path.name,
        )


async def run_extractor(source_type: SourceType, target: str, job_dir: Path) -> list[Path]:
    # Wire each extractor module here as you build it:
    # - SourceType.TORRENT -> url_bin.extractors.torrent_aria2.download_torrent(target, job_dir)
    # - SourceType.BUNKR   -> url_bin.extractors.bunkr.download_bunkr(target, job_dir)
    # - SourceType.SOCIAL  -> url_bin.extractors.social_ytdlp.download_social(target, job_dir)
    # - SourceType.DIRECT  -> url_bin.extractors.direct_url.download_direct(target, job_dir)
    raise NotImplementedError(f"Extractor for '{source_type.value}' is not wired yet: {target}")


@app.on_message(filters.command("start"))
async def start_handler(_, message: Message) -> None:
    chat_mode = "private chat" if message.chat.type == ChatType.PRIVATE else "this group"
    await message.reply_text(
        f"**url-bin** is ready.\n"
        f"Send a direct link, social media URL, Bunkr link, magnet link, or `.torrent` file "
        f"and I'll upload files (up to 2 GB) to {chat_mode}."
    )


@app.on_message(filters.document | filters.text)
async def handle_message(_, message: Message) -> None:
    if not is_authorized(message):
        return

    if message.chat.type not in (ChatType.PRIVATE, ChatType.GROUP, ChatType.SUPERGROUP):
        return

    job_id = uuid.uuid4().hex[:10]
    job_dir = DOWNLOAD_DIR / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    status_msg = None

    try:
        if message.document and message.document.file_name and message.document.file_name.lower().endswith(".torrent"):
            if message.document.file_size and message.document.file_size > 10 * 1024 * 1024:
                await message.reply_text("Torrent file is too large.")
                return
            status_msg = await message.reply_text("Queued `.torrent` file...")
            torrent_path = job_dir / message.document.file_name
            await message.download(file_name=str(torrent_path))
            source_type = SourceType.TORRENT
            target = str(torrent_path)
        else:
            text = message.text or message.caption or ""
            match = URL_PATTERN.search(text)
            if not match:
                return
            target = match.group(1)
            source_type = classify_url(target)
            if source_type == SourceType.UNKNOWN:
                return
            status_msg = await message.reply_text(f"Queued ({source_type.value})...")

        async with job_lock:
            await status_msg.edit_text(f"Downloading ({source_type.value})...")
            downloaded_files = await run_extractor(source_type, target, job_dir)
            await upload_files(message.chat.id, downloaded_files, status_msg)

        await status_msg.delete()
    except NotImplementedError as exc:
        if status_msg:
            await status_msg.edit_text(str(exc))
    except Exception as exc:
        if status_msg:
            await status_msg.edit_text(f"Error: `{type(exc).__name__}: {exc}`")
    finally:
        # Always clean up temporary files so disk space stays free
        shutil.rmtree(job_dir, ignore_errors=True)


if __name__ == "__main__":
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    app.run()
  
