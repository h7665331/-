from __future__ import annotations

from typing import Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from config import settings
from i18n import tr

from database import Database


async def styled_btn(
    db: Database,
    btn_key: str,
    callback_data: Optional[str] = None,
    url: Optional[str] = None,
    text_override: Optional[str] = None,
    style_override: Optional[str] = None,
) -> InlineKeyboardButton:
    meta = await db.get_button_style(btn_key)
    text = text_override if text_override is not None else meta["label"]
    style = style_override if style_override is not None else (meta.get("style") or None)
    icon_id = meta.get("icon_custom_emoji_id") or None

    kwargs: dict[str, object] = {"text": text}
    if style in ("primary", "success", "danger"):
        kwargs["style"] = style
    if icon_id:
        kwargs["icon_custom_emoji_id"] = str(icon_id)
    if url is not None:
        kwargs["url"] = url
    else:
        kwargs["callback_data"] = callback_data or btn_key

    return InlineKeyboardButton(**kwargs)  # type: ignore[arg-type]


async def force_sub_kb(db: Database, channels: list[dict[str, str]]) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text=ch["title"], url=ch["invite_link"], style="primary")]
        for ch in channels
    ]
    rows.append([await styled_btn(db, "verify_sub", callback_data="check_sub")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def main_menu_kb(db: Database, is_dev: bool, lang: str = 'ar', user_id: Optional[int] = None) -> InlineKeyboardMarkup:
    rows = [
        [
            await styled_btn(db, "link_account", callback_data="menu:link"),
            await styled_btn(db, "my_accounts", callback_data="menu:accounts"),
        ],
        [
            await styled_btn(db, "post_messages", callback_data="menu:messages"),
            await styled_btn(db, "group_lists", callback_data="menu:glists"),
        ],
        [
            await styled_btn(db, "buy_plan", callback_data="menu:buy_plan"),
            await styled_btn(db, "redeem_code", callback_data="menu:redeem"),
            await styled_btn(db, "my_sub", callback_data="menu:sub"),
        ],
    ]
    rows.append([
        InlineKeyboardButton(text=tr(lang, "compact_btn"), callback_data="menu:compact", style="primary"),
        InlineKeyboardButton(text=tr(lang, "support_btn"), callback_data="menu:support", style="primary"),
    ])
    rows.append([
        InlineKeyboardButton(text=tr(lang, "lang_btn"), callback_data="menu:lang", style="success"),
    ])
    if settings.webapp_url and user_id:
        sep = "&" if "?" in settings.webapp_url else "?"
        rows.append([
            InlineKeyboardButton(
                text=tr(lang, "webapp_btn"),
                web_app=WebAppInfo(url=f"{settings.webapp_url}{sep}user_id={user_id}"),
                style="primary",
            )
        ])
    if is_dev:
        rows.append([await styled_btn(db, "dev_panel", callback_data="dev:panel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def link_methods_kb(db: Database) -> InlineKeyboardMarkup:
    rows = [
        [await styled_btn(db, "link_phone", callback_data="link:phone")],
        [await styled_btn(db, "link_session_str", callback_data="link:str")],
        [await styled_btn(db, "link_session_file", callback_data="link:file")],
        [await styled_btn(db, "link_tdata", callback_data="link:tdata")],
        [await styled_btn(db, "back_home", callback_data="menu:home")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def account_detail_kb(db: Database, acc: dict) -> InlineKeyboardMarkup:
    acc_id = acc["id"]
    is_running = bool(acc["is_running"])
    smart_on = bool(acc["smart_protection"])
    prayer_on = bool(acc["prayer_pause"])
    sched_on = bool(acc.get("schedule_enabled"))

    run_btn = (
        await styled_btn(db, "stop_post", callback_data=f"acc:{acc_id}:stop")
        if is_running
        else await styled_btn(db, "start_post", callback_data=f"acc:{acc_id}:start")
    )
    smart_btn = await styled_btn(
        db,
        "smart_protection",
        callback_data=f"acc:{acc_id}:smart_menu",
        text_override=f"الحماية الذكية: {'مفعّلة' if smart_on else 'معطّلة'}",
        style_override="success" if smart_on else "danger",
    )
    prayer_btn = await styled_btn(
        db,
        "prayer_pause",
        callback_data=f"acc:{acc_id}:toggle_prayer",
        text_override=f"مواقيت الصلاة: {'مفعّلة' if prayer_on else 'معطّلة'}",
        style_override="success" if prayer_on else "danger",
    )
    sched_btn = await styled_btn(
        db,
        "set_schedule",
        callback_data=f"acc:{acc_id}:sched_menu",
        text_override=f"الجدولة: {'مفعّلة' if sched_on else '24 ساعة'}",
        style_override="success" if sched_on else "primary",
    )

    rows = [
        [run_btn],
        [
            await styled_btn(db, "select_groups", callback_data=f"acc:{acc_id}:groups:0"),
            await styled_btn(db, "select_msg", callback_data=f"acc:{acc_id}:msgs"),
        ],
        [
            await styled_btn(db, "set_timing", callback_data=f"acc:{acc_id}:timing"),
            sched_btn,
        ],
        [smart_btn, prayer_btn],
        [
            await styled_btn(db, "auto_join", callback_data=f"acc:{acc_id}:autojoin"),
            await styled_btn(db, "clone_config", callback_data=f"acc:{acc_id}:clone"),
        ],
        [
            await styled_btn(db, "account_stats", callback_data=f"acc:{acc_id}:stats"),
            await styled_btn(db, "blacklist", callback_data=f"acc:{acc_id}:blacklist"),
        ],
        [
            InlineKeyboardButton(
                text=f"الكتابة الوهمية: {'✅' if acc.get('typing_sim', 1) else '❌'}",
                callback_data=f"acc:{acc_id}:toggle_typing",
                style="success" if acc.get("typing_sim", 1) else "primary",
            ),
            InlineKeyboardButton(
                text=f"قراءة تلقائية: {'✅' if acc.get('auto_mark_read') else '❌'}",
                callback_data=f"acc:{acc_id}:toggle_autoread",
                style="success" if acc.get("auto_mark_read") else "primary",
            ),
        ],
        [
            InlineKeyboardButton(text="التحليلات وترتيب الجروبات", callback_data=f"acc:{acc_id}:rankings", style="primary"),
            InlineKeyboardButton(text="الخصوصية السريعة 🔒", callback_data=f"acc:{acc_id}:privacy", style="primary"),
        ],
        [InlineKeyboardButton(text="إعدادات النشر المتقدمة ⚡", callback_data=f"acc:{acc_id}:adv_menu", style="success")],
        [await styled_btn(db, "account_profile", callback_data=f"acc:{acc_id}:profile")],
        [await styled_btn(db, "delete_account", callback_data=f"acc:{acc_id}:delete")],
        [await styled_btn(db, "back_home", callback_data="menu:accounts")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def timing_kb(db: Database, acc_id: int) -> InlineKeyboardMarkup:
    rows = [
        [
            await styled_btn(db, "mode_per_group", callback_data=f"acc:{acc_id}:pmode:per_group"),
            await styled_btn(db, "mode_after_all", callback_data=f"acc:{acc_id}:pmode:after_all"),
        ],
        [
            await styled_btn(db, "delay_fixed", callback_data=f"acc:{acc_id}:dtype:fixed"),
            await styled_btn(db, "delay_random", callback_data=f"acc:{acc_id}:dtype:random"),
        ],
        [
            await styled_btn(db, "unit_seconds", callback_data=f"acc:{acc_id}:unit:seconds"),
            await styled_btn(db, "unit_minutes", callback_data=f"acc:{acc_id}:unit:minutes"),
            await styled_btn(db, "unit_hours", callback_data=f"acc:{acc_id}:unit:hours"),
        ],
        [await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def dev_panel_kb(db: Database) -> InlineKeyboardMarkup:
    rows = [
        [
            InlineKeyboardButton(text="تعديل رسائل البوت", callback_data="dev:texts", style="primary"),
            InlineKeyboardButton(text="تلوين/إيموجي الأزرار", callback_data="dev:buttons:0", style="primary"),
        ],
        [
            InlineKeyboardButton(text="إدارة المستخدمين بالآيدي", callback_data="dev:users", style="primary"),
            InlineKeyboardButton(text="الباقات (Plans)", callback_data="dev:plans", style="success"),
        ],
        [
            InlineKeyboardButton(text="الاشتراك الإجباري", callback_data="dev:fsub", style="success"),
            InlineKeyboardButton(text="أكواد الاشتراكات", callback_data="dev:codes", style="success"),
        ],
        [
            InlineKeyboardButton(text="الحدود والتجربة والإحالة", callback_data="dev:limits", style="primary"),
            InlineKeyboardButton(text="إعدادات الدفع والأسعار", callback_data="dev:payments", style="success"),
            InlineKeyboardButton(text="تذاكر الدعم الفني", callback_data="dev:tickets", style="primary"),
            InlineKeyboardButton(text="إذاعة للمستخدمين", callback_data="dev:broadcast", style="danger"),
        ],
        [await styled_btn(db, "back_home", callback_data="menu:home")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)
