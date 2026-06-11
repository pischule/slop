import asyncio
import io
import json
import logging
import os
import zipfile
from dataclasses import dataclass, asdict

from dotenv import load_dotenv
from telegram import Message, Sticker, Update
from telegram.constants import ChatAction
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO
)
logger = logging.getLogger(__name__)


@dataclass
class StickerMeta:
    emoji: str
    file_id: str
    file_unique_id: str
    width: int
    height: int
    is_animated: bool
    is_video: bool
    file_size: int | None
    filename: str


def extension(sticker: Sticker) -> str:
    if sticker.is_video:
        return ".webm"
    if sticker.is_animated:
        return ".tgs"
    return ".webp"


def check_access(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat_id = update.effective_chat.id if update.effective_chat else 0
    return chat_id in context.bot_data["allowed_chat_ids"]


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_access(update, context):
        return
    await update.message.reply_text("Send me a sticker and I'll export its entire pack.")


async def handle_sticker(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_access(update, context):
        return

    message: Message = update.message
    sticker: Sticker = message.sticker
    set_name = sticker.set_name

    if not set_name:
        await message.reply_text("This sticker doesn't belong to a pack.")
        return

    await message.reply_chat_action(ChatAction.UPLOAD_DOCUMENT)

    try:
        sticker_set = await context.bot.get_sticker_set(set_name)
    except Exception:
        logger.exception("Failed to get sticker set %s", set_name)
        await message.reply_text("Failed to fetch the sticker pack.")
        return

    title = sticker_set.title
    pack_size = len(sticker_set.stickers)
    await message.reply_text(f"Downloading \"{title}\" ({pack_size} stickers)...")

    # Download sticker files in parallel (batched to avoid flood limits)
    sem = context.bot_data.setdefault("sem", asyncio.Semaphore(4))

    async def download_one(s: Sticker, index: int) -> StickerMeta | None:
        async with sem:
            try:
                tg_file = await context.bot.get_file(s.file_id)
                ext = extension(s)
                filename = f"{index:03d}_{s.file_unique_id}{ext}"
                buf = await tg_file.download_as_bytearray()
                meta = StickerMeta(
                    emoji=s.emoji,
                    file_id=s.file_id,
                    file_unique_id=s.file_unique_id,
                    width=s.width,
                    height=s.height,
                    is_animated=s.is_animated,
                    is_video=s.is_video,
                    file_size=s.file_size,
                    filename=filename,
                )
                context.bot_data.setdefault("files", {})[filename] = bytes(buf)
                return meta
            except Exception:
                logger.exception("Failed to download sticker %s", s.file_unique_id)
                return None

    metas = await asyncio.gather(
        *[download_one(s, i) for i, s in enumerate(sticker_set.stickers, start=1)]
    )
    metas = [m for m in metas if m is not None]

    if not metas:
        await message.reply_text("Failed to download any stickers.")
        return

    # Build ZIP in memory
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for m in metas:
            data = context.bot_data["files"].get(m.filename)
            if data:
                zf.writestr(m.filename, data)

        pack_meta = {
            "name": sticker_set.name,
            "title": sticker_set.title,
            "sticker_type": sticker_set.sticker_type,
            "is_animated": any(m.is_animated for m in metas),
            "is_video": any(m.is_video for m in metas),
            "stickers": [asdict(m) for m in metas],
        }
        zf.writestr("pack.json", json.dumps(pack_meta, indent=2, ensure_ascii=False))

    zip_buf.seek(0)
    safe_title = "".join(c for c in title if c.isalnum() or c in " _-").strip()
    archive_name = f"{safe_title or set_name}.zip"

    await message.reply_document(
        document=zip_buf,
        filename=archive_name,
        caption=f"{title} — {len(metas)} stickers",
        read_timeout=120,
        write_timeout=120,
    )

    # Cleanup
    context.bot_data.pop("files", None)


async def post_init(application: Application) -> None:
    await application.bot.set_my_commands([("start", "Start the bot")])


def main() -> None:
    load_dotenv()
    token = os.environ["BOT_TOKEN"]
    raw_ids = os.environ.get("ALLOWED_CHAT_IDS", "")
    allowed = {int(x.strip()) for x in raw_ids.split(",") if x.strip()}

    app = Application.builder().token(token).post_init(post_init).build()
    app.bot_data["allowed_chat_ids"] = allowed
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.Sticker.ALL, handle_sticker))
    logger.info("Bot starting...")
    app.run_polling(allowed_updates=["message"])


if __name__ == "__main__":
    main()
