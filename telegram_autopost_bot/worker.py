from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import time
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from aiogram import Bot
from telethon import TelegramClient, events, functions, types
from telethon.errors import (
    ChatWriteForbiddenError,
    FloodWaitError,
    RPCError,
    SlowModeWaitError,
    UserBannedInChannelError,
)
from telethon.sessions import StringSession
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.messages import ImportChatInviteRequest

from config import settings
from database import Database, parse_iso
from prayer_times import detect_location_from_phone, get_prayer_pause_remaining
from spintax import resolve_spintax
from watermark import apply_watermark

logger = logging.getLogger("worker")

_INVITE_RE = re.compile(r"(?:https?://)?t\.me/(?:\+|joinchat/)([A-Za-z0-9_-]+)")
_USER_RE = re.compile(r"(?:https?://)?t\.me/([A-Za-z0-9_]+)")
_REACTIONS = ("👍", "❤️", "🔥", "👏", "🤩")


def to_seconds(value: int, unit: str) -> int:
    if unit == "hours":
        return max(1, value) * 3600
    if unit == "minutes":
        return max(1, value) * 60
    return max(1, value)


def get_warmup_limits(acc: dict) -> tuple[Optional[int], float]:
    if not acc.get("warmup_enabled"):
        return None, 1.0
    started = parse_iso(acc.get("warmup_started_at"))
    if not started:
        return 10, 3.0
    days = (datetime.now(timezone.utc) - started).days
    if days <= 0:
        return 10, 3.0
    if days == 1:
        return 20, 2.5
    if days == 2:
        return 35, 2.0
    if days == 3:
        return 55, 1.5
    return None, 1.0


def is_within_schedule(acc: dict) -> bool:
    if not acc.get("schedule_enabled"):
        return True
    _, _, tz_name = detect_location_from_phone(acc.get("phone") or "")
    now = datetime.now(ZoneInfo(tz_name))
    active_days = Database.decode_active_days(acc)
    if now.weekday() not in active_days:
        return False
    start_h = int(acc.get("active_start_hour") if acc.get("active_start_hour") is not None else 10)
    end_h = int(acc.get("active_end_hour") if acc.get("active_end_hour") is not None else 23)
    hour = now.hour
    if start_h == end_h:
        return True
    if start_h < end_h:
        return start_h <= hour < end_h
    return hour >= start_h or hour < end_h



def render_dynamic_vars(
    text: str,
    group_name: str,
    tz_name: str,
    group_username: str = "",
    account_username: str = "",
) -> str:
    if not text or "{" not in text:
        return text
    now = datetime.now(ZoneInfo(tz_name))
    rand_id = random.randint(10000, 99999)
    g_user = f"@{group_username}" if group_username and not group_username.startswith("@") else (group_username or group_name)
    a_user = f"@{account_username}" if account_username and not account_username.startswith("@") else account_username
    return (
        text.replace("{date}", now.strftime("%Y-%m-%d"))
        .replace("{time}", now.strftime("%H:%M"))
        .replace("{group_name}", group_name)
        .replace("{group_username}", g_user)
        .replace("{account_username}", a_user)
        .replace("{random_id}", str(rand_id))
    )


def make_telethon_client(acc: dict) -> TelegramClient:
    kwargs: dict[str, object] = {}
    if acc.get("device_model"):
        kwargs["device_model"] = str(acc["device_model"])
    if acc.get("system_version"):
        kwargs["system_version"] = str(acc["system_version"])
    if acc.get("app_version"):
        kwargs["app_version"] = str(acc["app_version"])
    return TelegramClient(
        StringSession(acc["session_str"]),
        settings.api_id,
        settings.api_hash,
        **kwargs,
    )


def append_buttons_as_links(text_html: str, buttons: list[dict[str, str]]) -> str:
    if not buttons:
        return text_html
    links = " | ".join(
        f'<a href="{b["url"]}">{b["text"]}</a>' for b in buttons if b.get("text") and b.get("url")
    )
    if not links:
        return text_html
    return f"{text_html}\n\n🔗 {links}" if text_html else f"🔗 {links}"


class AccountWorkerManager:
    def __init__(self, db: Database, bot: Bot) -> None:
        self.db = db
        self.bot = bot
        self._tasks: dict[int, asyncio.Task[None]] = {}
        self._story_tasks: dict[int, asyncio.Task[None]] = {}
        self._passive_tasks: dict[int, asyncio.Task[None]] = {}
        self._join_tasks: dict[int, asyncio.Task[None]] = {}
        self._cycle_counters: dict[int, int] = {}
        self._slowmode_until: dict[tuple[int, int], float] = {}
        self._reply_cooldown: dict[tuple[int, int], float] = {}
        self._sniper_cooldown: dict[tuple[int, int, int], float] = {}
        self._disc_comment_cooldown: dict[tuple[int, int], float] = {}

    def is_running(self, account_id: int) -> bool:
        task = self._tasks.get(account_id)
        return bool(task and not task.done())

    async def start_account(self, account_id: int) -> None:
        await self.stop_account(account_id, mark_db=False)
        await self.db.update_account_fields(account_id, is_running=1)
        self._tasks[account_id] = asyncio.create_task(self._post_loop(account_id))
        self._story_tasks[account_id] = asyncio.create_task(self._story_loop(account_id))
        self._passive_tasks[account_id] = asyncio.create_task(self._passive_warmup_loop(account_id))
        logger.info("Started worker for account_id=%s", account_id)

    async def stop_account(self, account_id: int, mark_db: bool = True) -> None:
        for pool in (self._tasks, self._story_tasks, self._passive_tasks):
            task = pool.pop(account_id, None)
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        if mark_db:
            await self.db.update_account_fields(account_id, is_running=0)

    def start_auto_join(self, account_id: int, user_id: int, links: list[str], min_min: int = 5, max_min: int = 10) -> None:
        old = self._join_tasks.pop(account_id, None)
        if old and not old.done():
            old.cancel()
        self._join_tasks[account_id] = asyncio.create_task(
            self._auto_join_loop(account_id, user_id, links, min_min, max_min)
        )

    async def _auto_join_loop(
        self, account_id: int, user_id: int, links: list[str], min_min: int, max_min: int
    ) -> None:
        acc = await self.db.get_account(account_id)
        if not acc:
            return
        client = make_telethon_client(acc)
        joined = 0
        failed = 0
        try:
            await client.connect()
            if not await client.is_user_authorized():
                await self.bot.send_message(user_id, "تعذر تشغيل الانضمام التلقائي: الجلسة غير صالحة.")
                return

            for idx, raw in enumerate(links):
                link = raw.strip()
                if not link:
                    continue
                try:
                    inv = _INVITE_RE.match(link)
                    if inv:
                        await client(ImportChatInviteRequest(inv.group(1)))
                    elif link.startswith("@"):
                        await client(JoinChannelRequest(link))
                    else:
                        usr = _USER_RE.match(link)
                        if usr:
                            await client(JoinChannelRequest(usr.group(1)))
                        else:
                            await client(JoinChannelRequest(link))
                    joined += 1
                except FloodWaitError as exc:
                    await asyncio.sleep(exc.seconds + 10)
                    failed += 1
                except Exception as exc:
                    logger.info("Auto-join failed for %s: %s", link, exc)
                    failed += 1

                if idx < len(links) - 1:
                    await asyncio.sleep(random.randint(min_min * 60, max_min * 60))

            await self.bot.send_message(
                user_id,
                f"<blockquote><b>انتهت مهمة الانضمام التلقائي ✅</b>\nتم الانضمام: <b>{joined}</b> | فشل: <b>{failed}</b></blockquote>",
                parse_mode="HTML",
            )
        except asyncio.CancelledError:
            raise
        finally:
            await client.disconnect()
            self._join_tasks.pop(account_id, None)

    async def restore_running_accounts(self) -> None:
        rows = await self.db.list_running_accounts()
        for acc in rows:
            if await self.db.is_subscription_active(acc["user_id"], settings.developer_ids):
                await self.start_account(acc["id"])
            else:
                await self.db.update_account_fields(acc["id"], is_running=0)

    async def shutdown(self) -> None:
        for acc_id in list(self._tasks.keys()):
            await self.stop_account(acc_id, mark_db=False)
        for task in list(self._join_tasks.values()):
            task.cancel()

    def _compute_delay_seconds(self, acc: dict, multiplier: float = 1.0) -> int:
        unit = acc.get("delay_unit") or "seconds"
        dmin = int(acc.get("delay_min") or 30)
        dmax = int(acc.get("delay_max") or dmin)
        if acc.get("delay_type") == "random":
            low, high = min(dmin, dmax), max(dmin, dmax)
            mean_sec = to_seconds(int((low + high) / 2), unit)
            if not acc.get("jitter_enabled"):
                base_sec = to_seconds(random.randint(low, high), unit)
            else:
                base_sec = mean_sec
        else:
            base_sec = to_seconds(dmin, unit)
            mean_sec = base_sec

        if acc.get("jitter_enabled"):
            mode = (acc.get("jitter_mode") or "gaussian").lower()
            sigma_pct = max(5, min(80, int(acc.get("jitter_sigma_pct") or 25)))
            mean = max(1.0, float(mean_sec))
            if mode == "poisson":
                sample = random.expovariate(1.0 / mean)
                base_sec = int(max(mean * 0.35, min(mean * 2.5, sample)))
            else:
                sigma = max(1.0, mean * (sigma_pct / 100.0))
                sample = random.gauss(mean, sigma)
                base_sec = int(max(mean * 0.4, min(mean * 2.0, sample)))

        return max(1, int(base_sec * multiplier))

    async def _resolve_targets(self, client: TelegramClient, acc: dict) -> list[int]:
        acc_id = int(acc["id"])
        blacklisted = await self.db.get_blacklisted_ids(acc_id)
        mode = acc.get("selected_groups_mode") or "all"

        if mode == "list":
            glist = await self.db.get_group_list(acc.get("selected_group_list_id"))
            targets = Database.decode_list_group_ids(glist) if glist else []
        elif mode == "selected":
            targets = self.db.decode_groups(acc)
        else:
            targets = []
            async for dialog in client.iter_dialogs():
                if dialog.is_group:
                    targets.append(dialog.id)

        return [t for t in targets if t not in blacklisted]

    async def _pick_message(self, acc: dict) -> Optional[dict]:
        if acc.get("selected_groups_mode") == "list" and acc.get("selected_group_list_id"):
            gl = await self.db.get_group_list(acc.get("selected_group_list_id"))
            if gl and gl.get("message_id"):
                folder_msg = await self.db.get_message(int(gl["message_id"]))
                if folder_msg:
                    return folder_msg
        msg_ids = self.db.decode_message_ids(acc)
        if not msg_ids:
            return None
        mode = acc.get("msg_rotation_mode") or "cycle"
        if mode == "random":
            chosen_id = random.choice(msg_ids)
        else:
            idx = self._cycle_counters.get(acc["id"], 0)
            chosen_id = msg_ids[idx % len(msg_ids)]
            self._cycle_counters[acc["id"]] = idx + 1
        return await self.db.get_message(chosen_id)

    async def _download_bot_media(self, file_id: str, media_type: str, account_id: int) -> Optional[str]:
        ext_map = {"photo": ".jpg", "video": ".mp4", "document": ".bin", "animation": ".mp4", "voice": ".ogg", "video_note": ".mp4"}
        ext = ext_map.get(media_type, ".bin")
        dest = os.path.join(settings.sessions_dir, f"media_{account_id}_{random.randint(1000,9999)}{ext}")
        try:
            await self.bot.download(file_id, destination=dest)
            return dest
        except Exception as exc:
            logger.warning("Failed downloading media %s: %s", file_id, exc)
            return None

    async def _safe_group_info(self, client: TelegramClient, target_id: int) -> tuple[str, str]:
        try:
            ent = await client.get_entity(target_id)
            title = str(getattr(ent, "title", None) or getattr(ent, "username", None) or target_id)
            username = str(getattr(ent, "username", None) or "")
            return title, username
        except Exception:
            return str(target_id), ""

    async def _safe_group_title(self, client: TelegramClient, target_id: int) -> str:
        title, _ = await self._safe_group_info(client, target_id)
        return title

    async def _send_one(
        self,
        client: TelegramClient,
        acc: dict,
        my_id: int,
        target_id: int,
        msg: dict,
        media_path: Optional[str],
    ) -> bool:
        acc_id = int(acc["id"])

        # تأخير ذكي حسب SlowMode المسجّل مسبقاً
        until = self._slowmode_until.get((acc_id, target_id), 0.0)
        if time.monotonic() < until:
            logger.info("Account %s skipping %s (SlowMode timer active).", acc_id, target_id)
            return False

        # Smart Skip: تخطي الجروب إذا كانت آخر رسالة فيه من نفس الحساب
        if acc.get("smart_skip"):
            try:
                last_msgs = await client.get_messages(target_id, limit=1)
                if last_msgs and last_msgs[0].sender_id == my_id:
                    logger.info("Account %s smart-skipped %s (last message is ours).", acc_id, target_id)
                    return False
            except Exception:
                pass

        # Dynamic Message-Gap Trigger: الانتظار حتى يكتب أعضاء الجروب N رسالة بعد آخر منشور لك
        if acc.get("msg_gap_enabled"):
            needed_gap = max(1, int(acc.get("msg_gap_count") or 20))
            prev_msg_id = await self.db.get_last_sent_message_id(acc_id, target_id)
            if prev_msg_id:
                try:
                    after_msgs = await client.get_messages(
                        target_id, min_id=prev_msg_id, limit=min(100, needed_gap + 10)
                    )
                    other_count = sum(1 for m in after_msgs if m and m.sender_id != my_id)
                    if other_count < needed_gap:
                        logger.info(
                            "Account %s gap-skipped %s (%d/%d messages since last post).",
                            acc_id, target_id, other_count, needed_gap,
                        )
                        return False
                except Exception:
                    pass

        # محاكاة التمرير والقراءة (Scroll & Read Simulation)
        if acc.get("scroll_read_sim", 1):
            try:
                latest_for_read = await client.get_messages(target_id, limit=1)
                if latest_for_read and getattr(latest_for_read[0], "id", None):
                    await client(
                        functions.messages.ReadHistoryRequest(
                            peer=target_id,
                            max_id=latest_for_read[0].id,
                        )
                    )
                    await asyncio.sleep(random.uniform(0.8, 2.2))
            except Exception:
                pass

        # حل Spintax والمتغيرات الديناميكية وإضافة أزرار الروابط كروابط منسّقة
        group_title, group_username = await self._safe_group_info(client, target_id)
        acc_username = str(acc.get("username") or "")
        _, _, tz_name = detect_location_from_phone(acc.get("phone") or "")
        final_text = render_dynamic_vars(
            resolve_spintax(msg.get("text_html") or ""),
            group_title,
            tz_name,
            group_username=group_username,
            account_username=acc_username,
        )
        buttons = Database.decode_buttons(msg)
        final_text = append_buttons_as_links(final_text, buttons)

        # تفاعل تلقائي عشوائي قبل النشر (Auto-Reaction)
        if acc.get("auto_reaction"):
            try:
                recent = await client.get_messages(target_id, limit=3)
                candidates = [m for m in recent if m and m.sender_id != my_id]
                if candidates:
                    chosen_msg = random.choice(candidates)
                    await client(
                        functions.messages.SendReactionRequest(
                            peer=target_id,
                            msg_id=chosen_msg.id,
                            reaction=[types.ReactionEmoji(emoticon=random.choice(_REACTIONS))],
                        )
                    )
                    await asyncio.sleep(random.uniform(1.0, 2.5))
            except Exception:
                pass

        # حذف آخر رسالة للحساب في الجروب إن كانت الميزة مفعّلة
        if acc.get("delete_prev_msg"):
            prev_id = await self.db.get_last_sent_message_id(acc_id, target_id)
            if prev_id:
                try:
                    await client.delete_messages(target_id, prev_id)
                except Exception:
                    pass

        wm_temp_path: Optional[str] = None
        media_type = (msg.get("media_type") or "").lower()
        try:
            if acc.get("typing_sim", 1):
                try:
                    action_name = "record-audio" if media_type == "voice" else (
                        "record-round" if media_type == "video_note" else "typing"
                    )
                    async with client.action(target_id, action_name):
                        await asyncio.sleep(random.uniform(2.0, 4.5))
                except Exception:
                    pass

            send_path = media_path
            if media_path and os.path.isfile(media_path) and media_type == "photo" and acc.get("watermark_enabled"):
                wm_tpl = (acc.get("watermark_template") or "{group_name} | {account_username}").strip()
                wm_text = render_dynamic_vars(
                    wm_tpl,
                    group_title,
                    tz_name,
                    group_username=group_username,
                    account_username=acc_username,
                )
                wm_temp_path = apply_watermark(media_path, wm_text)
                if wm_temp_path:
                    send_path = wm_temp_path

            if send_path and os.path.isfile(send_path):
                if media_type == "voice":
                    sent = await client.send_file(
                        target_id, send_path, voice_note=True, caption=final_text or None, parse_mode="html"
                    )
                elif media_type == "video_note":
                    sent = await client.send_file(target_id, send_path, video_note=True)
                else:
                    sent = await client.send_file(target_id, send_path, caption=final_text, parse_mode="html")
            else:
                sent = await client.send_message(target_id, final_text, parse_mode="html")

            if sent and getattr(sent, "id", None):
                await self.db.set_last_sent_message_id(acc_id, target_id, int(sent.id))
            await self.db.record_stat(acc_id, "sent")
            await self.db.record_group_stat(acc_id, target_id, group_title, True)
            return True

        except FloodWaitError as exc:
            await self.db.record_stat(acc_id, "flood", f"FloodWait {exc.seconds}s (+200s pause) on {target_id}")
            await asyncio.sleep(exc.seconds + 200)
            return False

        except SlowModeWaitError as exc:
            self._slowmode_until[(acc_id, target_id)] = time.monotonic() + exc.seconds + 3
            await self.db.record_stat(acc_id, "slowmode", f"SlowMode {exc.seconds}s on {target_id}")
            await self.db.record_group_stat(acc_id, target_id, group_title, False)
            return False

        except (ChatWriteForbiddenError, UserBannedInChannelError) as exc:
            title = await self._safe_group_title(client, target_id)
            reason = exc.__class__.__name__
            await self.db.blacklist_group(acc_id, target_id, title, reason)
            await self.db.record_stat(acc_id, "forbidden", f"{reason} on {title}")
            await self.db.record_group_stat(acc_id, target_id, title, False)
            try:
                await self.bot.send_message(
                    acc["user_id"],
                    (
                        f"<blockquote><b>القائمة السوداء التلقائية</b>\n"
                        f"تمت إزالة الجروب <b>{title}</b> من نشر الحساب <b>{acc.get('first_name') or ''}</b>\n"
                        f"السبب: <code>{reason}</code></blockquote>"
                    ),
                    parse_mode="HTML",
                )
            except Exception:
                pass
            return False

        except RPCError as exc:
            await self.db.record_stat(acc_id, "other", f"{exc} on {target_id}")
            return False
        finally:
            if wm_temp_path and os.path.isfile(wm_temp_path):
                try:
                    os.remove(wm_temp_path)
                except OSError:
                    pass

    async def _wait_if_prayer_time(self, acc: dict) -> None:
        if not acc.get("prayer_pause"):
            return
        remaining, prayer_name = await get_prayer_pause_remaining(acc.get("phone") or "", pause_minutes=10)
        if remaining > 0:
            logger.info("Account %s paused %ds for %s prayer.", acc["id"], remaining, prayer_name)
            await self.db.record_pause_seconds(acc["id"], "prayer", remaining)
            await asyncio.sleep(remaining)

    async def _post_loop(self, account_id: int) -> None:
        client: Optional[TelegramClient] = None
        try:
            acc = await self.db.get_account(account_id)
            if not acc:
                return
            client = make_telethon_client(acc)
            await client.connect()
            if not await client.is_user_authorized():
                await self.db.update_account_fields(account_id, is_running=0)
                await self.db.update_account_health(account_id, "dead", "الجلسة غير مسجلة.")
                return
            me = await client.get_me()
            my_id = int(me.id)

            @client.on(events.NewMessage(incoming=True, func=lambda e: e.is_private))
            async def _auto_reply_handler(event: events.NewMessage.Event) -> None:
                try:
                    fresh_acc = await self.db.get_account(account_id)
                    if fresh_acc and fresh_acc.get("auto_mark_read"):
                        try:
                            await event.message.mark_read()
                        except Exception:
                            pass
                    if not fresh_acc or not fresh_acc.get("auto_reply_enabled"):
                        return
                    reply_tpl = (fresh_acc.get("auto_reply_text") or "").strip()
                    if not reply_tpl:
                        return
                    sender = await event.get_sender()
                    if not sender or getattr(sender, "bot", False) or sender.id == my_id:
                        return
                    cd_min = max(1, int(fresh_acc.get("auto_reply_cooldown_min") or 60))
                    key = (account_id, int(sender.id))
                    now_ts = time.monotonic()
                    if now_ts < self._reply_cooldown.get(key, 0.0):
                        return
                    self._reply_cooldown[key] = now_ts + (cd_min * 60)
                    await asyncio.sleep(random.uniform(1.5, 4.0))
                    await event.reply(resolve_spintax(reply_tpl), parse_mode="html")
                except Exception as exc:
                    logger.debug("Auto-reply skipped: %s", exc)

            @client.on(events.NewMessage(incoming=True, func=lambda e: e.is_group))
            async def _group_engage_handler(event: events.NewMessage.Event) -> None:
                try:
                    fresh_acc = await self.db.get_account(account_id)
                    if not fresh_acc or not fresh_acc["is_running"]:
                        return
                    if not is_within_schedule(fresh_acc):
                        return
                    chat_id = int(event.chat_id)
                    blacklisted = await self.db.get_blacklisted_ids(account_id)
                    if chat_id in blacklisted:
                        return

                    # 1) Discussion Group Commenting على منشورات القنوات المرتبطة بالجروبات
                    fwd = getattr(event.message, "fwd_from", None)
                    is_channel_post = bool(
                        fwd and (
                            isinstance(getattr(fwd, "from_id", None), types.PeerChannel)
                            or getattr(fwd, "channel_post", None) is not None
                        )
                    )
                    if is_channel_post and fresh_acc.get("disc_comment_enabled"):
                        d_limit = max(1, int(fresh_acc.get("disc_comment_daily_limit") or 15))
                        d_done = await self.db.get_action_count(account_id, "disc_comment")
                        now_ts = time.monotonic()
                        cd_key = (account_id, chat_id)
                        if d_done < d_limit and now_ts >= self._disc_comment_cooldown.get(cd_key, 0.0):
                            tpl = (fresh_acc.get("disc_comment_template") or "").strip()
                            if tpl:
                                self._disc_comment_cooldown[cd_key] = now_ts + 300.0
                                await asyncio.sleep(random.uniform(5.0, 14.0))
                                g_title, g_user = await self._safe_group_info(client, chat_id)
                                _, _, tz_name = detect_location_from_phone(fresh_acc.get("phone") or "")
                                comment_text = render_dynamic_vars(
                                    resolve_spintax(tpl),
                                    g_title,
                                    tz_name,
                                    group_username=g_user,
                                    account_username=str(fresh_acc.get("username") or ""),
                                )
                                await event.reply(comment_text, parse_mode="html")
                                await self.db.inc_action_count(account_id, "disc_comment")
                                return

                    # 2) Sniper Reply بالكلمات المفتاحية داخل الجروبات (بحد يومي صارم)
                    if not fresh_acc.get("sniper_enabled"):
                        return
                    text_raw = (event.raw_text or "").strip().lower()
                    if not text_raw:
                        return
                    sender = await event.get_sender()
                    if not sender or getattr(sender, "bot", False) or int(sender.id) == my_id:
                        return
                    s_limit = max(1, int(fresh_acc.get("sniper_daily_limit") or 10))
                    s_done = await self.db.get_action_count(account_id, "sniper")
                    if s_done >= s_limit:
                        return
                    s_cd_key = (account_id, chat_id, int(sender.id))
                    now_ts = time.monotonic()
                    if now_ts < self._sniper_cooldown.get(s_cd_key, 0.0):
                        return
                    rules = await self.db.list_sniper_rules(account_id)
                    matched_reply: Optional[str] = None
                    for rule in rules:
                        kws = [k.strip().lower() for k in (rule.get("keywords") or "").split(",") if k.strip()]
                        if any(kw in text_raw for kw in kws):
                            matched_reply = rule.get("reply_text") or ""
                            break
                    if matched_reply:
                        self._sniper_cooldown[s_cd_key] = now_ts + 1800.0
                        await asyncio.sleep(random.uniform(3.0, 7.0))
                        g_title, g_user = await self._safe_group_info(client, chat_id)
                        _, _, tz_name = detect_location_from_phone(fresh_acc.get("phone") or "")
                        reply_final = render_dynamic_vars(
                            resolve_spintax(matched_reply),
                            g_title,
                            tz_name,
                            group_username=g_user,
                            account_username=str(fresh_acc.get("username") or ""),
                        )
                        await event.reply(reply_final, parse_mode="html")
                        await self.db.inc_action_count(account_id, "sniper")
                except FloodWaitError as exc:
                    await asyncio.sleep(exc.seconds + 200)
                except Exception as exc:
                    logger.debug("Group engage skipped: %s", exc)

            while True:
                acc = await self.db.get_account(account_id)
                if not acc or not acc["is_running"]:
                    break
                if not await self.db.is_subscription_active(acc["user_id"], settings.developer_ids):
                    await self.db.update_account_fields(account_id, is_running=0)
                    break
                if not is_within_schedule(acc):
                    await self.db.record_pause_seconds(account_id, "schedule", 60)
                    await asyncio.sleep(60)
                    continue

                daily_cap, delay_mult = get_warmup_limits(acc)
                if daily_cap is not None:
                    today_stats = await self.db.get_today_stats(account_id)
                    if int(today_stats.get("sent_count") or 0) >= daily_cap:
                        await self.db.record_pause_seconds(account_id, "warmup", 300)
                        await asyncio.sleep(300)
                        continue

                msg = await self._pick_message(acc)
                if not msg:
                    await asyncio.sleep(15)
                    continue

                targets = await self._resolve_targets(client, acc)
                if not targets:
                    await asyncio.sleep(20)
                    continue
                if acc.get("shuffle_targets", 1) and len(targets) > 1:
                    random.shuffle(targets)

                media_path: Optional[str] = None
                if msg.get("media_file_id"):
                    media_path = await self._download_bot_media(
                        msg["media_file_id"], msg.get("media_type") or "photo", account_id
                    )

                try:
                    post_mode = acc.get("post_mode") or "per_group"
                    for idx, target_id in enumerate(targets):
                        acc = await self.db.get_account(account_id)
                        if not acc or not acc["is_running"]:
                            return
                        if not is_within_schedule(acc):
                            break
                        if daily_cap is not None:
                            today_stats = await self.db.get_today_stats(account_id)
                            if int(today_stats.get("sent_count") or 0) >= daily_cap:
                                break

                        await self._wait_if_prayer_time(acc)
                        await self._send_one(client, acc, my_id, target_id, msg, media_path)

                        if post_mode == "per_group":
                            await asyncio.sleep(self._compute_delay_seconds(acc, delay_mult))
                        else:
                            if idx < len(targets) - 1:
                                await asyncio.sleep(random.uniform(1.5, 3.5) * delay_mult)

                    if post_mode == "after_all":
                        await asyncio.sleep(self._compute_delay_seconds(acc, delay_mult))
                finally:
                    if media_path and os.path.isfile(media_path):
                        try:
                            os.remove(media_path)
                        except OSError:
                            pass

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("Unexpected error in post_loop for account %s: %s", account_id, exc)
            await self.db.record_stat(account_id, "other", str(exc))
            await self.db.update_account_fields(account_id, is_running=0)
        finally:
            if client:
                await client.disconnect()

    async def _story_loop(self, account_id: int) -> None:
        client: Optional[TelegramClient] = None
        try:
            while True:
                acc = await self.db.get_account(account_id)
                if not acc or not acc["is_running"]:
                    break
                if not acc.get("smart_protection") or not is_within_schedule(acc):
                    await asyncio.sleep(30)
                    continue

                if client is None:
                    client = make_telethon_client(acc)
                    await client.connect()
                    if not await client.is_user_authorized():
                        break

                s_min = max(1, int(acc.get("story_min_min") or 5))
                s_max = max(s_min, int(acc.get("story_max_min") or 15))
                wait_sec = random.randint(s_min * 60, s_max * 60)

                try:
                    targets = await self._resolve_targets(client, acc)
                    if targets:
                        sample_group = random.choice(targets)
                        participants = await client.get_participants(sample_group, limit=50)
                        candidates = [
                            u
                            for u in participants
                            if not getattr(u, "bot", False)
                            and not getattr(u, "stories_unavailable", True)
                            and not getattr(u, "stories_hidden", False)
                            and getattr(u, "stories_max_id", None)
                        ]
                        if candidates:
                            chosen = random.choice(candidates)
                            await client(
                                functions.stories.ReadStoriesRequest(
                                    peer=chosen,
                                    max_id=chosen.stories_max_id,
                                )
                            )
                except FloodWaitError as exc:
                    await asyncio.sleep(exc.seconds + 200)
                except Exception:
                    pass

                await asyncio.sleep(wait_sec)
        except asyncio.CancelledError:
            raise
        finally:
            if client:
                await client.disconnect()

    async def _passive_warmup_loop(self, account_id: int) -> None:
        """
        تصفح طبيعي بين الدورات (Passive Warm-up):
        قراءة رسائل القنوات العامة وزيادة مشاهداتها، فتح بروفايلات عشوائية، ومشاهدة استوريهات.
        """
        client: Optional[TelegramClient] = None
        try:
            while True:
                acc = await self.db.get_account(account_id)
                if not acc or not acc["is_running"]:
                    break
                if not acc.get("passive_warmup_enabled") or not is_within_schedule(acc):
                    await asyncio.sleep(30)
                    continue

                if client is None:
                    client = make_telethon_client(acc)
                    await client.connect()
                    if not await client.is_user_authorized():
                        break

                p_min = max(1, int(acc.get("passive_warmup_min_min") or 10))
                p_max = max(p_min, int(acc.get("passive_warmup_max_min") or 25))
                wait_sec = random.randint(p_min * 60, p_max * 60)

                try:
                    raw_chs = (acc.get("passive_warmup_channels") or "").strip()
                    custom_chs = [
                        c.strip()
                        for c in re.split(r"[\s,]+", raw_chs)
                        if c.strip()
                    ]
                    action = random.choice(["channel", "channel", "profile", "story"])

                    if action == "channel":
                        peer = None
                        if custom_chs:
                            peer = random.choice(custom_chs)
                        else:
                            channels = []
                            async for dlg in client.iter_dialogs(limit=60):
                                if dlg.is_channel and not dlg.is_group:
                                    channels.append(dlg.entity)
                            if channels:
                                peer = random.choice(channels)
                        if peer is not None:
                            msgs = await client.get_messages(peer, limit=random.randint(3, 8))
                            ids = [int(m.id) for m in msgs if m and getattr(m, "id", None)]
                            if ids:
                                try:
                                    await client(
                                        functions.messages.GetMessagesViewsRequest(
                                            peer=peer,
                                            id=ids,
                                            increment=True,
                                        )
                                    )
                                except Exception:
                                    pass
                                try:
                                    await client(
                                        functions.messages.ReadHistoryRequest(
                                            peer=peer,
                                            max_id=max(ids),
                                        )
                                    )
                                except Exception:
                                    pass
                                logger.info("Account %s passive-read %d msgs in channel.", account_id, len(ids))
                    else:
                        targets = await self._resolve_targets(client, acc)
                        if targets:
                            sample_group = random.choice(targets)
                            participants = await client.get_participants(sample_group, limit=40)
                            humans = [u for u in participants if not getattr(u, "bot", False)]
                            if humans:
                                chosen = random.choice(humans)
                                if action == "story" and not getattr(chosen, "stories_unavailable", True) and not getattr(chosen, "stories_hidden", False) and getattr(chosen, "stories_max_id", None):
                                    await client(
                                        functions.stories.ReadStoriesRequest(
                                            peer=chosen,
                                            max_id=chosen.stories_max_id,
                                        )
                                    )
                                    logger.info("Account %s passive-viewed story.", account_id)
                                else:
                                    await client(functions.users.GetFullUserRequest(id=chosen))
                                    logger.info("Account %s passive-opened user profile.", account_id)
                except FloodWaitError as exc:
                    await asyncio.sleep(exc.seconds + 200)
                except Exception as exc:
                    logger.debug("Passive warmup step skipped for %s: %s", account_id, exc)

                await asyncio.sleep(wait_sec)
        except asyncio.CancelledError:
            raise
        finally:
            if client:
                await client.disconnect()
