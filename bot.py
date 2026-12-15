#!/usr/bin/env python3
"""Telegram bot that downloads YouTube/SoundCloud audio as MP3."""

import asyncio
import logging
import os
import re
from datetime import datetime
from pathlib import Path

import yt_dlp
from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

# Load environment variables
load_dotenv()

# Bot Token
BOT_TOKEN = os.getenv('BOT_TOKEN')

# Configure logging
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logger = logging.getLogger(__name__)
# httpx logs full request URLs, which include the bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)

# yt-dlp options
YDL_OPTS = {
    'format': '140/bestaudio[acodec=opus]/bestaudio',
    'postprocessors': [{
        'key': 'FFmpegExtractAudio',
        'preferredcodec': 'mp3',
        'preferredquality': '192',
    }],
    'outtmpl': '%(title)s.%(ext)s',
    'quiet': True,
    'no_warnings': True,
    'max_duration': 420,  # 7 minutes
    'nocheckcertificate': True,
    'concurrent_fragment_downloads': 3,
    'fragment_retries': 3,
}

# cookies.txt (تنسيق Netscape) — يُستخدم للتحقق من يوتيوب إذا كان ملف الكوكيز موجوداً
COOKIES_FILE = os.getenv('COOKIES_FILE', '')
if COOKIES_FILE and os.path.isfile(COOKIES_FILE):
    YDL_OPTS['cookiefile'] = COOKIES_FILE

def _entry_to_dict(entry: dict) -> dict:
    """Normalize a yt-dlp search entry into the bot's result dict."""
    return {
        'id': entry.get('id', ''),
        'title': entry.get('title', 'Unknown'),
        'url': entry.get('url', ''),
        'duration': entry.get('duration', 0),
        'uploader': entry.get('uploader', 'Unknown'),
    }


def _results_keyboard(results: list, next_page: int) -> InlineKeyboardMarkup:
    """Build the inline keyboard for a page of search results."""
    keyboard = []
    for result in results:
        title = result['title']
        duration = result.get('duration', 0)
        if duration > 0:
            minutes = int(duration // 60)
            seconds = int(duration % 60)
            title_with_time = f"{title} ({minutes}:{seconds:02d})"
        else:
            title_with_time = title
        if len(title_with_time) > 40:
            title_with_time = title_with_time[:37] + "..."
        keyboard.append(
            [InlineKeyboardButton(title_with_time, callback_data=f"play_{result['id']}")]
        )
    keyboard.append([
        InlineKeyboardButton("➡️ المزيد", callback_data=f"more_{next_page}"),
        InlineKeyboardButton("❌ إلغاء", callback_data="cancel"),
    ])
    return InlineKeyboardMarkup(keyboard)


def _caption_title(audio_path: str) -> str:
    """Strip the datetime prefix and .mp3 suffix from a downloaded filename."""
    audio_filename = os.path.basename(audio_path)
    if "-" in audio_filename:
        title_only = "-".join(audio_filename.split("-")[1:])
        if title_only.endswith(".mp3"):
            title_only = title_only[:-4]
        return title_only
    return audio_filename


async def search_youtube(query: str, page: int = 1) -> list:
    """Search YouTube using yt-dlp without API."""
    # Use more direct search approach
    search_count = 5
    search_query = f"ytsearch{search_count}:{query}"
    logger.debug(f"Original query = '{query}'")
    logger.debug(f"Formatted query = '{search_query}'")

    ydl_opts = {
        'quiet': True,
        'extract_flat': True,
        'playlistend': search_count,
        'default_search': 'ytsearch',
    }

    try:
        # Add debug logging
        logger.debug(f"Search query = '{search_query}'")
        logger.debug(f"Page = {page}, Count = {search_count}")

        def _extract():
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                return ydl.extract_info(search_query, download=False)

        result = await asyncio.to_thread(_extract)
        logger.debug(f"Result type = {type(result)}")

        if isinstance(result, list):
            logger.debug(f"Got list with {len(result)} items")
        elif result and 'entries' in result:
            logger.debug(f"Got playlist with {len(result['entries'])} entries")
        else:
            logger.debug(f"Got unexpected result: {result}")

        # Handle different result formats
        entries = []
        if isinstance(result, list):
            # Direct list of videos
            for entry in result[:5]:
                if entry and entry.get('url'):
                    entries.append(_entry_to_dict(entry))
        elif result and 'entries' in result:
            # Playlist format with entries
            for entry in result['entries'][:5]:
                if entry and entry.get('url'):
                    entries.append(_entry_to_dict(entry))

        return entries

    except Exception as e:
        logger.error(f"Error searching YouTube for '{query}': {e}")
        return []

def _download_audio_sync(url: str) -> str:
    """Blocking yt-dlp download; run via asyncio.to_thread."""
    # Create Downloads directory if it doesn't exist
    downloads_dir = os.path.join(os.path.dirname(__file__), 'Downloads')
    os.makedirs(downloads_dir, exist_ok=True)

    # Get video info first to get the title
    with yt_dlp.YoutubeDL({'quiet': True}) as ydl:
        info = ydl.extract_info(url, download=False)
        title = info['title']

        # Clean filename (remove invalid characters)
        safe_title = "".join(c for c in title if c.isalnum() or c in (' ', '-', '_', '.')).rstrip()

        # Add datetime prefix for uniqueness
        now = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"{now}-{safe_title}.mp3"
        filepath = os.path.join(downloads_dir, filename)

    # Update yt-dlp options
    YDL_OPTS['outtmpl'] = filepath.replace('.mp3', '.%(ext)s')

    try:
        with yt_dlp.YoutubeDL(YDL_OPTS) as ydl:
            info = ydl.extract_info(url, download=True)

            # Find the downloaded file (might have different extension before conversion)
            mp3_file = filepath
            if not os.path.exists(mp3_file):
                # Look for any file that starts with our filename pattern
                base_name = filepath.replace('.mp3', '')
                for file in Path(downloads_dir).glob(f"{os.path.basename(base_name)}*"):
                    if file.suffix == '.mp3':
                        return str(file)

            return mp3_file

    except Exception as e:
        logger.error(f"Error downloading {url}: {e}")
        raise Exception(f"خطأ في التحميل: {str(e)}")


async def download_audio(url: str) -> str:
    """Download audio without blocking the event loop / polling."""
    return await asyncio.to_thread(_download_audio_sync, url)

async def _run_search(update: Update, context: ContextTypes.DEFAULT_TYPE, query: str) -> None:
    """Search for a song and show the results keyboard in the same chat."""
    search_msg = await update.message.reply_text(f"🔍 جاري البحث عن: {query}...")

    try:
        results = await search_youtube(query)

        if not results:
            await search_msg.edit_text("❌ لم يتم العثور على نتائج.")
            return

        reply_markup = _results_keyboard(results, next_page=2)

        # Store search context (chat_data lets anyone in a group page through)
        context.user_data['current_query'] = query
        context.user_data['current_page'] = 1
        context.chat_data['current_query'] = query

        await search_msg.edit_text(f"✨ اختر الأغنية المطلوبة:\n\n🎵 نتائج البحث عن: {query}", reply_markup=reply_markup)

    except Exception as e:
        await search_msg.edit_text(f"❌ حدث خطأ في البحث: {str(e)}")
        logger.error(f"Error in search: {e}")


async def handle_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /search command."""
    if not context.args:
        await update.message.reply_text("🔍 استخدم: /search <اسم الأغنية>")
        return

    await _run_search(update, context, " ".join(context.args))


def _extract_mention_query(message, bot_username: str, bot_id: int):
    """Return the text after mentioning the bot, or None if not mentioned."""
    text = message.text or ""
    for entity in message.entities or []:
        if entity.type == "mention":
            mention = text[entity.offset:entity.offset + entity.length]
            if bot_username and mention.lower() == f"@{bot_username}".lower():
                return (text[:entity.offset] + text[entity.offset + entity.length:]).strip()
        elif entity.type == "text_mention" and entity.user and entity.user.id == bot_id:
            return (text[:entity.offset] + text[entity.offset + entity.length:]).strip()
    if bot_username:
        match = re.search(rf"@{re.escape(bot_username)}\b", text, re.IGNORECASE)
        if match:
            return (text[:match.start()] + text[match.end():]).strip()
    return None

async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle inline keyboard callbacks."""
    query = update.callback_query
    await query.answer()

    data = query.data

    if data == "cancel":
        await query.edit_message_text("❌ تم إلغاء البحث.")
        return

    if data.startswith("more_"):
        page_num = int(data[5:])  # Remove "more_" prefix
        query_text = context.user_data.get('current_query') or context.chat_data.get('current_query', '')

        try:
            results = await search_youtube(query_text, page_num)

            if not results:
                await query.edit_message_text("❌ لا توجد نتائج إضافية.")
                return

            reply_markup = _results_keyboard(results, next_page=page_num + 1)

            await query.edit_message_text(f"✨ اختر الأغنية المطلوبة:\n\n🎵 نتائج إضافية عن: {query_text}", reply_markup=reply_markup)

        except Exception as e:
            await query.edit_message_text(f"❌ خطأ في تحميل المزيد: {str(e)}")
        return

    if data.startswith("play_"):
        video_id = data[5:]  # Remove "play_" prefix
        video_url = f"https://www.youtube.com/watch?v={video_id}"

        # Send initial message
        processing_msg = await query.edit_message_text("🎵 جاري التحميل... ⏳")

        try:
            # Download the audio
            audio_path = await download_audio(video_url)

            title_only = _caption_title(audio_path)

            # Send the audio file
            await query.message.reply_audio(
                audio=open(audio_path, 'rb'),
                caption=f"✅ {title_only}"
            )

            # Delete the audio file after sending
            try:
                if os.path.exists(audio_path):
                    os.unlink(audio_path)
                    logger.info(f"Deleted file: {audio_path}")
            except Exception as e:
                logger.warning(f"Failed to delete file {audio_path}: {e}")

        except Exception as e:
            await query.edit_message_text(f"❌ حدث خطأ: {str(e)}")
            logger.error(f"Error in play callback: {e}")

async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle incoming messages."""
    message = update.message

    if not (message and message.text):
        if message:
            await message.reply_text("أرسل رابط يوتيوب أو ساوندكلاود فقط.")
        return

    text = message.text.strip()

    # In groups, only respond when the bot is mentioned: "@bot song name"
    if message.chat.type in ("group", "supergroup"):
        mention_query = _extract_mention_query(message, context.bot.username, context.bot.id)
        if mention_query is None:
            return
        if not mention_query:
            await message.reply_text(
                f"🔍 منشنّي واكتب اسم الأغنية، مثال: @{context.bot.username} اسم الأغنية"
            )
            return
        text = mention_query
        if not ('youtube.com' in text or 'youtu.be' in text or 'soundcloud.com' in text):
            await _run_search(update, context, text)
            return

    url = text

    # Private chat: plain text is a song search, a URL is a download.
    if not ('youtube.com' in url or 'youtu.be' in url or 'soundcloud.com' in url):
        await _run_search(update, context, text)
        return

    # Send initial message
    processing_msg = await message.reply_text("جاري التحميل... ⏳")

    try:
        # Download the audio
        audio_path = await download_audio(url)

        title_only = _caption_title(audio_path)

        # Send the audio file
        await update.message.reply_audio(
            audio=open(audio_path, 'rb'),
            caption=f"✅ {title_only}"
        )

        # Delete the processing message
        await processing_msg.delete()

        # Delete the audio file after sending
        try:
            if os.path.exists(audio_path):
                os.unlink(audio_path)
                logger.info(f"Deleted file: {audio_path}")
        except Exception as e:
            logger.warning(f"Failed to delete file {audio_path}: {e}")

    except Exception as e:
        await processing_msg.edit_text(f"❌ حدث خطأ: {str(e)}")
        logger.error(f"Error in handle_message: {e}")

async def _log_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Log every received update (type/chat only, no content).
    msg = update.effective_message
    chat_type = msg.chat.type if msg and msg.chat else "none"
    kind = "callback" if update.callback_query else ("text" if msg and msg.text else "other")
    logger.info("Update received: id=%s chat_type=%s kind=%s", update.update_id, chat_type, kind)


async def _on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception("Unhandled error while processing update: %s", context.error)


async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    # /start usage instructions.
    await update.message.reply_text(
        "🎵 أرسل اسم أغنية للبحث، أو رابط يوتيوب/ساوندكلاود للتحميل.\n"
        f"في المجموعات: @{context.bot.username} اسم الأغنية"
    )


async def _post_init(application: Application) -> None:
    me = await application.bot.get_me()
    logger.info("Polling as @%s (id=%s)", me.username, me.id)


def main() -> None:
    """Start the bot."""
    if not BOT_TOKEN:
        logger.error("BOT_TOKEN not found in .env file")
        return

    # Create the Application
    application = Application.builder().token(BOT_TOKEN).post_init(_post_init).build()

    # Add handlers
    application.add_handler(TypeHandler(Update, _log_update), group=-1)
    application.add_error_handler(_on_error)
    application.add_handler(CommandHandler("start", handle_start))
    application.add_handler(CommandHandler("search", handle_search))
    application.add_handler(CallbackQueryHandler(handle_callback))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    # Start the bot
    logger.info("Bot started...")
    application.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__ == '__main__':
    main()
