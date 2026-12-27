from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from aiogram import Bot
from telethon import TelegramClient
from telethon.errors import (
    AuthKeyUnregisteredError,
    SessionRevokedError,
    UserDeactivatedBanError,
    UserDeactivatedError,
)
from telethon.sessions import StringSession

from config import settings
from database import Database, parse_iso

logger = logging.getLogger("monitor")


async def check_account_health(acc: dict, check_spambot: bool = True) -> tuple[str, str]:
    """
    يفحص صحة جلسة الحساب وحالته لدى @SpamBot.
    يرجع: (status_code, arabic_message)
      status_code: 'ok' | 'limited' | 'dead' | 'error'
    """
    client = TelegramClient(
        StringSession(acc["session_str"]),
        settings.api_id,
        settings.api_hash,
    )
    try:
        await client.connect()
        if not await client.is_user_authorized():
            return "dead", "الجلسة غير مسجلة أو تم إنهاء صلاحيتها."

        me = await client.get_me()
        if not me:
            return "dead", "تعذر قراءة بيانات الحساب."

        if not check_spambot:
            return "ok", "الجلسة سليمة وتعمل بشكل طبيعي ✅"

        try:
            async with client.conversation("SpamBot", timeout=10) as conv:
                await conv.send_message("/start")
                resp = await conv.get_response()
                txt = (resp.raw_text or "").lower()
                if any(k in txt for k in ("good news", "no limits", "free as a bird", "لا توجد قيود")):
                    return "ok", "الجلسة سليمة ولا توجد قيود من SpamBot ✅"
                if any(k in txt for k in ("limited", "restricted", "spam", "مقيد", "قيود", "blocked")):
                    return "limited", f"تحذير من SpamBot: {(resp.raw_text or '')[:220]}"
                return "ok", "الجلسة سليمة (رد غير محدد من SpamBot)."
        except Exception:
            return "ok", "الجلسة سليمة (تعذر فحص @SpamBot حالياً)."

    except (
        AuthKeyUnregisteredError,
        SessionRevokedError,
        UserDeactivatedError,
        UserDeactivatedBanError,
    ) as exc:
        return "dead", f"تم فصل الجلسة أو تعطيل الحساب: {exc.__class__.__name__}"
    except Exception as exc:
        return "error", f"تعذر إتمام الفحص: {exc}"
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


class BotMonitor:
    """
    مهام المراقبة الدورية في الخلفية:
    1) تذكيرات انتهاء الاشتراك (قبل 24 ساعة وعند الانتهاء).
    2) فحص صحة الجلسات وإرسال تنبيه فوري في حال انقطاع/تقييد أي حساب.
    """

    def __init__(self, db: Database, bot: Bot, worker) -> None:
        self.db = db
        self.bot = bot
        self.worker = worker
        self._tasks: list[asyncio.Task[None]] = []

    def start(self) -> None:
        self._tasks.append(asyncio.create_task(self._subscription_reminder_loop()))
        self._tasks.append(asyncio.create_task(self._health_check_loop()))
        self._tasks.append(asyncio.create_task(self._report_loop()))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        self._tasks.clear()

    async def _subscription_reminder_loop(self) -> None:
        try:
            while True:
                try:
                    await self._run_subscription_reminders()
                except Exception as exc:
                    logger.warning("Reminder loop error: %s", exc)
                await asyncio.sleep(900)  # كل 15 دقيقة
        except asyncio.CancelledError:
            raise

    async def _run_subscription_reminders(self) -> None:
        now = datetime.now(timezone.utc)
        users = await self.db.list_users_for_reminders()
        for u in users:
            uid = int(u["user_id"])
            if uid in settings.developer_ids:
                continue
            exp = parse_iso(u.get("sub_expires_at"))
            if not exp:
                continue
            diff_sec = (exp - now).total_seconds()

            # تنبيه قبل 24 ساعة
            if 0 < diff_sec <= 86400 and not u.get("reminded_24h"):
                hours_left = max(1, int(diff_sec // 3600))
                try:
                    await self.bot.send_message(
                        uid,
                        (
                            f"<blockquote><b>تنبيه قرب انتهاء الاشتراك</b>\n"
                            f"متبقي تقريباً <b>{hours_left} ساعة</b> على انتهاء اشتراكك.\n"
                            f"يمكنك تجديده بكود اشتراك قبل توقف حساباتك.</blockquote>"
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
                await self.db.mark_user_reminded(uid, reminded_24h=1)

            # تنبيه عند الانتهاء
            elif diff_sec <= 0 and not u.get("reminded_expired"):
                try:
                    await self.bot.send_message(
                        uid,
                        (
                            "<blockquote><b>انتهى اشتراكك</b>\n"
                            "تم إيقاف النشر التلقائي مؤقتاً لحين تفعيل كود اشتراك جديد.</blockquote>"
                        ),
                        parse_mode="HTML",
                    )
                except Exception:
                    pass
                await self.db.mark_user_reminded(uid, reminded_expired=1)

    async def _health_check_loop(self) -> None:
        try:
            # ننتظر قليلاً بعد الإقلاع
            await asyncio.sleep(60)
            while True:
                try:
                    interval_min = int(await self.db.get_setting("health_check_minutes", "60"))
                    accounts = await self.db.list_all_accounts()
                    for acc in accounts:
                        status, detail = await check_account_health(acc, check_spambot=False)
                        await self.db.update_account_health(acc["id"], status, detail)
                        if status == "dead":
                            await self.worker.stop_account(acc["id"], mark_db=True)
                            alert_text = (
                                f"<blockquote><b>تنبيه فوري: مشكلة في الجلسة</b>\n"
                                f"الحساب: <b>{acc.get('first_name') or ''}</b> (<code>+{acc.get('phone') or '-'}</code>)\n"
                                f"التفاصيل: {detail}\n"
                                f"تم إيقاف النشر تلقائياً.</blockquote>"
                            )
                            try:
                                await self.bot.send_message(acc["user_id"], alert_text, parse_mode="HTML")
                            except Exception:
                                pass
                            for dev_id in settings.developer_ids:
                                if dev_id != acc["user_id"]:
                                    try:
                                        await self.bot.send_message(dev_id, alert_text, parse_mode="HTML")
                                    except Exception:
                                        pass
                        await asyncio.sleep(2)
                except Exception as exc:
                    logger.warning("Health check loop error: %s", exc)
                    interval_min = 60

                await asyncio.sleep(max(10, interval_min) * 60)
        except asyncio.CancelledError:
            raise

    async def _report_loop(self) -> None:
        """
        يرسل للمستخدم ملخص أداء حساباته يومياً وأسبوعياً بشكل تلقائي.
        """
        try:
            await asyncio.sleep(120)
            while True:
                try:
                    now = datetime.now(timezone.utc)
                    day_stamp = now.strftime("%Y-%m-%d")
                    week_stamp = now.strftime("%Y-W%W")
                    uids = await self.db.list_all_user_ids()
                    for uid in uids:
                        u = await self.db.get_user(uid)
                        if not u or u.get("is_banned"):
                            continue
                        accounts = await self.db.list_user_accounts(uid)
                        if not accounts:
                            continue
                        send_daily = now.hour >= 21 and (u.get("last_daily_report") != day_stamp)
                        send_weekly = now.weekday() == 4 and now.hour >= 20 and (u.get("last_weekly_report") != week_stamp)
                        if send_daily or send_weekly:
                            total_sent = 0
                            total_fail = 0
                            for acc in accounts:
                                st = await self.db.get_today_stats(acc["id"])
                                total_sent += int(st.get("sent_count") or 0)
                                total_fail += int(st.get("slowmode_fail") or 0) + int(st.get("forbidden_fail") or 0) + int(st.get("flood_fail") or 0) + int(st.get("other_fail") or 0)
                            kind_label = "الأسبوعي" if send_weekly else "اليومي"
                            try:
                                await self.bot.send_message(
                                    uid,
                                    (
                                        f"<blockquote><b>ملخص الأداء {kind_label}</b>\n"
                                        f"الحسابات: <b>{len(accounts)}</b>\n"
                                        f"✅ رسائل مرسلة اليوم: <b>{total_sent}</b>\n"
                                        f"❌ محاولات فاشلة اليوم: <b>{total_fail}</b></blockquote>"
                                    ),
                                    parse_mode="HTML",
                                )
                            except Exception:
                                pass
                            if send_daily:
                                await self.db.mark_report_sent(uid, "daily", day_stamp)
                            if send_weekly:
                                await self.db.mark_report_sent(uid, "weekly", week_stamp)
                except Exception as exc:
                    logger.warning("Report loop error: %s", exc)
                await asyncio.sleep(1800)  # كل 30 دقيقة
        except asyncio.CancelledError:
            raise
