from __future__ import annotations

import json
import secrets
import string
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import aiosqlite


DEFAULT_TEXTS: dict[str, tuple[str, str]] = {
    "welcome": (
        "رسالة الترحيب",
        (
            "<blockquote><b>أهلاً بك في بوت النشر التلقائي الذكي</b>\n"
            "يمكنك ربط حساباتك والتحكم في النشر والجروبات والحماية الذكية ومواقيت الصلاة من الأزرار بالأسفل.</blockquote>"
        ),
    ),
    "force_sub": (
        "رسالة الاشتراك الإجباري",
        (
            "<blockquote><b>عذراً! يجب الاشتراك أولاً في القنوات التالية لاستخدام البوت:</b>\n"
            "بعد الاشتراك اضغط على زر <b>تحقق من الاشتراك</b>.</blockquote>"
        ),
    ),
    "sub_expired": (
        "رسالة انتهاء الاشتراك",
        (
            "<blockquote><b>انتهت فترة الاشتراك أو الفترة التجريبية الخاصة بك.</b>\n"
            "يمكنك تفعيل كود اشتراك جديد من القائمة أو التواصل مع المطور.</blockquote>"
        ),
    ),
    "account_limit": (
        "رسالة بلوغ حد الحسابات",
        "<blockquote>لقد وصلت للحد الأقصى المسموح به من الحسابات في باقتك الحالية.</blockquote>",
    ),
    "no_accounts": (
        "رسالة عدم وجود حسابات",
        "<blockquote>لا توجد حسابات مربوطة حالياً. اضغط على <b>ربط حساب</b> للبدء.</blockquote>",
    ),
}

DEFAULT_BUTTONS: dict[str, tuple[str, str, Optional[str]]] = {
    "verify_sub": ("تحقق من الاشتراك", "success", None),
    "link_account": ("ربط حساب", "primary", None),
    "my_accounts": ("حساباتي والتحكم", "primary", None),
    "post_messages": ("رسائل النشر", "primary", None),
    "group_lists": ("فولدرات الجروبات", "primary", None),
    "buy_plan": ("شراء / تجديد باقة ⭐", "success", None),
    "redeem_code": ("تفعيل كود اشتراك", "success", None),
    "my_sub": ("اشتراكي والإحالة", "primary", None),
    "dev_panel": ("لوحة المطور", "danger", None),
    "start_post": ("تشغيل النشر", "success", None),
    "stop_post": ("إيقاف النشر", "danger", None),
    "select_groups": ("تحديد جروبات النشر", "primary", None),
    "select_msg": ("رسائل النشر والتدوير", "primary", None),
    "set_timing": ("المهلة وطريقة النشر", "primary", None),
    "set_schedule": ("الجدولة (ساعات وأيام)", "primary", None),
    "smart_protection": ("الحماية الذكية", "success", None),
    "prayer_pause": ("مواقيت الصلاة", "success", None),
    "auto_join": ("انضمام تلقائي للجروبات", "primary", None),
    "clone_config": ("استنساخ إعدادات حساب", "primary", None),
    "blacklist": ("القائمة السوداء", "danger", None),
    "account_stats": ("تقرير اليوم وفحص الجلسة", "primary", None),
    "account_profile": ("التحكم في الحساب", "primary", None),
    "delete_account": ("حذف الحساب", "danger", None),
    "back_home": ("العودة للرئيسية", "danger", None),
    "link_phone": ("عن طريق الرقم", "primary", None),
    "link_session_str": ("كود Telethon / Pyrogram", "primary", None),
    "link_session_file": ("ملف .session", "success", None),
    "link_tdata": ("ملف tdata (ZIP)", "danger", None),
    "mode_per_group": ("كل جروب بفارق الوقت", "primary", None),
    "mode_after_all": ("كل الجروبات بعد فارق الوقت", "success", None),
    "delay_fixed": ("نشر ثابت", "primary", None),
    "delay_random": ("نشر متغير (عشوائي)", "success", None),
    "unit_seconds": ("ثواني", "primary", None),
    "unit_minutes": ("دقائق", "success", None),
    "unit_hours": ("ساعات", "danger", None),
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def today_str_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def parse_iso(dt_str: Optional[str]) -> Optional[datetime]:
    if not dt_str:
        return None
    try:
        dt = datetime.fromisoformat(dt_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None



DEVICE_FINGERPRINTS: list[tuple[str, str, str]] = [
    ("Samsung Galaxy S24 Ultra", "Android 14", "11.5.2"),
    ("iPhone 15 Pro Max", "iOS 18.1", "11.4.0"),
    ("Google Pixel 9 Pro", "Android 15", "11.5.1"),
    ("Xiaomi 14 Ultra", "Android 14", "11.3.4"),
    ("OnePlus 12", "Android 14", "11.4.2"),
    ("Samsung Galaxy A55", "Android 14", "11.2.9"),
    ("iPhone 14 Pro", "iOS 17.6", "11.1.5"),
    ("Desktop Windows 11", "Windows 11 x64", "5.8.3"),
]


def pick_random_fingerprint() -> tuple[str, str, str]:
    import random
    return random.choice(DEVICE_FINGERPRINTS)


def compute_health_score(acc: dict[str, Any], today_stats: dict[str, Any]) -> int:
    """
    يحسب مؤشر صحة الحساب من 0 إلى 100 بناءً على حالة الجلسة والأخطاء اليومية.
    """
    status = acc.get("health_status") or "unknown"
    if status == "dead":
        return 0
    score = 100
    if status == "limited":
        score -= 40
    elif status == "error":
        score -= 15
    flood = int(today_stats.get("flood_fail") or 0)
    forbidden = int(today_stats.get("forbidden_fail") or 0)
    slow = int(today_stats.get("slowmode_fail") or 0)
    other = int(today_stats.get("other_fail") or 0)
    score -= min(40, flood * 15)
    score -= min(25, forbidden * 4)
    score -= min(10, slow * 1)
    score -= min(15, other * 3)
    return max(0, min(100, score))


class Database:
    def __init__(self, path: str) -> None:
        self.path = path
        self._conn: Optional[aiosqlite.Connection] = None

    async def connect(self) -> None:
        self._conn = await aiosqlite.connect(self.path)
        self._conn.row_factory = aiosqlite.Row
        await self._init_schema()

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    @property
    def conn(self) -> aiosqlite.Connection:
        if not self._conn:
            raise RuntimeError("Database is not connected.")
        return self._conn

    async def _init_schema(self) -> None:
        await self.conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS plans (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                max_accounts INTEGER NOT NULL DEFAULT 1,
                allow_smart_protection INTEGER NOT NULL DEFAULT 0,
                allow_spintax INTEGER NOT NULL DEFAULT 1,
                default_days INTEGER NOT NULL DEFAULT 30,
                price_stars INTEGER NOT NULL DEFAULT 50,
                price_text TEXT NOT NULL DEFAULT '100 ج.م'
            );

            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY,
                username TEXT,
                first_name TEXT,
                max_accounts INTEGER,
                plan_id INTEGER,
                sub_expires_at TEXT,
                is_banned INTEGER DEFAULT 0,
                referred_by INTEGER,
                referral_rewarded INTEGER DEFAULT 0,
                referral_count INTEGER DEFAULT 0,
                reminded_24h INTEGER DEFAULT 0,
                reminded_expired INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS force_sub_channels (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                invite_link TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS bot_texts (
                key TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                text_html TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS button_styles (
                btn_key TEXT PRIMARY KEY,
                label TEXT NOT NULL,
                style TEXT,
                icon_custom_emoji_id TEXT
            );

            CREATE TABLE IF NOT EXISTS redeem_codes (
                code TEXT PRIMARY KEY,
                days INTEGER NOT NULL,
                max_uses INTEGER NOT NULL,
                used_count INTEGER DEFAULT 0,
                max_accounts INTEGER,
                plan_id INTEGER,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS code_redemptions (
                code TEXT NOT NULL,
                user_id INTEGER NOT NULL,
                redeemed_at TEXT NOT NULL,
                PRIMARY KEY (code, user_id)
            );

            CREATE TABLE IF NOT EXISTS post_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                text_html TEXT NOT NULL,
                media_file_id TEXT,
                media_type TEXT,
                buttons_json TEXT DEFAULT '[]',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS group_lists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                group_ids_json TEXT DEFAULT '[]',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS blacklisted_groups (
                account_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                title TEXT DEFAULT '',
                reason TEXT DEFAULT '',
                created_at TEXT NOT NULL,
                PRIMARY KEY (account_id, chat_id)
            );

            CREATE TABLE IF NOT EXISTS accounts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                tg_user_id INTEGER,
                phone TEXT,
                first_name TEXT,
                username TEXT,
                session_str TEXT NOT NULL,
                selected_groups_mode TEXT DEFAULT 'all',
                selected_groups_json TEXT DEFAULT '[]',
                selected_group_list_id INTEGER,
                selected_message_id INTEGER,
                selected_message_ids_json TEXT DEFAULT '[]',
                msg_rotation_mode TEXT DEFAULT 'cycle',
                post_mode TEXT DEFAULT 'per_group',
                delay_type TEXT DEFAULT 'fixed',
                delay_unit TEXT DEFAULT 'seconds',
                delay_min INTEGER DEFAULT 30,
                delay_max INTEGER DEFAULT 60,
                smart_protection INTEGER DEFAULT 0,
                smart_skip INTEGER DEFAULT 0,
                delete_prev_msg INTEGER DEFAULT 0,
                auto_reaction INTEGER DEFAULT 0,
                auto_reply_enabled INTEGER DEFAULT 0,
                auto_reply_text TEXT DEFAULT '',
                auto_reply_cooldown_min INTEGER DEFAULT 60,
                warmup_enabled INTEGER DEFAULT 0,
                warmup_started_at TEXT,
                schedule_enabled INTEGER DEFAULT 0,
                active_start_hour INTEGER DEFAULT 10,
                active_end_hour INTEGER DEFAULT 23,
                active_days_json TEXT DEFAULT '[0,1,2,3,4,5,6]',
                story_min_min INTEGER DEFAULT 5,
                story_max_min INTEGER DEFAULT 15,
                prayer_pause INTEGER DEFAULT 1,
                health_status TEXT DEFAULT 'unknown',
                health_detail TEXT DEFAULT '',
                last_health_check TEXT,
                is_running INTEGER DEFAULT 0,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS last_sent_messages (
                account_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                message_id INTEGER NOT NULL,
                sent_at TEXT NOT NULL,
                PRIMARY KEY (account_id, chat_id)
            );

            CREATE TABLE IF NOT EXISTS payment_requests (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                plan_id INTEGER NOT NULL,
                method TEXT NOT NULL,
                proof_file_id TEXT,
                status TEXT DEFAULT 'pending',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS group_stats (
                account_id INTEGER NOT NULL,
                chat_id INTEGER NOT NULL,
                title TEXT DEFAULT '',
                sent_count INTEGER DEFAULT 0,
                fail_count INTEGER DEFAULT 0,
                PRIMARY KEY (account_id, chat_id)
            );

            CREATE TABLE IF NOT EXISTS support_tickets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                message_text TEXT NOT NULL,
                status TEXT DEFAULT 'open',
                admin_reply TEXT DEFAULT '',
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sniper_rules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id INTEGER NOT NULL,
                keywords TEXT NOT NULL,
                reply_text TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS action_daily_counts (
                account_id INTEGER NOT NULL,
                action_type TEXT NOT NULL,
                date_str TEXT NOT NULL,
                count INTEGER DEFAULT 0,
                PRIMARY KEY (account_id, action_type, date_str)
            );

            CREATE TABLE IF NOT EXISTS posting_stats (
                account_id INTEGER NOT NULL,
                date_str TEXT NOT NULL,
                sent_count INTEGER DEFAULT 0,
                slowmode_fail INTEGER DEFAULT 0,
                forbidden_fail INTEGER DEFAULT 0,
                flood_fail INTEGER DEFAULT 0,
                other_fail INTEGER DEFAULT 0,
                last_error TEXT DEFAULT '',
                last_error_at TEXT,
                PRIMARY KEY (account_id, date_str)
            );
            """
        )

        await self._safe_add_columns()

        await self.conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('default_max_accounts', '5')"
        )
        await self.conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('trial_hours', '24')"
        )
        await self.conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('referral_reward_hours', '24')"
        )
        await self.conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('health_check_minutes', '60')"
        )
        await self.conn.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES ('payment_instructions', 'حول المبلغ على فودافون كاش / انستاباي / USDT ثم أرسل صورة الإيصال هنا.')"
        )

        default_plans = [
            ("برونزية", 1, 0, 1, 30),
            ("فضية", 3, 1, 1, 30),
            ("ذهبية", 10, 1, 1, 30),
        ]
        for name, max_acc, allow_smart, allow_spin, days in default_plans:
            await self.conn.execute(
                "INSERT OR IGNORE INTO plans (name, max_accounts, allow_smart_protection, allow_spintax, default_days) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, max_acc, allow_smart, allow_spin, days),
            )

        for key, (label, text_html) in DEFAULT_TEXTS.items():
            await self.conn.execute(
                "INSERT OR IGNORE INTO bot_texts (key, label, text_html) VALUES (?, ?, ?)",
                (key, label, text_html),
            )

        for btn_key, (label, style, icon_id) in DEFAULT_BUTTONS.items():
            await self.conn.execute(
                "INSERT OR IGNORE INTO button_styles (btn_key, label, style, icon_custom_emoji_id) VALUES (?, ?, ?, ?)",
                (btn_key, label, style, icon_id),
            )

        await self.conn.commit()

    async def _safe_add_columns(self) -> None:
        migrations = [
            ("users", "plan_id", "INTEGER"),
            ("users", "referred_by", "INTEGER"),
            ("users", "referral_rewarded", "INTEGER DEFAULT 0"),
            ("users", "referral_count", "INTEGER DEFAULT 0"),
            ("users", "reminded_24h", "INTEGER DEFAULT 0"),
            ("users", "reminded_expired", "INTEGER DEFAULT 0"),
            ("users", "lang", "TEXT DEFAULT 'ar'"),
            ("users", "last_daily_report", "TEXT DEFAULT ''"),
            ("users", "last_weekly_report", "TEXT DEFAULT ''"),
            ("group_lists", "message_id", "INTEGER"),
            ("accounts", "device_model", "TEXT DEFAULT ''"),
            ("accounts", "system_version", "TEXT DEFAULT ''"),
            ("accounts", "app_version", "TEXT DEFAULT ''"),
            ("accounts", "typing_sim", "INTEGER DEFAULT 1"),
            ("accounts", "preflight_check", "INTEGER DEFAULT 1"),
            ("accounts", "auto_mark_read", "INTEGER DEFAULT 0"),
            ("posting_stats", "prayer_pause_sec", "INTEGER DEFAULT 0"),
            ("posting_stats", "schedule_pause_sec", "INTEGER DEFAULT 0"),
            ("posting_stats", "warmup_pause_sec", "INTEGER DEFAULT 0"),
            ("redeem_codes", "plan_id", "INTEGER"),
            ("post_messages", "buttons_json", "TEXT DEFAULT '[]'"),
            ("accounts", "selected_group_list_id", "INTEGER"),
            ("accounts", "selected_message_ids_json", "TEXT DEFAULT '[]'"),
            ("accounts", "msg_rotation_mode", "TEXT DEFAULT 'cycle'"),
            ("accounts", "smart_skip", "INTEGER DEFAULT 0"),
            ("accounts", "delete_prev_msg", "INTEGER DEFAULT 0"),
            ("accounts", "auto_reaction", "INTEGER DEFAULT 0"),
            ("accounts", "auto_reply_enabled", "INTEGER DEFAULT 0"),
            ("accounts", "auto_reply_text", "TEXT DEFAULT ''"),
            ("accounts", "auto_reply_cooldown_min", "INTEGER DEFAULT 60"),
            ("plans", "price_stars", "INTEGER DEFAULT 50"),
            ("plans", "price_text", "TEXT DEFAULT '100 ج.م'"),
            ("accounts", "warmup_enabled", "INTEGER DEFAULT 0"),
            ("accounts", "warmup_started_at", "TEXT"),
            ("accounts", "schedule_enabled", "INTEGER DEFAULT 0"),
            ("accounts", "active_start_hour", "INTEGER DEFAULT 10"),
            ("accounts", "active_end_hour", "INTEGER DEFAULT 23"),
            ("accounts", "active_days_json", "TEXT DEFAULT '[0,1,2,3,4,5,6]'"),
            ("accounts", "health_status", "TEXT DEFAULT 'unknown'"),
            ("accounts", "health_detail", "TEXT DEFAULT ''"),
            ("accounts", "last_health_check", "TEXT"),
            ("accounts", "msg_gap_enabled", "INTEGER DEFAULT 0"),
            ("accounts", "msg_gap_count", "INTEGER DEFAULT 20"),
            ("accounts", "jitter_enabled", "INTEGER DEFAULT 0"),
            ("accounts", "jitter_mode", "TEXT DEFAULT 'gaussian'"),
            ("accounts", "jitter_sigma_pct", "INTEGER DEFAULT 25"),
            ("accounts", "shuffle_targets", "INTEGER DEFAULT 1"),
            ("accounts", "scroll_read_sim", "INTEGER DEFAULT 1"),
            ("accounts", "watermark_enabled", "INTEGER DEFAULT 0"),
            ("accounts", "watermark_template", "TEXT DEFAULT '{group_name} | {account_username}'"),
            ("accounts", "sniper_enabled", "INTEGER DEFAULT 0"),
            ("accounts", "sniper_daily_limit", "INTEGER DEFAULT 10"),
            ("accounts", "disc_comment_enabled", "INTEGER DEFAULT 0"),
            ("accounts", "disc_comment_template", "TEXT DEFAULT '{رائع|ممتاز|بالتوفيق|شكراً على المشاركة}'"),
            ("accounts", "disc_comment_daily_limit",
            "passive_warmup_enabled",
            "passive_warmup_min_min",
            "passive_warmup_max_min",
            "passive_warmup_channels", "INTEGER DEFAULT 15"),
            ("accounts", "passive_warmup_enabled", "INTEGER DEFAULT 0"),
            ("accounts", "passive_warmup_min_min", "INTEGER DEFAULT 10"),
            ("accounts", "passive_warmup_max_min", "INTEGER DEFAULT 25"),
            ("accounts", "passive_warmup_channels", "TEXT DEFAULT ''"),
        ]
        for table, col, col_type in migrations:
            try:
                await self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}")
            except Exception:
                pass

    # -------------------------- Settings --------------------------
    async def get_setting(self, key: str, default: str = "") -> str:
        cur = await self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,))
        row = await cur.fetchone()
        return row["value"] if row else default

    async def set_setting(self, key: str, value: str) -> None:
        await self.conn.execute(
            "INSERT INTO settings (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
        await self.conn.commit()

    # -------------------------- Plans --------------------------
    async def list_plans(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM plans ORDER BY max_accounts ASC")
        return [dict(r) for r in await cur.fetchall()]

    async def get_plan(self, plan_id: Optional[int]) -> Optional[dict[str, Any]]:
        if not plan_id:
            return None
        cur = await self.conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def create_plan(
        self,
        name: str,
        max_accounts: int,
        allow_smart: bool = True,
        allow_spintax: bool = True,
        default_days: int = 30,
    ) -> int:
        cur = await self.conn.execute(
            "INSERT OR REPLACE INTO plans (name, max_accounts, allow_smart_protection, allow_spintax, default_days) "
            "VALUES (?, ?, ?, ?, ?)",
            (name.strip(), max_accounts, 1 if allow_smart else 0, 1 if allow_spintax else 0, default_days),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    # -------------------------- Bot Texts --------------------------
    async def get_text(self, key: str) -> str:
        cur = await self.conn.execute("SELECT text_html FROM bot_texts WHERE key = ?", (key,))
        row = await cur.fetchone()
        if row:
            return row["text_html"]
        return DEFAULT_TEXTS.get(key, (key, ""))[1]

    async def list_texts(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute("SELECT key, label, text_html FROM bot_texts ORDER BY key")
        return [dict(r) for r in await cur.fetchall()]

    async def update_text(self, key: str, text_html: str) -> None:
        await self.conn.execute("UPDATE bot_texts SET text_html = ? WHERE key = ?", (text_html, key))
        await self.conn.commit()

    # -------------------------- Button Styles --------------------------
    async def get_button_style(self, btn_key: str) -> dict[str, Any]:
        cur = await self.conn.execute(
            "SELECT btn_key, label, style, icon_custom_emoji_id FROM button_styles WHERE btn_key = ?",
            (btn_key,),
        )
        row = await cur.fetchone()
        if row:
            return dict(row)
        label, style, icon_id = DEFAULT_BUTTONS.get(btn_key, (btn_key, "primary", None))
        return {"btn_key": btn_key, "label": label, "style": style, "icon_custom_emoji_id": icon_id}

    async def list_buttons(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT btn_key, label, style, icon_custom_emoji_id FROM button_styles ORDER BY btn_key"
        )
        return [dict(r) for r in await cur.fetchall()]

    async def update_button_emoji(self, btn_key: str, emoji_id: Optional[str]) -> None:
        await self.conn.execute(
            "UPDATE button_styles SET icon_custom_emoji_id = ? WHERE btn_key = ?",
            (emoji_id, btn_key),
        )
        await self.conn.commit()

    async def update_button_color(self, btn_key: str, style: Optional[str]) -> None:
        await self.conn.execute(
            "UPDATE button_styles SET style = ? WHERE btn_key = ?", (style, btn_key)
        )
        await self.conn.commit()

    # -------------------------- Force Sub --------------------------
    async def list_force_sub_channels(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT id, channel_id, title, invite_link FROM force_sub_channels ORDER BY id"
        )
        return [dict(r) for r in await cur.fetchall()]

    async def add_force_sub_channel(self, channel_id: str, title: str, invite_link: str) -> None:
        await self.conn.execute(
            "INSERT OR REPLACE INTO force_sub_channels (channel_id, title, invite_link) VALUES (?, ?, ?)",
            (channel_id, title, invite_link),
        )
        await self.conn.commit()

    async def remove_force_sub_channel(self, row_id: int) -> None:
        await self.conn.execute("DELETE FROM force_sub_channels WHERE id = ?", (row_id,))
        await self.conn.commit()

    # -------------------------- Users, Referrals & Subscriptions --------------------------
    async def get_user(self, user_id: int) -> Optional[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def ensure_user(
        self,
        user_id: int,
        username: str | None,
        first_name: str | None,
        referred_by: Optional[int] = None,
    ) -> dict[str, Any]:
        cur = await self.conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        row = await cur.fetchone()
        if row:
            await self.conn.execute(
                "UPDATE users SET username = ?, first_name = ? WHERE user_id = ?",
                (username or "", first_name or "", user_id),
            )
            await self.conn.commit()
            return dict(row)

        trial_hours = int(await self.get_setting("trial_hours", "24"))
        expires = (datetime.now(timezone.utc) + timedelta(hours=max(0, trial_hours))).isoformat()
        valid_ref = referred_by if (referred_by and referred_by != user_id) else None
        await self.conn.execute(
            "INSERT INTO users (user_id, username, first_name, max_accounts, plan_id, sub_expires_at, referred_by, created_at) "
            "VALUES (?, ?, ?, NULL, NULL, ?, ?, ?)",
            (user_id, username or "", first_name or "", expires, valid_ref, utc_now_iso()),
        )
        await self.conn.commit()
        cur = await self.conn.execute("SELECT * FROM users WHERE user_id = ?", (user_id,))
        return dict(await cur.fetchone())

    async def grant_referral_reward_if_eligible(self, user_id: int) -> Optional[tuple[int, int]]:
        u = await self.get_user(user_id)
        if not u or not u.get("referred_by") or u.get("referral_rewarded"):
            return None
        ref_id = int(u["referred_by"])
        if not await self.get_user(ref_id):
            return None
        reward_hours = int(await self.get_setting("referral_reward_hours", "24"))
        await self.conn.execute("UPDATE users SET referral_rewarded = 1 WHERE user_id = ?", (user_id,))
        await self.extend_user_hours(ref_id, reward_hours)
        await self.conn.execute(
            "UPDATE users SET referral_count = referral_count + 1 WHERE user_id = ?", (ref_id,)
        )
        await self.conn.commit()
        return ref_id, reward_hours

    async def extend_user_hours(self, user_id: int, hours: int) -> Optional[datetime]:
        u = await self.get_user(user_id)
        if not u:
            return None
        now = datetime.now(timezone.utc)
        cur_exp = parse_iso(u.get("sub_expires_at"))
        base = cur_exp if (cur_exp and cur_exp > now) else now
        new_exp = base + timedelta(hours=hours)
        await self.conn.execute(
            "UPDATE users SET sub_expires_at = ?, reminded_24h = 0, reminded_expired = 0 WHERE user_id = ?",
            (new_exp.isoformat(), user_id),
        )
        await self.conn.commit()
        return new_exp

    async def extend_user_days(self, user_id: int, days: int) -> Optional[datetime]:
        return await self.extend_user_hours(user_id, days * 24)

    async def set_user_max_accounts(self, user_id: int, max_accounts: int) -> None:
        await self.conn.execute(
            "UPDATE users SET max_accounts = ? WHERE user_id = ?", (max(1, max_accounts), user_id)
        )
        await self.conn.commit()

    async def set_user_plan(self, user_id: int, plan_id: Optional[int]) -> None:
        await self.conn.execute("UPDATE users SET plan_id = ? WHERE user_id = ?", (plan_id, user_id))
        await self.conn.commit()

    async def set_user_banned(self, user_id: int, banned: bool) -> None:
        await self.conn.execute(
            "UPDATE users SET is_banned = ? WHERE user_id = ?", (1 if banned else 0, user_id)
        )
        await self.conn.commit()

    async def mark_user_reminded(
        self,
        user_id: int,
        reminded_24h: Optional[int] = None,
        reminded_expired: Optional[int] = None,
    ) -> None:
        if reminded_24h is not None:
            await self.conn.execute(
                "UPDATE users SET reminded_24h = ? WHERE user_id = ?", (reminded_24h, user_id)
            )
        if reminded_expired is not None:
            await self.conn.execute(
                "UPDATE users SET reminded_expired = ? WHERE user_id = ?", (reminded_expired, user_id)
            )
        await self.conn.commit()

    async def list_users_for_reminders(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT user_id, sub_expires_at, reminded_24h, reminded_expired FROM users WHERE is_banned = 0"
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_user_max_accounts(self, user_id: int) -> int:
        u = await self.get_user(user_id)
        if u and u.get("max_accounts") is not None:
            return int(u["max_accounts"])
        if u and u.get("plan_id"):
            plan = await self.get_plan(u["plan_id"])
            if plan:
                return int(plan["max_accounts"])
        return int(await self.get_setting("default_max_accounts", "5"))

    async def user_allows_smart_protection(self, user_id: int, dev_ids: frozenset[int]) -> bool:
        if user_id in dev_ids:
            return True
        u = await self.get_user(user_id)
        if u and u.get("plan_id"):
            plan = await self.get_plan(u["plan_id"])
            if plan is not None:
                return bool(plan["allow_smart_protection"])
        return True

    async def is_subscription_active(self, user_id: int, dev_ids: frozenset[int]) -> bool:
        if user_id in dev_ids:
            return True
        cur = await self.conn.execute(
            "SELECT sub_expires_at, is_banned FROM users WHERE user_id = ?", (user_id,)
        )
        row = await cur.fetchone()
        if not row or row["is_banned"]:
            return False
        exp = parse_iso(row["sub_expires_at"])
        return bool(exp and exp > datetime.now(timezone.utc))

    async def list_all_user_ids(self) -> list[int]:
        cur = await self.conn.execute("SELECT user_id FROM users")
        return [int(r["user_id"]) for r in await cur.fetchall()]

    async def get_stats(self) -> dict[str, int]:
        users = (await (await self.conn.execute("SELECT COUNT(*) AS c FROM users")).fetchone())["c"]
        accounts = (await (await self.conn.execute("SELECT COUNT(*) AS c FROM accounts")).fetchone())["c"]
        running = (await (await self.conn.execute("SELECT COUNT(*) AS c FROM accounts WHERE is_running = 1")).fetchone())["c"]
        codes = (await (await self.conn.execute("SELECT COUNT(*) AS c FROM redeem_codes")).fetchone())["c"]
        today_sent = (
            await (
                await self.conn.execute(
                    "SELECT COALESCE(SUM(sent_count), 0) AS s FROM posting_stats WHERE date_str = ?",
                    (today_str_utc(),),
                )
            ).fetchone()
        )["s"]
        return {
            "users": users,
            "accounts": accounts,
            "running": running,
            "codes": codes,
            "today_sent": int(today_sent or 0),
        }

    # -------------------------- Redeem Codes --------------------------
    async def create_redeem_code(
        self,
        days: int,
        max_uses: int,
        max_accounts: Optional[int] = None,
        custom_code: Optional[str] = None,
        plan_id: Optional[int] = None,
    ) -> str:
        if custom_code:
            code = custom_code.strip().upper()
        else:
            alphabet = string.ascii_uppercase + string.digits
            p1 = "".join(secrets.choice(alphabet) for _ in range(4))
            p2 = "".join(secrets.choice(alphabet) for _ in range(4))
            code = f"VIP-{p1}-{p2}"
        await self.conn.execute(
            "INSERT INTO redeem_codes (code, days, max_uses, used_count, max_accounts, plan_id, created_at) "
            "VALUES (?, ?, ?, 0, ?, ?, ?)",
            (code, days, max_uses, max_accounts, plan_id, utc_now_iso()),
        )
        await self.conn.commit()
        return code

    async def list_redeem_codes(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM redeem_codes ORDER BY created_at DESC LIMIT 30")
        return [dict(r) for r in await cur.fetchall()]

    async def delete_redeem_code(self, code: str) -> None:
        await self.conn.execute("DELETE FROM redeem_codes WHERE code = ?", (code.upper(),))
        await self.conn.commit()

    async def redeem_code(self, user_id: int, raw_code: str) -> tuple[bool, str]:
        code = raw_code.strip().upper()
        cur = await self.conn.execute("SELECT * FROM redeem_codes WHERE code = ?", (code,))
        row = await cur.fetchone()
        if not row:
            return False, "الكود غير صحيح أو غير موجود."
        if int(row["used_count"]) >= int(row["max_uses"]):
            return False, "انتهى عدد الاستخدامات المسموح به لهذا الكود."
        cur2 = await self.conn.execute(
            "SELECT 1 FROM code_redemptions WHERE code = ? AND user_id = ?", (code, user_id)
        )
        if await cur2.fetchone():
            return False, "لقد استخدمت هذا الكود من قبل."

        new_exp = await self.extend_user_days(user_id, int(row["days"]))
        if row["max_accounts"] is not None:
            await self.set_user_max_accounts(user_id, int(row["max_accounts"]))
        if row["plan_id"] is not None:
            await self.set_user_plan(user_id, int(row["plan_id"]))

        await self.conn.execute("UPDATE redeem_codes SET used_count = used_count + 1 WHERE code = ?", (code,))
        await self.conn.execute(
            "INSERT INTO code_redemptions (code, user_id, redeemed_at) VALUES (?, ?, ?)",
            (code, user_id, utc_now_iso()),
        )
        await self.conn.commit()
        plan_txt = ""
        if row["plan_id"]:
            plan = await self.get_plan(int(row["plan_id"]))
            if plan:
                plan_txt = f" | الباقة: <b>{plan['name']}</b>"
        extra = f" | حد الحسابات: {row['max_accounts']}" if row["max_accounts"] else ""
        exp_str = new_exp.strftime("%Y-%m-%d %H:%M UTC") if new_exp else "-"
        return True, (
            f"تم تفعيل الكود بنجاح ✅\nتمت إضافة <b>{row['days']} يوم</b>{plan_txt}{extra}\n"
            f"ينتهي اشتراكك في: <code>{exp_str}</code>"
        )

    # -------------------------- Messages + URL Buttons --------------------------
    async def add_message(
        self,
        user_id: int,
        title: str,
        text_html: str,
        media_file_id: Optional[str] = None,
        media_type: Optional[str] = None,
        buttons: Optional[list[dict[str, str]]] = None,
    ) -> int:
        cur = await self.conn.execute(
            "INSERT INTO post_messages (user_id, title, text_html, media_file_id, media_type, buttons_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, title, text_html, media_file_id, media_type, json.dumps(buttons or []), utc_now_iso()),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def update_message_buttons(self, user_id: int, msg_id: int, buttons: list[dict[str, str]]) -> None:
        await self.conn.execute(
            "UPDATE post_messages SET buttons_json = ? WHERE id = ? AND user_id = ?",
            (json.dumps(buttons), msg_id, user_id),
        )
        await self.conn.commit()

    async def list_messages(self, user_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM post_messages WHERE user_id = ? ORDER BY id DESC", (user_id,)
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_message(self, msg_id: int) -> Optional[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM post_messages WHERE id = ?", (msg_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def delete_message(self, user_id: int, msg_id: int) -> None:
        await self.conn.execute("DELETE FROM post_messages WHERE id = ? AND user_id = ?", (msg_id, user_id))
        await self.conn.commit()

    @staticmethod
    def decode_buttons(msg: dict[str, Any]) -> list[dict[str, str]]:
        try:
            data = json.loads(msg.get("buttons_json") or "[]")
            return [b for b in data if isinstance(b, dict) and b.get("text") and b.get("url")]
        except Exception:
            return []

    # -------------------------- Group Lists (Folders) --------------------------
    async def create_group_list(self, user_id: int, name: str, group_ids: list[int]) -> int:
        cur = await self.conn.execute(
            "INSERT INTO group_lists (user_id, name, group_ids_json, created_at) VALUES (?, ?, ?, ?)",
            (user_id, name.strip(), json.dumps(group_ids), utc_now_iso()),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def list_group_lists(self, user_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM group_lists WHERE user_id = ? ORDER BY id DESC", (user_id,)
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_group_list(self, list_id: Optional[int]) -> Optional[dict[str, Any]]:
        if not list_id:
            return None
        cur = await self.conn.execute("SELECT * FROM group_lists WHERE id = ?", (list_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def delete_group_list(self, user_id: int, list_id: int) -> None:
        await self.conn.execute(
            "DELETE FROM group_lists WHERE id = ? AND user_id = ?", (list_id, user_id)
        )
        await self.conn.commit()

    @staticmethod
    def decode_list_group_ids(glist: dict[str, Any]) -> list[int]:
        try:
            return [int(x) for x in json.loads(glist.get("group_ids_json") or "[]")]
        except Exception:
            return []

    # -------------------------- Auto-Blacklist --------------------------
    async def blacklist_group(self, account_id: int, chat_id: int, title: str, reason: str) -> None:
        await self.conn.execute(
            "INSERT OR REPLACE INTO blacklisted_groups (account_id, chat_id, title, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (account_id, chat_id, title[:80], reason[:120], utc_now_iso()),
        )
        # إزالة الجروب من قائمة الجروبات المحددة تلقائياً
        acc = await self.get_account(account_id)
        if acc and acc.get("selected_groups_mode") == "selected":
            cur_groups = self.decode_groups(acc)
            if chat_id in cur_groups:
                cur_groups.remove(chat_id)
                await self.update_account_fields(
                    account_id, selected_groups_json=json.dumps(cur_groups)
                )
        await self.conn.commit()

    async def list_blacklisted_groups(self, account_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM blacklisted_groups WHERE account_id = ? ORDER BY created_at DESC",
            (account_id,),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_blacklisted_ids(self, account_id: int) -> set[int]:
        cur = await self.conn.execute(
            "SELECT chat_id FROM blacklisted_groups WHERE account_id = ?", (account_id,)
        )
        return {int(r["chat_id"]) for r in await cur.fetchall()}

    async def remove_from_blacklist(self, account_id: int, chat_id: int) -> None:
        await self.conn.execute(
            "DELETE FROM blacklisted_groups WHERE account_id = ? AND chat_id = ?",
            (account_id, chat_id),
        )
        await self.conn.commit()

    # -------------------------- Accounts --------------------------
    async def count_user_accounts(self, user_id: int) -> int:
        cur = await self.conn.execute("SELECT COUNT(*) AS c FROM accounts WHERE user_id = ?", (user_id,))
        return int((await cur.fetchone())["c"])

    async def add_account(
        self,
        user_id: int,
        tg_user_id: int,
        phone: str,
        first_name: str,
        username: str,
        session_str: str,
    ) -> int:
        cur = await self.conn.execute(
            """
            INSERT INTO accounts (user_id, tg_user_id, phone, first_name, username, session_str, device_model, system_version, app_version, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (user_id, tg_user_id, phone, first_name, username, session_str, *pick_random_fingerprint(), utc_now_iso()),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def list_user_accounts(self, user_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM accounts WHERE user_id = ? ORDER BY id DESC", (user_id,)
        )
        return [dict(r) for r in await cur.fetchall()]

    async def list_all_accounts(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM accounts")
        return [dict(r) for r in await cur.fetchall()]

    async def list_running_accounts(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM accounts WHERE is_running = 1")
        return [dict(r) for r in await cur.fetchall()]

    async def get_account(self, account_id: int, user_id: Optional[int] = None) -> Optional[dict[str, Any]]:
        if user_id is not None:
            cur = await self.conn.execute(
                "SELECT * FROM accounts WHERE id = ? AND user_id = ?", (account_id, user_id)
            )
        else:
            cur = await self.conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def update_account_fields(self, account_id: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields.keys())
        vals = list(fields.values()) + [account_id]
        await self.conn.execute(f"UPDATE accounts SET {cols} WHERE id = ?", vals)
        await self.conn.commit()

    async def clone_account_config(self, source_account_id: int, target_account_id: int, user_id: int) -> bool:
        src = await self.get_account(source_account_id, user_id)
        dst = await self.get_account(target_account_id, user_id)
        if not src or not dst:
            return False
        copy_fields = (
            "selected_groups_mode",
            "selected_groups_json",
            "selected_group_list_id",
            "selected_message_id",
            "selected_message_ids_json",
            "msg_rotation_mode",
            "post_mode",
            "delay_type",
            "delay_unit",
            "delay_min",
            "delay_max",
            "smart_protection",
            "smart_skip",
            "delete_prev_msg",
            "warmup_enabled",
            "warmup_started_at",
            "schedule_enabled",
            "active_start_hour",
            "active_end_hour",
            "active_days_json",
            "story_min_min",
            "story_max_min",
            "prayer_pause",
            "msg_gap_enabled",
            "msg_gap_count",
            "jitter_enabled",
            "jitter_mode",
            "jitter_sigma_pct",
            "shuffle_targets",
            "scroll_read_sim",
            "watermark_enabled",
            "watermark_template",
            "sniper_enabled",
            "sniper_daily_limit",
            "disc_comment_enabled",
            "disc_comment_template",
            "disc_comment_daily_limit",
        )
        payload = {k: src.get(k) for k in copy_fields}
        await self.update_account_fields(target_account_id, **payload)
        return True

    async def update_account_health(self, account_id: int, status: str, detail: str) -> None:
        await self.conn.execute(
            "UPDATE accounts SET health_status = ?, health_detail = ?, last_health_check = ? WHERE id = ?",
            (status, detail[:300], utc_now_iso(), account_id),
        )
        await self.conn.commit()

    async def delete_account(self, account_id: int, user_id: int) -> None:
        await self.conn.execute("DELETE FROM accounts WHERE id = ? AND user_id = ?", (account_id, user_id))
        await self.conn.execute("DELETE FROM last_sent_messages WHERE account_id = ?", (account_id,))
        await self.conn.execute("DELETE FROM posting_stats WHERE account_id = ?", (account_id,))
        await self.conn.execute("DELETE FROM blacklisted_groups WHERE account_id = ?", (account_id,))
        await self.conn.execute("DELETE FROM sniper_rules WHERE account_id = ?", (account_id,))
        await self.conn.execute("DELETE FROM action_daily_counts WHERE account_id = ?", (account_id,))
        await self.conn.commit()

    # -------------------------- Last Sent Messages --------------------------
    async def get_last_sent_message_id(self, account_id: int, chat_id: int) -> Optional[int]:
        cur = await self.conn.execute(
            "SELECT message_id FROM last_sent_messages WHERE account_id = ? AND chat_id = ?",
            (account_id, chat_id),
        )
        row = await cur.fetchone()
        return int(row["message_id"]) if row else None

    async def set_last_sent_message_id(self, account_id: int, chat_id: int, message_id: int) -> None:
        await self.conn.execute(
            "INSERT INTO last_sent_messages (account_id, chat_id, message_id, sent_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(account_id, chat_id) DO UPDATE SET message_id = excluded.message_id, sent_at = excluded.sent_at",
            (account_id, chat_id, message_id, utc_now_iso()),
        )
        await self.conn.commit()

    # -------------------------- Posting Stats --------------------------
    async def _ensure_stat_row(self, account_id: int, date_str: str) -> None:
        await self.conn.execute(
            "INSERT OR IGNORE INTO posting_stats (account_id, date_str) VALUES (?, ?)",
            (account_id, date_str),
        )

    async def record_stat(self, account_id: int, kind: str, error_text: str = "") -> None:
        d = today_str_utc()
        await self._ensure_stat_row(account_id, d)
        col_map = {
            "sent": "sent_count",
            "slowmode": "slowmode_fail",
            "forbidden": "forbidden_fail",
            "flood": "flood_fail",
            "other": "other_fail",
        }
        col = col_map.get(kind, "other_fail")
        if error_text:
            await self.conn.execute(
                f"UPDATE posting_stats SET {col} = {col} + 1, last_error = ?, last_error_at = ? "
                "WHERE account_id = ? AND date_str = ?",
                (error_text[:250], utc_now_iso(), account_id, d),
            )
        else:
            await self.conn.execute(
                f"UPDATE posting_stats SET {col} = {col} + 1 WHERE account_id = ? AND date_str = ?",
                (account_id, d),
            )
        await self.conn.commit()

    async def get_today_stats(self, account_id: int) -> dict[str, Any]:
        d = today_str_utc()
        cur = await self.conn.execute(
            "SELECT * FROM posting_stats WHERE account_id = ? AND date_str = ?",
            (account_id, d),
        )
        row = await cur.fetchone()
        if row:
            return dict(row)
        return {
            "date_str": d,
            "sent_count": 0,
            "slowmode_fail": 0,
            "forbidden_fail": 0,
            "flood_fail": 0,
            "other_fail": 0,
            "last_error": "",
            "last_error_at": None,
        }


    # -------------------------- Plan Pricing & Payments --------------------------
    async def update_plan_prices(self, plan_id: int, price_stars: int, price_text: str) -> None:
        await self.conn.execute(
            "UPDATE plans SET price_stars = ?, price_text = ? WHERE id = ?",
            (max(1, price_stars), price_text.strip(), plan_id),
        )
        await self.conn.commit()

    async def create_payment_request(
        self, user_id: int, plan_id: int, method: str, proof_file_id: Optional[str] = None
    ) -> int:
        cur = await self.conn.execute(
            "INSERT INTO payment_requests (user_id, plan_id, method, proof_file_id, status, created_at) "
            "VALUES (?, ?, ?, ?, 'pending', ?)",
            (user_id, plan_id, method, proof_file_id, utc_now_iso()),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def get_payment_request(self, req_id: int) -> Optional[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM payment_requests WHERE id = ?", (req_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def set_payment_request_status(self, req_id: int, status: str) -> None:
        await self.conn.execute(
            "UPDATE payment_requests SET status = ? WHERE id = ?", (status, req_id)
        )
        await self.conn.commit()


    # -------------------------- Language & Reports --------------------------
    async def get_user_lang(self, user_id: int) -> str:
        u = await self.get_user(user_id)
        return str((u.get("lang") if u else "ar") or "ar")

    async def set_user_lang(self, user_id: int, lang: str) -> None:
        await self.conn.execute("UPDATE users SET lang = ? WHERE user_id = ?", (lang, user_id))
        await self.conn.commit()

    async def mark_report_sent(self, user_id: int, kind: str, stamp: str) -> None:
        col = "last_daily_report" if kind == "daily" else "last_weekly_report"
        await self.conn.execute(f"UPDATE users SET {col} = ? WHERE user_id = ?", (stamp, user_id))
        await self.conn.commit()

    async def set_group_list_message(self, user_id: int, list_id: int, message_id: Optional[int]) -> None:
        await self.conn.execute(
            "UPDATE group_lists SET message_id = ? WHERE id = ? AND user_id = ?",
            (message_id, list_id, user_id),
        )
        await self.conn.commit()

    async def record_pause_seconds(self, account_id: int, kind: str, seconds: int) -> None:
        if seconds <= 0:
            return
        d = today_str_utc()
        await self._ensure_stat_row(account_id, d)
        col_map = {
            "prayer": "prayer_pause_sec",
            "schedule": "schedule_pause_sec",
            "warmup": "warmup_pause_sec",
        }
        col = col_map.get(kind)
        if not col:
            return
        await self.conn.execute(
            f"UPDATE posting_stats SET {col} = COALESCE({col}, 0) + ? WHERE account_id = ? AND date_str = ?",
            (int(seconds), account_id, d),
        )
        await self.conn.commit()

    async def record_group_stat(self, account_id: int, chat_id: int, title: str, success: bool) -> None:
        await self.conn.execute(
            "INSERT INTO group_stats (account_id, chat_id, title, sent_count, fail_count) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(account_id, chat_id) DO UPDATE SET "
            "title = CASE WHEN excluded.title != '' THEN excluded.title ELSE group_stats.title END, "
            "sent_count = group_stats.sent_count + excluded.sent_count, "
            "fail_count = group_stats.fail_count + excluded.fail_count",
            (account_id, chat_id, title[:80], 1 if success else 0, 0 if success else 1),
        )
        await self.conn.commit()

    async def get_group_rankings(self, account_id: int, limit: int = 5) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        cur_best = await self.conn.execute(
            "SELECT * FROM group_stats WHERE account_id = ? ORDER BY sent_count DESC LIMIT ?",
            (account_id, limit),
        )
        best = [dict(r) for r in await cur_best.fetchall()]
        cur_worst = await self.conn.execute(
            "SELECT * FROM group_stats WHERE account_id = ? AND fail_count > 0 ORDER BY fail_count DESC LIMIT ?",
            (account_id, limit),
        )
        worst = [dict(r) for r in await cur_worst.fetchall()]
        return best, worst

    # -------------------------- Support Tickets --------------------------
    async def create_ticket(self, user_id: int, message_text: str) -> int:
        cur = await self.conn.execute(
            "INSERT INTO support_tickets (user_id, message_text, status, created_at) VALUES (?, ?, 'open', ?)",
            (user_id, message_text[:1500], utc_now_iso()),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def list_open_tickets(self) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM support_tickets WHERE status = 'open' ORDER BY id DESC LIMIT 20"
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_ticket(self, ticket_id: int) -> Optional[dict[str, Any]]:
        cur = await self.conn.execute("SELECT * FROM support_tickets WHERE id = ?", (ticket_id,))
        row = await cur.fetchone()
        return dict(row) if row else None

    async def reply_ticket(self, ticket_id: int, reply_text: str) -> None:
        await self.conn.execute(
            "UPDATE support_tickets SET status = 'closed', admin_reply = ? WHERE id = ?",
            (reply_text[:1500], ticket_id),
        )
        await self.conn.commit()

    # -------------------------- Sniper Rules & Daily Action Caps --------------------------
    async def list_sniper_rules(self, account_id: int) -> list[dict[str, Any]]:
        cur = await self.conn.execute(
            "SELECT * FROM sniper_rules WHERE account_id = ? ORDER BY id DESC",
            (account_id,),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def add_sniper_rule(self, account_id: int, keywords: str, reply_text: str) -> int:
        cur = await self.conn.execute(
            "INSERT INTO sniper_rules (account_id, keywords, reply_text, created_at) VALUES (?, ?, ?, ?)",
            (account_id, keywords.strip()[:300], reply_text.strip()[:1500], utc_now_iso()),
        )
        await self.conn.commit()
        return int(cur.lastrowid)

    async def delete_sniper_rule(self, account_id: int, rule_id: int) -> None:
        await self.conn.execute(
            "DELETE FROM sniper_rules WHERE id = ? AND account_id = ?",
            (rule_id, account_id),
        )
        await self.conn.commit()

    async def get_action_count(self, account_id: int, action_type: str) -> int:
        cur = await self.conn.execute(
            "SELECT count FROM action_daily_counts WHERE account_id = ? AND action_type = ? AND date_str = ?",
            (account_id, action_type, today_str_utc()),
        )
        row = await cur.fetchone()
        return int(row["count"]) if row else 0

    async def inc_action_count(self, account_id: int, action_type: str) -> None:
        await self.conn.execute(
            "INSERT INTO action_daily_counts (account_id, action_type, date_str, count) VALUES (?, ?, ?, 1) "
            "ON CONFLICT(account_id, action_type, date_str) DO UPDATE SET count = count + 1",
            (account_id, action_type, today_str_utc()),
        )
        await self.conn.commit()

    # -------------------------- Helpers --------------------------
    @staticmethod
    def decode_groups(acc: dict[str, Any]) -> list[int]:
        try:
            data = json.loads(acc.get("selected_groups_json") or "[]")
            return [int(x) for x in data]
        except Exception:
            return []

    @staticmethod
    def decode_message_ids(acc: dict[str, Any]) -> list[int]:
        try:
            ids = [int(x) for x in json.loads(acc.get("selected_message_ids_json") or "[]")]
            if ids:
                return ids
        except Exception:
            pass
        if acc.get("selected_message_id"):
            return [int(acc["selected_message_id"])]
        return []

    @staticmethod
    def decode_active_days(acc: dict[str, Any]) -> list[int]:
        try:
            days = [int(x) for x in json.loads(acc.get("active_days_json") or "[0,1,2,3,4,5,6]")]
            return [d for d in days if 0 <= d <= 6]
        except Exception:
            return [0, 1, 2, 3, 4, 5, 6]
