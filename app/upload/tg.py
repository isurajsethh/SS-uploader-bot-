import asyncio
from collections.abc import Callable
from pathlib import Path
import re
import time
from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from pyrogram import Client
from pyrogram.errors import FloodWait
from app.models import Asset, AssetType
from app.utils.log import get_logger

BOT_API_LIMIT_BYTES = 49 * 1024 * 1024  # 49 MB safe threshold
UploadProgressCallback = Callable[[Asset, int, int, float, float | None], None]
YT_ID_RE = re.compile(r"(?:youtu\.be/|v=|/embed/|/shorts/)([A-Za-z0-9_-]{11})")


def extract_youtube_id(url: str) -> str | None:
    match = YT_ID_RE.search((url or "").strip())
    return match.group(1) if match else None


def build_youtube_thumbnails(url: str) -> list[str]:
    vid = extract_youtube_id(url)
    if not vid:
        return []
    return [
        f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
        f"https://img.youtube.com/vi/{vid}/0.jpg",
    ]


class TelegramUploader:
    """Hybrid uploader: <50MB via Aiogram Bot API, >=50MB via Pyrogram MTProto."""

    def __init__(
        self,
        bot: Bot,
        api_id: int,
        api_hash: str,
        session_string: str,
    ) -> None:
        self.bot = bot
        self.api_id = api_id
        self.api_hash = api_hash
        self.session_string = (session_string or "").strip()
        self._pyro: Client | None = None
        self._log = get_logger("ss_uploader.upload")

    async def start(self) -> None:
        if self.session_string and self.api_id and self.api_hash:
            self._pyro = Client(
                name="ss_uploader_session",
                api_id=self.api_id,
                api_hash=self.api_hash,
                session_string=self.session_string,
                in_memory=True,
                no_updates=True,
            )
            await self._pyro.start()
            self._log.info("Pyrogram MTProto client started for >=50MB uploads")

    async def stop(self) -> None:
        if self._pyro is not None:
            try:
                await self._pyro.stop()
            except Exception:
                pass
            self._pyro = None

    async def upload_youtube_card(
        self,
        asset: Asset,
        channel_id: int,
        footer: str,
        progress_cb: UploadProgressCallback | None = None,
    ) -> int:
        caption = asset.format_caption(footer=footer, max_len=1024)
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="▶️ Play", url=asset.url.strip())]
            ]
        )
        thumb_urls = build_youtube_thumbnails(asset.url)
        candidates = thumb_urls or [asset.url.strip()]

        if progress_cb:
            progress_cb(asset, 0, 100 * 1024, 0.0, None)

        last_err: Exception | None = None
        for photo_url in candidates:
            while True:
                try:
                    msg = await self.bot.send_photo(
                        chat_id=channel_id,
                        photo=photo_url,
                        caption=caption,
                        reply_markup=keyboard,
                    )
                    if progress_cb:
                        progress_cb(asset, 100 * 1024, 100 * 1024, 100 * 1024, 0.0)
                    return msg.message_id
                except TelegramRetryAfter as exc:
                    self._log.warning(f"Bot API FloodWait on YT card: sleeping {exc.retry_after}s")
                    await asyncio.sleep(float(exc.retry_after) + 1.0)
                except Exception as exc:
                    last_err = exc
                    break

        raise RuntimeError(f"Failed to send YouTube thumbnail card: {last_err}")

    async def upload_asset(
        self,
        asset: Asset,
        file_path: Path,
        channel_id: int,
        footer: str,
        progress_cb: UploadProgressCallback | None = None,
    ) -> int:
        if not file_path.exists():
            raise FileNotFoundError(f"File missing for upload: {file_path}")

        size_bytes = file_path.stat().st_size
        caption = asset.format_caption(footer=footer, max_len=1024)
        is_video = asset.type == AssetType.HLS.value and file_path.suffix.lower() == ".mp4"

        if size_bytes >= BOT_API_LIMIT_BYTES:
            if self._pyro is None:
                raise RuntimeError(
                    f"File is {size_bytes / (1024*1024):.1f} MB (>=50MB) but PYROGRAM_SESSION_STRING is not configured"
                )
            return await self._upload_via_pyrogram(asset, file_path, channel_id, caption, is_video, progress_cb)

        return await self._upload_via_bot_api(asset, file_path, channel_id, caption, is_video, size_bytes, progress_cb)

    async def _upload_via_bot_api(
        self,
        asset: Asset,
        file_path: Path,
        channel_id: int,
        caption: str,
        is_video: bool,
        size_bytes: int,
        progress_cb: UploadProgressCallback | None,
    ) -> int:
        start = time.monotonic()
        if progress_cb:
            progress_cb(asset, 0, size_bytes, 0.0, None)

        while True:
            try:
                inp = FSInputFile(str(file_path), filename=file_path.name)
                if is_video:
                    msg = await self.bot.send_video(
                        chat_id=channel_id,
                        video=inp,
                        caption=caption,
                        supports_streaming=True,
                    )
                else:
                    msg = await self.bot.send_document(
                        chat_id=channel_id,
                        document=inp,
                        caption=caption,
                    )
                if progress_cb:
                    elapsed = max(0.1, time.monotonic() - start)
                    progress_cb(asset, size_bytes, size_bytes, size_bytes / elapsed, 0.0)
                return msg.message_id
            except TelegramRetryAfter as exc:
                self._log.warning(f"Bot API FloodWait: sleeping {exc.retry_after}s")
                await asyncio.sleep(float(exc.retry_after) + 1.0)

    async def _upload_via_pyrogram(
        self,
        asset: Asset,
        file_path: Path,
        channel_id: int,
        caption: str,
        is_video: bool,
        progress_cb: UploadProgressCallback | None,
    ) -> int:
        assert self._pyro is not None
        start = time.monotonic()
        last_emit = 0.0

        def _pyro_prog(current: int, total: int) -> None:
            nonlocal last_emit
            if not progress_cb:
                return
            now = time.monotonic()
            if now - last_emit >= 1.5 or current >= total:
                last_emit = now
                elapsed = max(0.1, now - start)
                speed = current / elapsed
                eta = ((total - current) / speed) if (total > current and speed > 0) else 0.0
                progress_cb(asset, current, total, speed, eta)

        while True:
            try:
                if is_video:
                    msg = await self._pyro.send_video(
                        chat_id=channel_id,
                        video=str(file_path),
                        caption=caption,
                        supports_streaming=True,
                        progress=_pyro_prog,
                    )
                else:
                    msg = await self._pyro.send_document(
                        chat_id=channel_id,
                        document=str(file_path),
                        caption=caption,
                        progress=_pyro_prog,
                    )
                return int(msg.id)
            except FloodWait as exc:
                self._log.warning(f"Pyrogram FloodWait: sleeping {exc.value}s")
                await asyncio.sleep(float(exc.value) + 1.0)
