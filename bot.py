
import asyncio
from datetime import datetime, timezone
import json
import logging
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from typing import Optional

import cloudinary
import cloudinary.uploader
from flask import Flask, jsonify, render_template, request
import gspread
import yt_dlp

from dotenv import load_dotenv
from google.oauth2.service_account import Credentials
from waitress import serve

from telegram import Update
from telegram.error import Conflict
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ==========================================
# 1. CONFIGURATION
# ==========================================

BASE_DIR = Path(__file__).resolve().parent

DOWNLOAD_DIR = BASE_DIR / "downloads"
LOG_DIR = BASE_DIR / "logs"
ENV_PATH = BASE_DIR / ".env"

DOWNLOAD_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

load_dotenv(ENV_PATH)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()

CLOUDINARY_CLOUD_NAME = os.getenv("CLOUDINARY_CLOUD_NAME", "").strip()
CLOUDINARY_API_KEY = os.getenv("CLOUDINARY_API_KEY", "").strip()
CLOUDINARY_API_SECRET = os.getenv("CLOUDINARY_API_SECRET", "").strip()

GOOGLE_SHEET_ID = os.getenv("GOOGLE_SHEET_ID", "").strip()

GOOGLE_SERVICE_ACCOUNT_FILE = os.getenv(
    "GOOGLE_SERVICE_ACCOUNT_FILE",
    "google-service-account.json"
).strip()

GOOGLE_SERVICE_ACCOUNT_JSON = os.getenv(
    "GOOGLE_SERVICE_ACCOUNT_JSON",
    ""
).strip()

GOOGLE_WORKSHEET_NAME = os.getenv(
    "GOOGLE_WORKSHEET_NAME",
    "Posts"
).strip()

MAX_VIDEO_MB = int(os.getenv("MAX_VIDEO_MB", "100"))
MAX_VIDEO_BYTES = MAX_VIDEO_MB * 1024 * 1024

HOST = os.getenv("HOST", "0.0.0.0").strip() or "0.0.0.0"
PORT = int(os.getenv("PORT", "10000"))

EXPECTED_HEADERS = [
    "Caption",
    "Cloudinary URL",
    "About the Post",
    "Status"
]

URL_PATTERN = re.compile(r"https?://\S+", re.IGNORECASE)


# ==========================================
# 2. LOGGING
# ==========================================

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    handlers=[
        logging.FileHandler(
            LOG_DIR / "bot.log",
            encoding="utf-8"
        ),
        logging.StreamHandler()
    ]
)

logger = logging.getLogger("enrootone")


# ==========================================
# 3. CLOUDINARY CONFIGURATION
# ==========================================

def configure_cloudinary():

    cloudinary.config(
        cloud_name=CLOUDINARY_CLOUD_NAME,
        api_key=CLOUDINARY_API_KEY,
        api_secret=CLOUDINARY_API_SECRET,
        secure=True
    )


# ==========================================
# 4. GOOGLE SHEETS CONNECTION
# ==========================================

def load_google_credentials(scopes: list[str]) -> Credentials:

    if GOOGLE_SERVICE_ACCOUNT_JSON:
        try:
            info = json.loads(GOOGLE_SERVICE_ACCOUNT_JSON)
        except json.JSONDecodeError as exc:
            raise RuntimeError(
                "GOOGLE_SERVICE_ACCOUNT_JSON is not valid JSON."
            ) from exc

        return Credentials.from_service_account_info(
            info,
            scopes=scopes
        )

    credentials_path = BASE_DIR / GOOGLE_SERVICE_ACCOUNT_FILE

    if not credentials_path.exists():
        raise FileNotFoundError(
            f"Google service account JSON not found: {credentials_path}"
        )

    return Credentials.from_service_account_file(
        str(credentials_path),
        scopes=scopes
    )


def get_google_worksheet():

    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive"
    ]

    credentials = load_google_credentials(scopes)

    client = gspread.authorize(credentials)

    spreadsheet = client.open_by_key(GOOGLE_SHEET_ID)

    try:

        worksheet = spreadsheet.worksheet(
            GOOGLE_WORKSHEET_NAME
        )

    except gspread.WorksheetNotFound:

        worksheet = spreadsheet.add_worksheet(
            title=GOOGLE_WORKSHEET_NAME,
            rows=1000,
            cols=4
        )

    # Validate Google Sheet headers

    current_headers = worksheet.row_values(1)

    if not current_headers:

        worksheet.append_row(
            EXPECTED_HEADERS,
            value_input_option="RAW"
        )

        worksheet.freeze(rows=1)

    elif current_headers[:4] != EXPECTED_HEADERS:

        raise RuntimeError(
            "Google Sheet headers must be exactly:\n"
            "Caption | Cloudinary URL | About the Post | Status"
        )

    return worksheet


# ==========================================
# 5. SAVE RECORD TO GOOGLE SHEETS
# ==========================================

def append_google_sheet(
    caption: str,
    cloudinary_url: str,
    about: str
):

    worksheet = get_google_worksheet()

    worksheet.append_row(
        [
            caption,
            cloudinary_url,
            about,
            "Unread"
        ],
        value_input_option="RAW",
        insert_data_option="INSERT_ROWS"
    )

    logger.info("Record successfully added to Google Sheets.")


# ==========================================
# 6. TEXT VALIDATION
# ==========================================

def clean_url(text: str) -> Optional[str]:

    match = URL_PATTERN.search(text or "")

    if not match:
        return None

    return match.group(0).rstrip(".,);]}>\"'")


def usable_text(value: Optional[str]) -> bool:

    if not value:
        return False

    cleaned = re.sub(
        r"\s+",
        " ",
        str(value)
    ).strip()

    return bool(
        cleaned
        and cleaned.lower() not in {
            "n/a",
            "none",
            "null",
            "no description"
        }
    )


def make_about(
    caption: str,
    title: Optional[str] = None
) -> str:

    title = re.sub(
        r"\s+",
        " ",
        (title or "")
    ).strip()

    caption = re.sub(
        r"\s+",
        " ",
        caption
    ).strip()

    if title and title.lower() not in caption.lower():

        return f"{title}. {caption}"[:1500]

    return caption[:1500]


# ==========================================
# 7. EXTRACT SOCIAL MEDIA METADATA
# ==========================================

def extract_metadata(url: str) -> dict:

    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "noplaylist": True,
        "socket_timeout": 25
    }

    with yt_dlp.YoutubeDL(options) as ydl:

        return ydl.extract_info(
            url,
            download=False
        )


# ==========================================
# 8. DOWNLOAD VIDEO
# ==========================================

IGNORED_DOWNLOAD_SUFFIXES = {
    ".part",
    ".ytdl",
    ".tmp",
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".json",
    ".txt",
}


class YtdlpLogCollector:
    """Capture yt-dlp warnings and errors so silent aborts show a real reason."""

    def __init__(self):
        self.messages: list[str] = []

    def debug(self, msg: str):
        if msg.startswith("[download]") and "max-filesize" in msg.lower():
            self.messages.append(msg)
            logger.warning("yt-dlp: %s", msg)

    def info(self, msg: str):
        if "max-filesize" in msg.lower():
            self.messages.append(msg)
            logger.warning("yt-dlp: %s", msg)

    def warning(self, msg: str):
        self.messages.append(msg)
        logger.warning("yt-dlp warning: %s", msg)

    def error(self, msg: str):
        self.messages.append(msg)
        logger.error("yt-dlp error: %s", msg)


def download_url_video(
    url: str,
    destination: Path
) -> Path:

    ydl_logs = YtdlpLogCollector()

    # Prefer formats already under MAX_VIDEO_BYTES so max_filesize does not abort unnecessarily.
    format_selector = (
        f"best[ext=mp4][filesize<={MAX_VIDEO_BYTES}]/"
        f"best[ext=mp4][filesize_approx<={MAX_VIDEO_BYTES}]/"
        f"best[filesize<={MAX_VIDEO_BYTES}]/"
        f"best[filesize_approx<={MAX_VIDEO_BYTES}]/"
        "best[ext=mp4]/best"
    )

    options = {
        "outtmpl": str(
            destination / "%(id)s.%(ext)s"
        ),
        "format": format_selector,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": False,
        "noprogress": True,
        "retries": 2,
        "fragment_retries": 2,
        "socket_timeout": 30,
        "max_filesize": MAX_VIDEO_BYTES,
        "logger": ydl_logs,
    }

    with yt_dlp.YoutubeDL(options) as ydl:

        retcode = ydl.download([url])

    candidates = [
        p for p in destination.rglob("*")
        if p.is_file()
        and p.suffix.lower() not in IGNORED_DOWNLOAD_SUFFIXES
        and p.stat().st_size > 0
    ]

    if not candidates:

        details = " | ".join(ydl_logs.messages[-3:]).strip()
        if details:
            raise RuntimeError(
                f"yt-dlp did not produce a video file ({details})."
            )
        raise RuntimeError(
            "yt-dlp did not produce a video file "
            f"(exit={retcode}; post may be image-only, >{MAX_VIDEO_MB} MB, "
            "or require login/ffmpeg)."
        )

    return max(
        candidates,
        key=lambda p: p.stat().st_size
    )


# ==========================================
# 9. CLOUDINARY UPLOAD + GOOGLE SHEETS
# ==========================================

async def upload_and_record(
    local_path: Path,
    caption: str,
    about: str,
    status_message
):

    # Upload video to Cloudinary

    result = await asyncio.to_thread(
        cloudinary.uploader.upload,
        str(local_path),
        resource_type="video",
        folder="enrootone"
    )

    secure_url = result.get("secure_url")

    if not secure_url:

        raise RuntimeError(
            "Cloudinary did not return a secure URL."
        )

    # Save to online Google Sheets

    await asyncio.to_thread(
        append_google_sheet,
        caption,
        secure_url,
        about
    )

    await status_message.edit_text(
        "Completed successfully!\n\n"
        f"Cloudinary URL:\n{secure_url}\n\n"
        "Google Sheets updated successfully.\n"
        "Status: Unread"
    )


# ==========================================
# 10. PROCESS TELEGRAM FORWARDED VIDEO
# ==========================================

async def process_telegram_video(update: Update):

    message = update.effective_message

    caption = (
        message.caption or ""
    ).strip()

    # Validate BEFORE downloading

    if not usable_text(caption):

        await message.reply_text(
            "Rejected: No caption or description found.\n\n"
            "Video was NOT downloaded.\n"
            "Processing the next post."
        )

        logger.info(
            "Rejected Telegram video without caption."
        )

        return

    video = message.video

    if (
        video.file_size
        and video.file_size > MAX_VIDEO_BYTES
    ):

        await message.reply_text(
            f"Rejected: Video exceeds {MAX_VIDEO_MB} MB."
        )

        return

    status = await message.reply_text(
        "Caption found.\nDownloading video..."
    )

    with tempfile.TemporaryDirectory(
        dir=DOWNLOAD_DIR
    ) as temp_dir:

        local_path = Path(temp_dir) / "telegram_video"

        try:

            tg_file = await video.get_file()

            await tg_file.download_to_drive(
                custom_path=local_path
            )

            if (
                not local_path.exists()
                or local_path.stat().st_size == 0
            ):

                raise RuntimeError(
                    "Telegram download produced an empty file."
                )

            if local_path.stat().st_size > MAX_VIDEO_BYTES:

                raise RuntimeError(
                    f"Video exceeds {MAX_VIDEO_MB} MB."
                )

            await status.edit_text(
                "Video downloaded.\nUploading to Cloudinary..."
            )

            about = make_about(caption)

            await upload_and_record(
                local_path,
                caption,
                about,
                status
            )

            logger.info(
                "Telegram video processed successfully."
            )

        except Exception as exc:

            logger.exception(
                "Telegram video processing failed."
            )

            await status.edit_text(
                f"Processing failed:\n{str(exc)[:650]}\n\n"
                "You can send the next post."
            )


# ==========================================
# 11. PROCESS SOCIAL MEDIA URL
# ==========================================

async def process_social_url(
    update: Update,
    url: str
):

    message = update.effective_message

    status = await message.reply_text(
        "Checking post caption/description..."
    )

    with tempfile.TemporaryDirectory(
        dir=DOWNLOAD_DIR
    ) as temp_dir:

        try:

            # STEP 1: Metadata extraction only
            # No video download at this stage.

            info = await asyncio.to_thread(
                extract_metadata,
                url
            )

            description = (
                info.get("description") or ""
            ).strip()

            title = (
                info.get("title") or ""
            ).strip()

            # STEP 2: Reject if description unavailable

            if not usable_text(description):

                await status.edit_text(
                    "Rejected: No usable caption or description.\n\n"
                    "Video was NOT downloaded.\n"
                    "Send the next post."
                )

                logger.info(
                    "Rejected URL due to missing description."
                )

                return

            caption = description

            about = make_about(
                description,
                title
            )

            # STEP 3: Download only after validation

            await status.edit_text(
                "Description found.\nDownloading video..."
            )

            local_path = await asyncio.to_thread(
                download_url_video,
                url,
                Path(temp_dir)
            )

            if local_path.stat().st_size > MAX_VIDEO_BYTES:

                raise RuntimeError(
                    f"Video exceeds {MAX_VIDEO_MB} MB."
                )

            # STEP 4: Upload and save

            await status.edit_text(
                "Video downloaded.\nUploading to Cloudinary..."
            )

            await upload_and_record(
                local_path,
                caption,
                about,
                status
            )

            logger.info(
                "Social media video processed successfully."
            )

        except Exception as exc:

            logger.exception(
                "Social URL processing failed."
            )

            await status.edit_text(
                f"Could not process this post:\n"
                f"{str(exc)[:650]}\n\n"
                "No success row was added.\n"
                "Send the next post."
            )


# ==========================================
# 12. TELEGRAM COMMANDS
# ==========================================

async def start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    await update.effective_message.reply_text(
        "Welcome to EnrootOne Collector!\n\n"
        "Send a social media video URL or forward a "
        "Telegram video with a caption.\n\n"
        "Posts without a usable caption/description "
        "are rejected before downloading."
    )


async def help_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    await update.effective_message.reply_text(
        "EnrootOne Collector Help\n\n"

        "1. Send a social media video URL.\n"
        "2. Or forward a Telegram video with a caption.\n"
        "3. Bot checks caption/description first.\n"
        "4. Missing description = rejection.\n"
        "5. Accepted video is downloaded.\n"
        "6. Uploaded to Cloudinary.\n"
        "7. Saved to Google Sheets.\n\n"

        "Google Sheet columns:\n"
        "Caption | Cloudinary URL | About the Post | Status\n\n"
        "New successful records receive: Unread"
    )


# ==========================================
# 13. MESSAGE HANDLERS
# ==========================================

async def handle_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    text = update.effective_message.text or ""

    url = clean_url(text)

    if not url:

        await update.effective_message.reply_text(
            "No URL found.\n"
            "Send a supported social media post URL."
        )

        return

    await process_social_url(
        update,
        url
    )


async def handle_video(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):

    await process_telegram_video(update)


# ==========================================
# 14. ERROR HANDLER
# ==========================================

async def error_handler(
    update: object,
    context: ContextTypes.DEFAULT_TYPE
):

    if isinstance(context.error, Conflict):
        logger.warning(
            "Telegram 409 Conflict: another bot instance or previous deploy "
            "is polling with the same token. Make sure local start.bat is stopped."
        )
        return

    logger.error(
        "Unhandled Telegram error",
        exc_info=context.error
    )


# ==========================================
# 15. ON-DEMAND HTTP SERVER (/wake, /health)
# ==========================================

PROCESS_START_MONOTONIC = time.monotonic()


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


STATE_LOCK = threading.Lock()
BOT_STATE = {
    "status": "starting",
    "telegram_connected": False,
    "bot_username": None,
    "started_at": utc_now_iso(),
    "telegram_ready_at": None,
    "last_wake_at": None,
    "wake_count": 0,
    "last_error": None,
}


def update_bot_state(**updates):
    with STATE_LOCK:
        BOT_STATE.update(updates)


def get_bot_state_snapshot() -> dict:
    with STATE_LOCK:
        snapshot = dict(BOT_STATE)
    snapshot["uptime_seconds"] = round(
        time.monotonic() - PROCESS_START_MONOTONIC,
        2
    )
    return snapshot


def record_wake_ping() -> dict:
    with STATE_LOCK:
        BOT_STATE["last_wake_at"] = utc_now_iso()
        BOT_STATE["wake_count"] += 1
        snapshot = dict(BOT_STATE)
    snapshot["uptime_seconds"] = round(
        time.monotonic() - PROCESS_START_MONOTONIC,
        2
    )
    return snapshot


def create_web_app() -> Flask:
    web_app = Flask(
        __name__,
        template_folder=str(BASE_DIR / "templates"),
    )

    @web_app.get("/")
    def index():
        snapshot = get_bot_state_snapshot()
        http_code = (
            200
            if snapshot["status"] in {"starting", "running"}
            else 503
        )
        wants_json = (
            request.args.get("format") == "json"
            or (
                request.accept_mimetypes.best == "application/json"
                and not request.accept_mimetypes.accept_html
            )
        )
        if wants_json:
            return jsonify({
                "service": "EnrootOne Telegram Bot",
                "endpoints": {
                    "wake": "/wake",
                    "health": "/health",
                },
                **snapshot,
            }), http_code
        return render_template("index.html", initial_state=snapshot), http_code

    @web_app.route("/wake", methods=["GET", "POST"])
    def wake():
        snapshot = record_wake_ping()
        status = snapshot["status"]
        logger.info(
            "Received /wake request (status=%s, wake_count=%s).",
            status,
            snapshot["wake_count"],
        )

        if status == "running":
            return jsonify({
                "ok": True,
                "message": "EnrootOne bot is awake and polling Telegram.",
                **snapshot,
            }), 200

        if status == "starting":
            return jsonify({
                "ok": True,
                "message": "EnrootOne bot is starting and connecting to Telegram.",
                **snapshot,
            }), 202

        return jsonify({
            "ok": False,
            "message": "EnrootOne bot is not running.",
            **snapshot,
        }), 503

    @web_app.get("/health")
    def health():
        snapshot = get_bot_state_snapshot()
        is_running = (
            snapshot["status"] == "running"
            and snapshot["telegram_connected"]
        )
        return jsonify({
            "ok": is_running,
            **snapshot,
        }), 200 if is_running else 503

    return web_app


def start_http_server() -> threading.Thread:
    web_app = create_web_app()

    def run_server():
        logger.info(
            "Starting HTTP wake/health server on %s:%s",
            HOST,
            PORT,
        )
        serve(
            web_app,
            host=HOST,
            port=PORT,
            threads=4,
        )

    thread = threading.Thread(
        target=run_server,
        name="http-server",
        daemon=True,
    )
    thread.start()
    return thread


async def on_bot_ready(application: Application):
    me = await application.bot.get_me()
    bot_username = f"@{me.username}" if me.username else None
    update_bot_state(
        status="running",
        telegram_connected=True,
        bot_username=bot_username,
        telegram_ready_at=utc_now_iso(),
        last_error=None,
    )
    logger.info(
        "EnrootOne Telegram bot connected as %s and polling.",
        bot_username or me.id,
    )


# ==========================================
# 16. MAIN APPLICATION
# ==========================================

def main():

    required = {
        "TELEGRAM_BOT_TOKEN": TELEGRAM_BOT_TOKEN,
        "CLOUDINARY_CLOUD_NAME": CLOUDINARY_CLOUD_NAME,
        "CLOUDINARY_API_KEY": CLOUDINARY_API_KEY,
        "CLOUDINARY_API_SECRET": CLOUDINARY_API_SECRET,
        "GOOGLE_SHEET_ID": GOOGLE_SHEET_ID
    }

    missing = [
        key
        for key, value in required.items()
        if not value
    ]

    if missing:

        raise RuntimeError(
            "Missing .env settings: "
            + ", ".join(missing)
        )

    if not GOOGLE_SERVICE_ACCOUNT_JSON:
        credentials_path = (
            BASE_DIR / GOOGLE_SERVICE_ACCOUNT_FILE
        )

        if not credentials_path.exists():

            raise FileNotFoundError(
                f"Missing {GOOGLE_SERVICE_ACCOUNT_FILE} "
                "and GOOGLE_SERVICE_ACCOUNT_JSON is not set."
            )

    configure_cloudinary()

    # Verify Google Sheets connection and headers

    get_google_worksheet()

    logger.info(
        "Google Sheets connection successful."
    )

    # Start HTTP server for Render /wake and /health endpoints

    start_http_server()

    # Create Telegram application

    app = (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .concurrent_updates(False)
        .post_init(on_bot_ready)
        .build()
    )

    app.add_handler(
        CommandHandler("start", start)
    )

    app.add_handler(
        CommandHandler("help", help_command)
    )

    app.add_handler(
        MessageHandler(
            filters.VIDEO,
            handle_video
        )
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_text
        )
    )

    app.add_error_handler(error_handler)

    logger.info(
        "EnrootOne Telegram bot is starting polling..."
    )

    try:
        app.run_polling()
    except Exception as exc:
        update_bot_state(
            status="error",
            telegram_connected=False,
            last_error=str(exc),
        )
        raise
    finally:
        with STATE_LOCK:
            if BOT_STATE["status"] != "error":
                BOT_STATE["status"] = "stopped"
                BOT_STATE["telegram_connected"] = False


# ==========================================
# 17. APPLICATION ENTRY POINT
# ==========================================

if __name__ == "__main__":
    main()
