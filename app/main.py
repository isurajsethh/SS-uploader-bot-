import asyncio
import contextlib
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)
from app.config import Settings, get_settings
from app.db import Database
from app.jobs.pipeline import PipelineManager
from app.jobs.report import build_report_text
from app.models import AssetState, AssetType
from app.parser.classify import classify_asset
from app.parser.dedupe import assign_dedupe_key
from app.parser.extract import extract_assets_from_text
from app.upload.tg import TelegramUploader
from app.utils.log import get_logger, setup_logging

router = Router()
AWAITING_INPUT: dict[int, str] = {}


def build_home_keyboard(is_paused: bool) -> InlineKeyboardMarkup:
    toggle_label = "▶️ Resume Upload" if is_paused else "⏸️ Pause Upload"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=toggle_label, callback_data="act:toggle_pause"),
                InlineKeyboardButton(text="📊 Live Status", callback_data="act:live_status"),
            ],
            [
                InlineKeyboardButton(text="🎯 Target Channel", callback_data="act:set_channel"),
                InlineKeyboardButton(text="✍️ Set Footer", callback_data="act:set_footer"),
            ],
            [
                InlineKeyboardButton(text="➕ Add Admin", callback_data="act:add_admin"),
                InlineKeyboardButton(text="➖ Remove Admin", callback_data="act:rem_admin"),
            ],
            [
                InlineKeyboardButton(text="🔁 Retry Failed", callback_data="act:retry"),
                InlineKeyboardButton(text="🗑️ Reset All", callback_data="act:reset_confirm"),
            ],
        ]
    )


async def build_home_text(db: Database, settings: Settings) -> str:
    counts = await db.get_counts()
    target = await db.get_setting("target_channel_id") or "❌ Not Set"
    footer = await db.get_setting("footer") or settings.default_footer
    paused = await db.get_setting("is_paused", "0") == "1"
    admins = await db.list_admins()
    return (
        f"🚀 **SS Uploader — Personal TXT Leech Bot**\n\n"
        f"• **Owner ID:** `{settings.owner_id}`\n"
        f"• **Admins:** `{len(admins)}`\n"
        f"• **Target Channel:** `{target}`\n"
        f"• **Footer:** `{footer}`\n"
        f"• **Mode:** {'⏸️ Paused' if paused else '🟢 Active (Auto Leech)'}\n"
        f"• **Queue:** Done `{counts['done']}` | Pending `{counts['pending']}` | Failed `{counts['failed']}` | Expired `{counts['token_expired']}`\n\n"
        f"Apni `.txt` file seedha yahan bhejein — turant download aur target channel mein upload start ho jayega.\n\n"
        f"Developed by :- @Sanskari_DM_Bot"
    )


async def _check_access(user_id: int | None, db: Database, settings: Settings) -> bool:
    if user_id is None:
        return False
    return await db.is_authorized(user_id, settings.owner_id)


async def ingest_txt_content(content: str, db: Database, log) -> tuple[int, int, int]:
    start_seq = (await db.get_max_seq()) + 1
    inserted = 0
    duplicates = 0
    unknown = 0
    for asset in extract_assets_from_text(content, start_seq=start_seq):
        classify_asset(asset)
        if asset.type == AssetType.UNKNOWN.value:
            asset.state = AssetState.SKIPPED.value
            unknown += 1
        assign_dedupe_key(asset)
        ok = await db.insert_asset_ignore(asset)
        if ok:
            inserted += 1
        else:
            duplicates += 1
    log.info(f"Ingested txt: inserted={inserted}, duplicates={duplicates}, unknown_skipped={unknown}")
    return inserted, duplicates, unknown


def register_handlers(settings: Settings, db: Database, pipeline: PipelineManager) -> None:
    log = get_logger("ss_uploader.bot")

    @router.message(Command("start"))
    async def cmd_start(message: Message) -> None:
        if not await _check_access(message.from_user.id if message.from_user else None, db, settings):
            return
        AWAITING_INPUT.pop(message.from_user.id, None)  # type: ignore[union-attr]
        paused = await db.get_setting("is_paused", "0") == "1"
        await message.answer(
            await build_home_text(db, settings),
            reply_markup=build_home_keyboard(paused),
            parse_mode="Markdown",
        )

    @router.message(Command("setchannel"))
    async def cmd_setchannel(message: Message) -> None:
        if not await _check_access(message.from_user.id if message.from_user else None, db, settings):
            return
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2:
            AWAITING_INPUT[message.from_user.id] = "set_channel"  # type: ignore[union-attr]
            await message.answer("Target Channel ID bhejein (jaise `-1001234567890`) ya channel se koi message forward karein:", parse_mode="Markdown")
            return
        raw = parts[1].strip()
        try:
            cid = int(raw)
        except ValueError:
            await message.answer("Invalid Channel ID. Example: `/setchannel -1001234567890`", parse_mode="Markdown")
            return
        await db.set_setting("target_channel_id", str(cid))
        await message.answer(f"✅ Target Channel set ho gaya: `{cid}`", parse_mode="Markdown")

    @router.message(Command("footer"))
    async def cmd_footer(message: Message) -> None:
        if not await _check_access(message.from_user.id if message.from_user else None, db, settings):
            return
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2:
            AWAITING_INPUT[message.from_user.id] = "set_footer"  # type: ignore[union-attr]
            await message.answer("Naya footer text bhejein (jaise `Extracted By: Mr.Sanskari` ya `Powered By: Mr.Sanskari`):", parse_mode="Markdown")
            return
        footer_txt = parts[1].strip()
        await db.set_setting("footer", footer_txt)
        await message.answer(f"✅ Footer update ho gaya:\n`{footer_txt}`", parse_mode="Markdown")

    @router.message(Command("pause"))
    async def cmd_pause(message: Message) -> None:
        if not await _check_access(message.from_user.id if message.from_user else None, db, settings):
            return
        await db.set_setting("is_paused", "1")
        await message.answer("⏸️ Downloading aur uploading pause kar di gayi hai. `/resume` se wapas chalu karein.", parse_mode="Markdown")

    @router.message(Command("resume"))
    async def cmd_resume(message: Message) -> None:
        if not await _check_access(message.from_user.id if message.from_user else None, db, settings):
            return
        await db.set_setting("is_paused", "0")
        status_msg = await message.answer(await pipeline.render_live_status_text())
        pipeline.attach_live_message(status_msg.chat.id, status_msg.message_id)

    @router.message(Command("status"))
    async def cmd_status(message: Message) -> None:
        if not await _check_access(message.from_user.id if message.from_user else None, db, settings):
            return
        status_msg = await message.answer(await pipeline.render_live_status_text())
        pipeline.attach_live_message(status_msg.chat.id, status_msg.message_id)

    @router.message(Command("report"))
    async def cmd_report(message: Message) -> None:
        if not await _check_access(message.from_user.id if message.from_user else None, db, settings):
            return
        await message.answer(await build_report_text(db), parse_mode="Markdown")

    @router.message(Command("retry"))
    async def cmd_retry(message: Message) -> None:
        if not await _check_access(message.from_user.id if message.from_user else None, db, settings):
            return
        count = await db.retry_failed()
        await message.answer(f"🔁 `{count}` failed/expired items wapas queue mein daal diye gaye hain.", parse_mode="Markdown")

    @router.message(Command("skip"))
    async def cmd_skip(message: Message) -> None:
        if not await _check_access(message.from_user.id if message.from_user else None, db, settings):
            return
        parts = (message.text or "").split(maxsplit=1)
        seq = int(parts[1].strip()) if len(parts) > 1 and parts[1].strip().isdigit() else None
        skipped = await db.skip_asset(seq)
        await message.answer(f"⏭️ `{skipped}` item(s) skip kar diye gaye.", parse_mode="Markdown")

    @router.message(Command("addadmin"))
    async def cmd_addadmin(message: Message) -> None:
        if not message.from_user or message.from_user.id != settings.owner_id:
            return
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip().isdigit():
            AWAITING_INPUT[message.from_user.id] = "add_admin"
            await message.answer("Jis user ko admin banana hai uski Telegram User ID bhejein:")
            return
        uid = int(parts[1].strip())
        added = await db.add_admin(uid, settings.owner_id)
        await message.answer(f"✅ Admin {'added' if added else 'already exists'}: `{uid}`", parse_mode="Markdown")

    @router.message(Command("removeadmin"))
    async def cmd_removeadmin(message: Message) -> None:
        if not message.from_user or message.from_user.id != settings.owner_id:
            return
        parts = (message.text or "").split(maxsplit=1)
        if len(parts) < 2 or not parts[1].strip().isdigit():
            AWAITING_INPUT[message.from_user.id] = "rem_admin"
            await message.answer("Jis admin ko hatana hai uski Telegram User ID bhejein:")
            return
        uid = int(parts[1].strip())
        removed = await db.remove_admin(uid, settings.owner_id)
        await message.answer(f"🗑️ Admin {'removed' if removed else 'not found / owner protected'}: `{uid}`", parse_mode="Markdown")

    @router.message(Command("reset"))
    async def cmd_reset(message: Message) -> None:
        if not message.from_user or message.from_user.id != settings.owner_id:
            return
        pipeline.clear_runtime_queues()
        await db.reset_all(settings.owner_id, settings.default_footer)
        AWAITING_INPUT.clear()
        await message.answer("🗑️ **Full Reset Complete!** Target channel, manual footer, queue aur extra admins sab hata diye gaye hain.", parse_mode="Markdown")

    @router.callback_query(F.data.startswith("act:"))
    async def cb_actions(call: CallbackQuery) -> None:
        if not await _check_access(call.from_user.id if call.from_user else None, db, settings):
            await call.answer("Unauthorized", show_alert=True)
            return
        action = (call.data or "").split(":", 1)[1]
        uid = call.from_user.id

        if action == "toggle_pause":
            paused = await db.get_setting("is_paused", "0") == "1"
            new_state = "0" if paused else "1"
            await db.set_setting("is_paused", new_state)
            await call.answer("Resumed!" if new_state == "0" else "Paused!")
            if call.message:
                await call.message.edit_text(
                    await build_home_text(db, settings),
                    reply_markup=build_home_keyboard(new_state == "1"),
                    parse_mode="Markdown",
                )
        elif action == "live_status":
            await call.answer()
            if call.message:
                msg = await call.message.answer(await pipeline.render_live_status_text())
                pipeline.attach_live_message(msg.chat.id, msg.message_id)
        elif action == "set_channel":
            AWAITING_INPUT[uid] = "set_channel"
            await call.answer()
            if call.message:
                await call.message.answer("🎯 Target Channel ID bhejein (jaise `-1001234567890`) ya channel ka message forward karein:", parse_mode="Markdown")
        elif action == "set_footer":
            AWAITING_INPUT[uid] = "set_footer"
            await call.answer()
            if call.message:
                await call.message.answer("✍️ Naya footer text bhejein (jaise `Extracted By: Mr.Sanskari`):", parse_mode="Markdown")
        elif action == "add_admin":
            if uid != settings.owner_id:
                await call.answer("Sirf Owner admin add kar sakta hai", show_alert=True)
                return
            AWAITING_INPUT[uid] = "add_admin"
            await call.answer()
            if call.message:
                await call.message.answer("➕ Naye Admin ki Telegram User ID bhejein:")
        elif action == "rem_admin":
            if uid != settings.owner_id:
                await call.answer("Sirf Owner admin hata sakta hai", show_alert=True)
                return
            AWAITING_INPUT[uid] = "rem_admin"
            await call.answer()
            if call.message:
                await call.message.answer("➖ Hatane wale Admin ki Telegram User ID bhejein:")
        elif action == "retry":
            cnt = await db.retry_failed()
            await call.answer(f"Retrying {cnt} items!")
        elif action == "reset_confirm":
            if uid != settings.owner_id:
                await call.answer("Sirf Owner reset kar sakta hai", show_alert=True)
                return
            pipeline.clear_runtime_queues()
            await db.reset_all(settings.owner_id, settings.default_footer)
            await call.answer("System Reset Done!", show_alert=True)
            if call.message:
                await call.message.edit_text(
                    await build_home_text(db, settings),
                    reply_markup=build_home_keyboard(False),
                    parse_mode="Markdown",
                )

    @router.message(F.document)
    async def handle_txt_upload(message: Message, bot: Bot) -> None:
        if not await _check_access(message.from_user.id if message.from_user else None, db, settings):
            return
        doc = message.document
        if not doc or not (doc.file_name or "").lower().endswith(".txt"):
            await message.answer("Kripya sirf `.txt` file bhejein.")
            return

        target_ch = await db.get_setting("target_channel_id")
        if not target_ch:
            await message.answer("⚠️ Pehle Target Channel set karein (`/setchannel -100...` ya button se), phir `.txt` bhejein.", parse_mode="Markdown")
            return

        tmp_txt = settings.download_dir / f"ingest_{doc.file_unique_id}.txt"
        try:
            await bot.download(doc, destination=tmp_txt)
            content = tmp_txt.read_text(encoding="utf-8", errors="replace")
            inserted, dups, skipped = await ingest_txt_content(content, db, log)
            await db.set_setting("is_paused", "0")
            await message.answer(
                f"✅ **TXT File Loaded!**\n"
                f"• Naye links queue mein: `{inserted}`\n"
                f"• Duplicate ignore: `{dups}`\n"
                f"• Unknown skip: `{skipped}`\n\n"
                f"Turant downloading aur uploading shuru ho gayi hai!",
                parse_mode="Markdown",
            )
            status_msg = await message.answer(await pipeline.render_live_status_text())
            pipeline.attach_live_message(status_msg.chat.id, status_msg.message_id)
        finally:
            tmp_txt.unlink(missing_ok=True)

    @router.message(F.text)
    async def handle_text_inputs(message: Message) -> None:
        if not message.from_user or not await _check_access(message.from_user.id, db, settings):
            return
        uid = message.from_user.id
        mode = AWAITING_INPUT.pop(uid, None)
        if not mode:
            return

        text = (message.text or "").strip()
        if mode == "set_channel":
            if message.forward_from_chat:
                cid = message.forward_from_chat.id
            else:
                try:
                    cid = int(text)
                except ValueError:
                    await message.answer("❌ Galat Channel ID. Dobara `/setchannel -100...` try karein.", parse_mode="Markdown")
                    return
            await db.set_setting("target_channel_id", str(cid))
            await message.answer(f"✅ Target Channel set ho gaya: `{cid}`", parse_mode="Markdown")
        elif mode == "set_footer":
            await db.set_setting("footer", text)
            await message.answer(f"✅ Custom Footer set ho gaya:\n`{text}`", parse_mode="Markdown")
        elif mode == "add_admin" and uid == settings.owner_id:
            if text.isdigit():
                await db.add_admin(int(text), settings.owner_id)
                await message.answer(f"✅ Admin add ho gaya: `{text}`", parse_mode="Markdown")
        elif mode == "rem_admin" and uid == settings.owner_id:
            if text.isdigit():
                await db.remove_admin(int(text), settings.owner_id)
                await message.answer(f"🗑️ Admin hata diya gaya: `{text}`", parse_mode="Markdown")


async def start_health_server(port: int, db: Database) -> web.AppRunner:
    """HTTP /health endpoint for Render port binding and UptimeRobot 24/7 pings."""
    app = web.Application()

    async def health_handler(_request: web.Request) -> web.Response:
        counts = await db.get_counts()
        return web.json_response({"status": "ok", "bot": "ss uploader", "queue": counts})

    app.router.add_get("/", health_handler)
    app.router.add_get("/health", health_handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=port)
    await site.start()
    return runner


async def run() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    log = get_logger("ss_uploader.main")

    db = Database(settings.db_path)
    await db.init_schema(
        owner_id=settings.owner_id,
        initial_admins=settings.admin_user_ids,
        default_channel=settings.target_channel_id,
        default_footer=settings.default_footer,
    )

    bot = Bot(token=settings.bot_token)
    await bot.delete_webhook(drop_pending_updates=True)

    uploader = TelegramUploader(
        bot=bot,
        api_id=settings.api_id,
        api_hash=settings.api_hash,
        session_string=settings.pyrogram_session_string,
    )
    await uploader.start()

    pipeline = PipelineManager(settings=settings, db=db, bot=bot, uploader=uploader)
    await pipeline.start()

    dp = Dispatcher()
    register_handlers(settings, db, pipeline)
    dp.include_router(router)

    health_runner = await start_health_server(settings.port, db)
    log.info(f"SS Uploader live on port {settings.port}")

    try:
        await dp.start_polling(bot, allowed_updates=dp.resolve_used_update_types())
    finally:
        await pipeline.stop()
        await uploader.stop()
        await health_runner.cleanup()
        await bot.session.close()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run())
