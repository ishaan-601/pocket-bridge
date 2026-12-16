"""Telegram bot frontend + Tailscale delivery + human-in-the-loop approvals."""

from __future__ import annotations

import asyncio
import logging
import secrets
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from .agent_runner import OutboundItem, PocketAgentRunner, list_allowed_files
from .config import BridgeConfig
from .media_tools import format_instagram_handoff, inspect_video
from .security import (
    AuditLogger,
    PathAccessError,
    is_authorized_user,
    resolve_safe_path,
    unique_destination,
)
from .tailscale_server import TailscaleFileServer

logger = logging.getLogger("pocket_bridge")

VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".m4v", ".webm"})
PHOTO_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp"})


def split_telegram_text(text: str, max_len: int = 3900) -> list[str]:
    """Split long replies into Telegram-safe chunks."""
    if len(text) <= max_len:
        return [text]
    chunks: list[str] = []
    remaining = text
    while remaining:
        if len(remaining) <= max_len:
            chunks.append(remaining)
            break
        split_at = remaining.rfind("\n", 0, max_len)
        if split_at <= 0:
            split_at = max_len
        chunks.append(remaining[:split_at])
        remaining = remaining[split_at:].lstrip("\n")
    return chunks


class PocketBridgeBot:
    """Coordinates Telegram Bot updates, Tailscale large-file transfers, and Antigravity Agent."""

    def __init__(self, config: BridgeConfig) -> None:
        self.config = config
        self.audit = AuditLogger(config.audit_log_path)
        self.tailscale = TailscaleFileServer(
            port=config.tailscale_port,
            ttl_seconds=config.link_ttl_seconds,
            max_downloads=config.link_max_downloads,
            on_upload_complete=self._notify_large_upload,
        )
        self._pending_approvals: dict[str, asyncio.Future[bool]] = {}
        self.agent = PocketAgentRunner(
            config=config,
            audit=self.audit,
            approval_cb=self._request_telegram_approval,
        )
        self.app: Application | None = None

    async def _notify_large_upload(self, saved_paths: list[Path]) -> None:
        lines = ["💾 *Large upload saved to laptop Inbox:*"]
        for p in saved_paths:
            size_mb = p.stat().st_size / (1024 * 1024)
            lines.append(f"• `{p.name}` ({size_mb:.1f} MB)")
            self.audit.log(
                "tailscale_upload_saved",
                user_id=self.config.allowed_telegram_user_id,
                details={"path": str(p), "size_mb": round(size_mb, 2)},
            )
        if self.app is not None:
            await self.app.bot.send_message(
                chat_id=self.config.allowed_telegram_user_id,
                text="\n".join(lines),
                parse_mode=ParseMode.MARKDOWN,
            )

    async def _send_upload_link(self, chat_id: int, reason: str = "") -> None:
        assert self.app is not None
        if not self.tailscale.is_running:
            await self.app.bot.send_message(
                chat_id=chat_id,
                text=(
                    "⚠️ Tailscale is not active on your laptop right now.\n"
                    "Install & connect Tailscale on both your laptop and iPhone, then run `/upload` again "
                    "to send multi-GB files directly to your laptop Inbox."
                ),
                parse_mode=ParseMode.MARKDOWN,
            )
            return

        ticket = self.tailscale.register_upload(self.config.inbox_dir)
        ttl_min = max(1, self.config.link_ttl_seconds // 60)
        prefix = f"{reason}\n\n" if reason else ""
        await self.app.bot.send_message(
            chat_id=chat_id,
            text=(
                f"{prefix}📤 *Private Tailscale Upload Link* (valid {ttl_min} min, up to 4 GB/file):\n"
                f"{ticket.url}\n\n"
                "_(Open in Safari on your iPhone with Tailscale ON → pick photos/videos/files → streams directly to your laptop Inbox with zero cloud storage.)_"
            ),
            parse_mode=ParseMode.MARKDOWN,
        )

    def _authorized(self, update: Update) -> bool:
        user_id = update.effective_user.id if update.effective_user else None
        chat_type = update.effective_chat.type if update.effective_chat else None
        allowed = is_authorized_user(user_id, chat_type, self.config.allowed_telegram_user_id)
        if not allowed:
            self.audit.log(
                "unauthorized_attempt",
                user_id=user_id,
                details={"chat_type": chat_type},
            )
        return allowed

    async def _request_telegram_approval(self, tool_name: str, summary: str) -> bool:
        if self.app is None:
            return False

        loop = asyncio.get_running_loop()
        approval_id = secrets.token_urlsafe(8)
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending_approvals[approval_id] = fut

        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✅ Approve", callback_data=f"approve:{approval_id}"),
                    InlineKeyboardButton("❌ Deny", callback_data=f"deny:{approval_id}"),
                ]
            ]
        )
        msg = await self.app.bot.send_message(
            chat_id=self.config.allowed_telegram_user_id,
            text=f"⚠️ *Approval Required*\n\n{summary}\n\nAuto-denies in {self.config.approval_timeout_seconds}s.",
            reply_markup=keyboard,
        )
        try:
            return await asyncio.wait_for(fut, timeout=self.config.approval_timeout_seconds)
        except asyncio.TimeoutError:
            await msg.edit_text(f"⏱️ *Timed out (Auto-Denied)*\n\n{summary}")
            return False
        finally:
            self._pending_approvals.pop(approval_id, None)

    async def handle_approval_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.callback_query:
            return
        query = update.callback_query
        await query.answer()

        data = query.data or ""
        if ":" not in data:
            return
        action, approval_id = data.split(":", 1)
        fut = self._pending_approvals.get(approval_id)
        if fut is None or fut.done():
            await query.edit_message_text("This approval request has already expired.")
            return

        approved = action == "approve"
        fut.set_result(approved)
        status = "✅ Approved" if approved else "❌ Denied"
        orig = query.message.text if query.message else ""
        await query.edit_message_text(f"{status}\n\n{orig}")

    async def _deliver_item(self, chat_id: int, item: OutboundItem) -> None:
        assert self.app is not None
        bot = self.app.bot
        path = item.path
        size_bytes = path.stat().st_size
        use_tailscale = item.force_tailscale or size_bytes > self.config.max_telegram_bytes

        tailscale_url: str | None = None
        if use_tailscale:
            if self.tailscale.is_running:
                ticket = self.tailscale.register_file(path)
                tailscale_url = ticket.url
                if item.kind == "file":
                    ttl_min = max(1, self.config.link_ttl_seconds // 60)
                    note = (
                        "full quality via Tailscale"
                        if item.force_tailscale and size_bytes <= self.config.max_telegram_bytes
                        else "over Telegram's 50 MB cap"
                    )
                    msg = (
                        f"📦 *{path.name}* ({size_bytes / (1024 * 1024):.1f} MB — {note})\n"
                        f"🔗 *Tailscale-only link* (valid {ttl_min} min, {self.config.link_max_downloads} downloads):\n"
                        f"{ticket.url}\n"
                    )
                    if item.caption:
                        msg += f"\n{item.caption}"
                    await bot.send_message(chat_id=chat_id, text=msg, parse_mode=ParseMode.MARKDOWN)
            else:
                await bot.send_message(
                    chat_id=chat_id,
                    text=(
                        f"⚠️ `{path.name}` is {size_bytes / (1024 * 1024):.1f} MB (over Telegram's 50 MB limit), "
                        "and Tailscale is not currently active on your laptop.\n"
                        "Connect Tailscale on your laptop and iPhone, then ask again!"
                    ),
                    parse_mode=ParseMode.MARKDOWN,
                )
                return
        else:
            caption = item.caption if item.kind == "file" else None
            with path.open("rb") as f:
                ext = path.suffix.lower()
                if ext in VIDEO_EXTENSIONS:
                    await bot.send_video(
                        chat_id=chat_id,
                        video=f,
                        filename=path.name,
                        caption=caption,
                        supports_streaming=True,
                    )
                elif ext in PHOTO_EXTENSIONS:
                    await bot.send_photo(chat_id=chat_id, photo=f, caption=caption)
                else:
                    await bot.send_document(chat_id=chat_id, document=f, filename=path.name, caption=caption)

        if item.kind == "reel":
            meta = inspect_video(path)
            handoff = format_instagram_handoff(
                meta,
                caption=item.caption,
                hashtags=item.hashtags,
                tailscale_url=tailscale_url,
            )
            await bot.send_message(chat_id=chat_id, text=handoff, parse_mode=ParseMode.MARKDOWN)

    def _find_single_file(self, query_or_path: str) -> Path:
        try:
            p = resolve_safe_path(query_or_path, self.config.allowed_dirs, must_exist=True)
            if p.is_file():
                return p
        except PathAccessError:
            pass

        matches = list_allowed_files(self.config.allowed_dirs, query=query_or_path, limit=5)
        if not matches:
            raise PathAccessError(f"No file matching '{query_or_path}' found in allowed folders.")
        return matches[0]

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        await update.message.reply_text(
            "🤖 *PocketBridge is online*\n\n"
            "• Send any photo/video/file here → saved to your laptop's Inbox.\n"
            "• Ask in plain English for files or tasks (e.g. _'send me the 3 edited reels'_).\n"
            "• `/files [filter]` — list files (0 AI tokens)\n"
            "• `/get <name>` — fetch a file directly (0 AI tokens)\n"
            "• `/link <name>` — full-quality Tailscale download link (no size limit/compression)\n"
            "• `/upload` — get a private Tailscale link to send large files (>20 MB) to your laptop\n"
            "• `/reel <name> | <caption>` — prep Reel + caption for iPhone\n"
            "• `/status` — check Tailscale, folders & safety settings\n"
            "• `/revoke` — invalidate all active Tailscale links\n"
            "• `/reset` — reset AI conversation memory",
            parse_mode=ParseMode.MARKDOWN,
        )

    async def cmd_status(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        ts_status = (
            f"Active ({self.tailscale.bind_host}:{self.config.tailscale_port})"
            if self.tailscale.is_tailscale_active
            else f"Not detected (checked Tailscale CGNAT IP)"
        )
        dirs_text = "\n".join(f"  • `{d}`" for d in self.config.allowed_dirs)
        await update.message.reply_text(
            "🛡️ *PocketBridge Status*\n"
            f"• AI Backend: `{self.config.agent_backend}`\n"
            f"• Tailscale Server: `{ts_status}`\n"
            f"• Active Tailscale Links: `{self.tailscale.active_ticket_count}`\n"
            f"• Shell Commands: `{'Ask Approval' if self.config.allow_shell_commands else 'Disabled'}`\n"
            f"• Confirm File Writes: `{self.config.confirm_file_writes}`\n"
            f"• Inbox: `{self.config.inbox_dir}`\n"
            f"• Allowed Folders:\n{dirs_text}",
            parse_mode=ParseMode.MARKDOWN,
        )

    async def cmd_files(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        query = " ".join(context.args) if context.args else ""
        files = list_allowed_files(self.config.allowed_dirs, query=query, limit=25)
        if not files:
            await update.message.reply_text("No matching files found in your allowed folders.")
            return
        lines = ["📁 *Recent Files:*"]
        for f in files:
            size_mb = f.stat().st_size / (1024 * 1024)
            lines.append(f"• `{f.name}` ({size_mb:.1f} MB)")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

    async def cmd_get(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        query = " ".join(context.args).strip() if context.args else ""
        if not query:
            await update.message.reply_text("Usage: `/get <filename_or_path>`", parse_mode=ParseMode.MARKDOWN)
            return
        try:
            target = self._find_single_file(query)
        except PathAccessError as exc:
            await update.message.reply_text(f"❌ {exc}")
            return

        await update.message.chat.send_action(ChatAction.UPLOAD_DOCUMENT)
        await self._deliver_item(update.message.chat_id, OutboundItem(path=target, kind="file"))

    async def cmd_link(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        query = " ".join(context.args).strip() if context.args else ""
        if not query:
            await update.message.reply_text("Usage: `/link <filename_or_path>`", parse_mode=ParseMode.MARKDOWN)
            return
        try:
            target = self._find_single_file(query)
        except PathAccessError as exc:
            await update.message.reply_text(f"❌ {exc}")
            return

        await self._deliver_item(
            update.message.chat_id,
            OutboundItem(path=target, kind="file", force_tailscale=True),
        )

    async def cmd_upload(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        await self._send_upload_link(update.message.chat_id)

    async def cmd_reel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        raw = " ".join(context.args).strip() if context.args else ""
        if not raw:
            await update.message.reply_text(
                "Usage: `/reel <filename> | <caption>`", parse_mode=ParseMode.MARKDOWN
            )
            return
        if "|" in raw:
            file_part, caption_part = raw.split("|", 1)
        else:
            file_part, caption_part = raw, ""
        try:
            target = self._find_single_file(file_part.strip())
        except PathAccessError as exc:
            await update.message.reply_text(f"❌ {exc}")
            return

        await update.message.chat.send_action(ChatAction.UPLOAD_VIDEO)
        await self._deliver_item(
            update.message.chat_id,
            OutboundItem(path=target, kind="reel", caption=caption_part.strip()),
        )

    async def cmd_revoke(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        revoked = self.tailscale.revoke_all()
        self.audit.log("revoke_links", user_id=update.effective_user.id, details={"count": revoked})
        await update.message.reply_text(f"🔒 Revoked {revoked} active Tailscale link(s).")

    async def cmd_reset(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        await self.agent.reset()
        await update.message.reply_text("🔄 AI conversation context reset.")

    async def handle_upload(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message:
            return
        msg = update.message
        tg_file = None
        orig_name = "upload.bin"

        try:
            if msg.document:
                tg_file = await msg.document.get_file()
                orig_name = msg.document.file_name or "document.bin"
            elif msg.video:
                tg_file = await msg.video.get_file()
                orig_name = msg.video.file_name or f"video_{msg.video.file_unique_id}.mp4"
            elif msg.audio:
                tg_file = await msg.audio.get_file()
                orig_name = msg.audio.file_name or f"audio_{msg.audio.file_unique_id}.mp3"
            elif msg.voice:
                tg_file = await msg.voice.get_file()
                orig_name = f"voice_{msg.voice.file_unique_id}.ogg"
            elif msg.photo:
                largest = msg.photo[-1]
                tg_file = await largest.get_file()
                orig_name = f"photo_{largest.file_unique_id}.jpg"
            else:
                return
        except BadRequest as exc:
            if "too big" in str(exc).lower():
                await self._send_upload_link(
                    msg.chat_id,
                    reason="📦 That file is over Telegram's 20 MB bot download limit.",
                )
                return
            raise

        dest = unique_destination(self.config.inbox_dir, orig_name)
        await tg_file.download_to_drive(custom_path=str(dest))
        size_mb = dest.stat().st_size / (1024 * 1024)
        self.audit.log(
            "iphone_upload_saved",
            user_id=update.effective_user.id,
            details={"path": str(dest), "size_mb": round(size_mb, 2)},
        )
        await msg.reply_text(f"💾 Saved to laptop Inbox: `{dest.name}` ({size_mb:.1f} MB)", parse_mode=ParseMode.MARKDOWN)

        caption = (msg.caption or "").strip()
        if caption:
            await self._run_agent_and_reply(
                msg.chat_id,
                f"The user just uploaded '{dest}' from their iPhone with this instruction:\n{caption}",
            )

    async def handle_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._authorized(update) or not update.message or not update.message.text:
            return
        text = update.message.text.strip()
        if not text:
            return
        self.audit.log("user_prompt", user_id=update.effective_user.id, details={"length": len(text)})
        await self._run_agent_and_reply(update.message.chat_id, text)

    async def _run_agent_and_reply(self, chat_id: int, prompt: str) -> None:
        assert self.app is not None
        await self.app.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
        try:
            result = await self.agent.run_prompt(prompt)
        except Exception as exc:
            logger.exception("Agent execution failed")
            await self.app.bot.send_message(chat_id=chat_id, text=f"❌ Error: {exc}")
            return

        for chunk in split_telegram_text(result.text):
            await self.app.bot.send_message(chat_id=chat_id, text=chunk)

        for item in result.deliveries:
            try:
                await self._deliver_item(chat_id, item)
            except Exception as exc:
                logger.exception("Failed delivering %s", item.path)
                await self.app.bot.send_message(
                    chat_id=chat_id, text=f"❌ Could not deliver `{item.path.name}`: {exc}"
                )

    async def _post_init(self, app: Application) -> None:
        self.app = app
        if self.config.tailscale_enabled:
            host = await self.tailscale.start()
            if host:
                logger.info("Tailscale file server bound to %s:%s", host, self.config.tailscale_port)
            else:
                logger.warning("Tailscale IP not detected; >50 MB links unavailable until Tailscale connects.")
        await self.agent.start()
        self.audit.log("bridge_started", details={"backend": self.config.agent_backend})

    async def _post_shutdown(self, app: Application) -> None:
        await self.agent.stop()
        await self.tailscale.stop()
        self.audit.log("bridge_stopped")

    def run(self) -> None:
        application = (
            Application.builder()
            .token(self.config.telegram_bot_token)
            .post_init(self._post_init)
            .post_shutdown(self._post_shutdown)
            .build()
        )
        application.add_handler(CommandHandler(["start", "help"], self.cmd_start))
        application.add_handler(CommandHandler("status", self.cmd_status))
        application.add_handler(CommandHandler("files", self.cmd_files))
        application.add_handler(CommandHandler("get", self.cmd_get))
        application.add_handler(CommandHandler("link", self.cmd_link))
        application.add_handler(CommandHandler("upload", self.cmd_upload))
        application.add_handler(CommandHandler("reel", self.cmd_reel))
        application.add_handler(CommandHandler("revoke", self.cmd_revoke))
        application.add_handler(CommandHandler("reset", self.cmd_reset))
        application.add_handler(CallbackQueryHandler(self.handle_approval_callback))
        application.add_handler(
            MessageHandler(
                filters.Document.ALL | filters.VIDEO | filters.PHOTO | filters.AUDIO | filters.VOICE,
                self.handle_upload,
            )
        )
        application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.handle_text))

        logger.info("Starting Telegram long-polling...")
        application.run_polling(drop_pending_updates=True)
