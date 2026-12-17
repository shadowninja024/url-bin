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

from bot_core.extractors import (
    download_bunkr,
    download_direct,
    download_social,
    download_torrent,
)
from bot_core.router import SourceType, classify_url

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
    if not files:
        await status_msg.edit_text("No downloadable files within the 2 GB limit were found.")
        return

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
    if source_type == SourceType.TORRENT:
        return await download_torrent(target, job_dir, MAX_FILE_BYTES)
    if source_type == SourceType.BUNKR:
        return await download_bunkr(target, job_dir, MAX_FILE_BYTES)
    if source_type == SourceType.SOCIAL:
        return await download_social(target, job_dir, MAX_FILE_BYTES)
    if source_type == SourceType.DIRECT:
        return await download_direct(target, job_dir, MAX_FILE_BYTES)
    raise ValueError(f"Unsupported source type: {source_type}")


@app.on_message(filters.command("start"))
async def start_handler(_, message: Message) -> None:
    chat_mode = "private chat" if message.chat.type == ChatType.PRIVATE else "this group"
    await message.reply_text(
    f"**url-bin** is ready.\nSend a direct link, social media URL, Bunkr link, magnet link, or `.torrent` file and I'll upload files (up to 2 GB) to {chat_mode}."
    )
    
