import asyncio
from dataclasses import dataclass, field
from pathlib import Path
import shutil
from aiogram import Bot
from app.config import Settings
from app.db import Database
from app.download.base import DownloadProgress, L1OnlyDrmError, TokenExpiredError
from app.download.hls import download_hls
from app.download.image import download_image
from app.download.pdf import download_pdf
from app.models import Asset, AssetState, AssetType
from app.upload.tg import TelegramUploader
from app.utils.log import get_logger
from app.utils.retry import compute_backoff
from app.utils.sanitize import format_bytes, format_eta, render_progress_bar


@dataclass
class LiveStatusState:
    active_chat_id: int | None = None
    status_message_id: int | None = None
    dl_title: str = "Idle"
    dl_done_bytes: int = 0
    dl_total_bytes: int = 0
    dl_speed: float = 0.0
    dl_eta: float | None = None

    up_title: str = "Idle"
    up_done_bytes: int = 0
    up_total_bytes: int = 0
    up_speed: float = 0.0
    up_eta: float | None = None

    last_rendered_text: str = field(default="", repr=False)


class PipelineManager:
    """Resumable, zero-storage download->upload pipeline with live status updates."""

    def __init__(self, settings: Settings, db: Database, bot: Bot, uploader: TelegramUploader) -> None:
        self.settings = settings
        self.db = db
        self.bot = bot
        self.uploader = uploader
        self.live = LiveStatusState()
        self._dl_queue: asyncio.Queue[Asset] = asyncio.Queue()
        self._up_queue: asyncio.Queue[tuple[Asset, Path | None]] = asyncio.Queue()
        self._enqueued_ids: set[str] = set()
        self._running = False
        self._tasks: list[asyncio.Task[None]] = []
        self._log = get_logger("ss_uploader.pipeline")

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._tasks = [
            asyncio.create_task(self._feeder_loop(), name="feeder"),
            *[
                asyncio.create_task(self._download_worker(i), name=f"dl-worker-{i}")
                for i in range(self.settings.download_workers)
            ],
            asyncio.create_task(self._upload_worker(), name="upload-worker"),
            asyncio.create_task(self._status_updater_loop(), name="status-updater"),
        ]
        self._log.info("Pipeline workers started")

    async def stop(self) -> None:
        self._running = False
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()

    def attach_live_message(self, chat_id: int, message_id: int) -> None:
        self.live.active_chat_id = chat_id
        self.live.status_message_id = message_id
        self.live.last_rendered_text = ""

    def clear_runtime_queues(self) -> None:
        while not self._dl_queue.empty():
            try:
                self._dl_queue.get_nowait()
                self._dl_queue.task_done()
            except Exception:
                break
        while not self._up_queue.empty():
            try:
                _, p = self._up_queue.get_nowait()
                if p is not None:
                    p.unlink(missing_ok=True)
                self._up_queue.task_done()
            except Exception:
                break
        self._enqueued_ids.clear()

    def _has_enough_disk(self) -> bool:
        usage = shutil.disk_usage(self.settings.download_dir)
        free_mb = usage.free / (1024 * 1024)
        return free_mb >= self.settings.min_free_disk_mb

    async def _is_paused(self) -> bool:
        val = await self.db.get_setting("is_paused", "0")
        return val == "1"

    async def _feeder_loop(self) -> None:
        while self._running:
            try:
                if await self._is_paused():
                    await asyncio.sleep(2.0)
                    continue

                channel_raw = await self.db.get_setting("target_channel_id")
                if not channel_raw:
                    await asyncio.sleep(3.0)
                    continue

                if self._dl_queue.qsize() < self.settings.download_workers * 2:
                    pending = await self.db.fetch_pending_assets(limit=20)
                    for item in pending:
                        if item.id not in self._enqueued_ids:
                            self._enqueued_ids.add(item.id)
                            await self._dl_queue.put(item)
                await asyncio.sleep(2.0)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                self._log.error(f"Feeder loop error: {exc}")
                await asyncio.sleep(3.0)

    def _on_dl_progress(self, prog: DownloadProgress) -> None:
        self.live.dl_title = f"{prog.asset.seq_no:03d}_{prog.asset.title}"
        self.live.dl_done_bytes = prog.downloaded_bytes
        self.live.dl_total_bytes = prog.total_bytes
        self.live.dl_speed = prog.speed_bps
        self.live.dl_eta = prog.eta_seconds

    def _on_up_progress(self, asset: Asset, done: int, total: int, speed: float, eta: float | None) -> None:
        self.live.up_title = f"#{asset.seq_no:03d} • {asset.title}"
        self.live.up_done_bytes = done
        self.live.up_total_bytes = total
        self.live.up_speed = speed
        self.live.up_eta = eta

    async def _download_worker(self, worker_idx: int) -> None:
        while self._running:
            asset: Asset | None = None
            try:
                asset = await self._dl_queue.get()
                while await self._is_paused():
                    await asyncio.sleep(2.0)

                if asset.type == AssetType.YOUTUBE.value:
                    self.live.dl_title = f"{asset.seq_no:03d}_{asset.title} (YT Thumbnail)"
                    self.live.dl_done_bytes = 0
                    self.live.dl_total_bytes = 0
                    self.live.dl_speed = 0.0
                    self.live.dl_eta = 0.0
                    await self._up_queue.put((asset, None))
                    continue

                while not self._has_enough_disk():
                    self._log.warning("Low free disk on Render; waiting for upload cleanup")
                    await asyncio.sleep(3.0)

                await self.db.update_asset(asset.id, state=AssetState.DOWNLOADING.value)
                self.live.dl_title = f"{asset.seq_no:03d}_{asset.title}"
                self.live.dl_done_bytes = 0
                self.live.dl_total_bytes = 0
                self.live.dl_speed = 0.0
                self.live.dl_eta = None

                file_path = await self._dispatch_download(asset)
                await self.db.update_asset(
                    asset.id,
                    state=AssetState.DOWNLOADED.value,
                    file_path=str(file_path),
                    error=None,
                )
                await self._up_queue.put((asset, file_path))

            except asyncio.CancelledError:
                break
            except TokenExpiredError as exc:
                if asset:
                    await self.db.update_asset(
                        asset.id,
                        state=AssetState.TOKEN_EXPIRED.value,
                        error=str(exc)[:300],
                    )
                    self._enqueued_ids.discard(asset.id)
            except L1OnlyDrmError as exc:
                if asset:
                    await self.db.update_asset(
                        asset.id,
                        state=AssetState.FAILED.value,
                        attempts=3,
                        error=f"L1_DRM_ONLY: {exc}"[:300],
                    )
                    self._enqueued_ids.discard(asset.id)
            except Exception as exc:
                if asset:
                    new_attempts = asset.attempts + 1
                    asset.attempts = new_attempts
                    if new_attempts >= 3:
                        await self.db.update_asset(
                            asset.id,
                            state=AssetState.FAILED.value,
                            attempts=new_attempts,
                            error=str(exc)[:300],
                        )
                        self._enqueued_ids.discard(asset.id)
                    else:
                        await self.db.update_asset(
                            asset.id,
                            state=AssetState.PENDING.value,
                            attempts=new_attempts,
                            error=str(exc)[:300],
                        )
                        await asyncio.sleep(compute_backoff(new_attempts))
                        await self._dl_queue.put(asset)
            finally:
                if asset is not None:
                    self._dl_queue.task_done()

    async def _dispatch_download(self, asset: Asset) -> Path:
        if asset.type == AssetType.HLS.value:
            return await download_hls(
                asset,
                self.settings.download_dir,
                self.settings.wvd_path,
                timeout=self.settings.http_timeout_seconds,
                progress_cb=self._on_dl_progress,
            )
        if asset.type == AssetType.PDF.value:
            return await download_pdf(
                asset,
                self.settings.download_dir,
                timeout=self.settings.http_timeout_seconds,
                progress_cb=self._on_dl_progress,
            )
        if asset.type == AssetType.IMAGE.value:
            return await download_image(
                asset,
                self.settings.download_dir,
                timeout=self.settings.http_timeout_seconds,
                progress_cb=self._on_dl_progress,
            )
        raise ValueError(f"Unsupported asset type: {asset.type}")

    async def _upload_worker(self) -> None:
        while self._running:
            asset: Asset | None = None
            file_path: Path | None = None
            try:
                asset, file_path = await self._up_queue.get()
                while await self._is_paused():
                    await asyncio.sleep(2.0)

                channel_raw = await self.db.get_setting("target_channel_id")
                if not channel_raw:
                    await self.db.update_asset(asset.id, state=AssetState.PENDING.value)
                    self._enqueued_ids.discard(asset.id)
                    continue

                channel_id = int(channel_raw)
                footer = await self.db.get_setting("footer", self.settings.default_footer) or self.settings.default_footer

                await self.db.update_asset(asset.id, state=AssetState.UPLOADING.value)
                if asset.type == AssetType.YOUTUBE.value and file_path is None:
                    msg_id = await self.uploader.upload_youtube_card(
                        asset=asset,
                        channel_id=channel_id,
                        footer=footer,
                        progress_cb=self._on_up_progress,
                    )
                else:
                    assert file_path is not None
                    msg_id = await self.uploader.upload_asset(
                        asset=asset,
                        file_path=file_path,
                        channel_id=channel_id,
                        footer=footer,
                        progress_cb=self._on_up_progress,
                    )
                await self.db.update_asset(
                    asset.id,
                    state=AssetState.DONE.value,
                    tg_msg_id=msg_id,
                    file_path=None,
                    error=None,
                )
            except asyncio.CancelledError:
                break
            except Exception as exc:
                if asset:
                    new_attempts = asset.attempts + 1
                    state = AssetState.FAILED.value if new_attempts >= 3 else AssetState.PENDING.value
                    await self.db.update_asset(
                        asset.id,
                        state=state,
                        attempts=new_attempts,
                        file_path=None,
                        error=f"Upload error: {exc}"[:300],
                    )
            finally:
                if file_path is not None:
                    try:
                        file_path.unlink(missing_ok=True)
                    except Exception:
                        pass
                if asset is not None:
                    self._enqueued_ids.discard(asset.id)
                    self._up_queue.task_done()

    async def render_live_status_text(self) -> str:
        counts = await self.db.get_counts()
        target = await self.db.get_setting("target_channel_id") or "Not Set"
        paused = await self.db.get_setting("is_paused", "0") == "1"

        dl_tot = self.live.dl_total_bytes
        dl_done = self.live.dl_done_bytes
        dl_pct = (dl_done / dl_tot * 100.0) if dl_tot > 0 else (100.0 if dl_done > 0 else 0.0)
        dl_rem = max(0, dl_tot - dl_done) if dl_tot > 0 else 0
        dl_rem_pct = max(0.0, 100.0 - dl_pct) if dl_tot > 0 else 0.0

        up_tot = self.live.up_total_bytes
        up_done = self.live.up_done_bytes
        up_pct = (up_done / up_tot * 100.0) if up_tot > 0 else 0.0
        up_rem = max(0, up_tot - up_done) if up_tot > 0 else 0
        up_rem_pct = max(0.0, 100.0 - up_pct) if up_tot > 0 else 0.0

        remaining_q = counts["pending"] + counts["downloading"] + counts["downloaded"] + counts["uploading"]
        state_badge = "⏸️ PAUSED" if paused else "🟢 LIVE"

        return (
            f"📥 Downloading ka live status ({state_badge})\n"
            f"• Abhi chal raha hai: {self.live.dl_title}\n"
            f"• Hua: {dl_pct:.0f}% [{render_progress_bar(dl_pct)}] ({format_bytes(dl_done)} / {format_bytes(dl_tot)})\n"
            f"• Baaki hai: {format_bytes(dl_rem)} ({dl_rem_pct:.0f}%) | Speed: {format_bytes(self.live.dl_speed)}/s | Samay lagega: {format_eta(self.live.dl_eta)}\n"
            f"• Hua: {counts['done']} | Skip kiya: {counts['skipped']} | Baaki queue: {remaining_q}\n\n"
            f"📤 Uploading ka live status\n"
            f"• Abhi chal raha hai: {self.live.up_title}\n"
            f"• Hua: {up_pct:.0f}% [{render_progress_bar(up_pct)}] ({format_bytes(up_done)} / {format_bytes(up_tot)})\n"
            f"• Baaki hai: {format_bytes(up_rem)} ({up_rem_pct:.0f}%) | Speed: {format_bytes(self.live.up_speed)}/s | Samay lagega: {format_eta(self.live.up_eta)}\n"
            f"• Upload hua: {counts['done']} | Skip hua: {counts['skipped']} | Target: {target}\n\n"
            f"Developed by :- @Sanskari_DM_Bot"
        )

    async def _status_updater_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(4.0)
                if not self.live.active_chat_id or not self.live.status_message_id:
                    continue
                counts = await self.db.get_counts()
                active = counts["pending"] + counts["downloading"] + counts["downloaded"] + counts["uploading"]
                if active == 0 and counts["total"] == 0:
                    continue
                text = await self.render_live_status_text()
                if text != self.live.last_rendered_text:
                    self.live.last_rendered_text = text
                    await self.bot.edit_message_text(
                        chat_id=self.live.active_chat_id,
                        message_id=self.live.status_message_id,
                        text=text,
                    )
            except asyncio.CancelledError:
                break
            except Exception:
                pass
