from __future__ import annotations

import asyncio

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from config import settings
from database import Database, parse_iso
from keyboards import dev_panel_kb, styled_btn

router = Router()


class AdminStates(StatesGroup):
    waiting_text_value = State()
    waiting_btn_emoji = State()
    waiting_fsub_channel = State()
    waiting_limits_value = State()
    waiting_code_spec = State()
    waiting_broadcast = State()
    waiting_lookup_user_id = State()
    waiting_user_days = State()
    waiting_user_maxacc = State()
    waiting_new_plan = State()
    waiting_pay_instr = State()
    waiting_plan_price = State()


def _only_dev(user_id: int) -> bool:
    return user_id in settings.developer_ids


@router.callback_query(F.data == "dev:panel")
async def cb_dev_panel(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        await cb.answer("هذا القسم للمطور فقط.", show_alert=True)
        return
    await state.clear()
    stats = await db.get_stats()
    default_max = await db.get_setting("default_max_accounts", "5")
    trial_h = await db.get_setting("trial_hours", "24")
    ref_h = await db.get_setting("referral_reward_hours", "24")
    text = (
        f"<blockquote><b>لوحة المطور</b>\n"
        f"المستخدمون: <b>{stats['users']}</b> | الحسابات: <b>{stats['accounts']}</b>\n"
        f"الحسابات النشطة: <b>{stats['running']}</b> | رسائل اليوم: <b>{stats['today_sent']}</b>\n"
        f"الأكواد: <b>{stats['codes']}</b>\n"
        f"الحد الافتراضي: <b>{default_max}</b> | التجربة: <b>{trial_h}س</b> | الإحالة: <b>{ref_h}س</b></blockquote>"
    )
    await cb.message.edit_text(text, reply_markup=await dev_panel_kb(db), parse_mode="HTML")
    await cb.answer()


# -------------------------- إدارة المستخدمين بالآيدي --------------------------
@router.callback_query(F.data == "dev:users")
async def cb_dev_users(cb: CallbackQuery, state: FSMContext) -> None:
    if not _only_dev(cb.from_user.id):
        return
    await state.set_state(AdminStates.waiting_lookup_user_id)
    await cb.message.edit_text(
        "<blockquote>أرسل <b>آيدي المستخدم</b> (User ID) لعرض بياناته وإدارته:</blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


async def _render_admin_user_card(db: Database, target_uid: int) -> tuple[str, InlineKeyboardMarkup]:
    u = await db.get_user(target_uid)
    if not u:
        return (
            f"<blockquote>لم يتم العثور على المستخدم <code>{target_uid}</code>.</blockquote>",
            InlineKeyboardMarkup(
                inline_keyboard=[[await styled_btn(db, "back_home", callback_data="dev:panel")]]
            ),
        )
    exp = parse_iso(u.get("sub_expires_at"))
    exp_txt = exp.strftime("%Y-%m-%d %H:%M UTC") if exp else "-"
    plan = await db.get_plan(u.get("plan_id"))
    plan_txt = plan["name"] if plan else "افتراضية"
    max_acc = await db.get_user_max_accounts(target_uid)
    acc_cnt = await db.count_user_accounts(target_uid)
    banned = bool(u.get("is_banned"))

    txt = (
        f"<blockquote><b>إدارة المستخدم</b>\n"
        f"الآيدي: <code>{target_uid}</code>\n"
        f"الاسم: {u.get('first_name') or '-'} (@{u.get('username') or '-'})\n"
        f"الباقة: <b>{plan_txt}</b> | الحسابات: <b>{acc_cnt}/{max_acc}</b>\n"
        f"ينتهي الاشتراك: <code>{exp_txt}</code>\n"
        f"الحالة: <b>{'محظور 🚫' if banned else 'نشط ✅'}</b>\n"
        f"الإحالات: <b>{u.get('referral_count') or 0}</b></blockquote>"
    )
    plans = await db.list_plans()
    rows = [
        [
            InlineKeyboardButton(text="➕/➖ تعديل الأيام", callback_data=f"dev:u_days:{target_uid}", style="success"),
            InlineKeyboardButton(text="تعديل حد الحسابات", callback_data=f"dev:u_max:{target_uid}", style="primary"),
        ],
        [
            InlineKeyboardButton(
                text=f"الباقة: {p['name']}",
                callback_data=f"dev:u_plan:{target_uid}:{p['id']}",
                style="primary",
            )
            for p in plans[:3]
        ],
        [
            InlineKeyboardButton(
                text="فك الحظر ✅" if banned else "حظر المستخدم 🚫",
                callback_data=f"dev:u_ban:{target_uid}:{0 if banned else 1}",
                style="success" if banned else "danger",
            )
        ],
        [await styled_btn(db, "back_home", callback_data="dev:panel")],
    ]
    return txt, InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(AdminStates.waiting_lookup_user_id)
async def msg_dev_lookup_user(message: Message, state: FSMContext, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    raw = (message.text or "").strip()
    if not raw.isdigit():
        await message.answer("أرسل آيدي رقمي صحيح.")
        return
    await state.clear()
    txt, kb = await _render_admin_user_card(db, int(raw))
    await message.answer(txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.regexp(r"^dev:u_days:(\d+)$"))
async def cb_dev_u_days(cb: CallbackQuery, state: FSMContext) -> None:
    if not _only_dev(cb.from_user.id):
        return
    target_uid = int(cb.data.split(":")[2])
    await state.update_data(admin_target_uid=target_uid)
    await state.set_state(AdminStates.waiting_user_days)
    await cb.message.edit_text(
        "<blockquote>أرسل عدد الأيام للإضافة (مثال: <code>30</code>) أو للخصم (مثال: <code>-5</code>):</blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(AdminStates.waiting_user_days)
async def msg_dev_u_days(message: Message, state: FSMContext, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    data = await state.get_data()
    target_uid = int(data["admin_target_uid"])
    try:
        days = int((message.text or "").strip())
    except ValueError:
        await message.answer("أرسل رقماً صحيحاً مثل <code>30</code> أو <code>-5</code>.", parse_mode="HTML")
        return
    await db.extend_user_days(target_uid, days)
    await state.clear()
    txt, kb = await _render_admin_user_card(db, target_uid)
    await message.answer("تم تحديث المدة ✅\n" + txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.regexp(r"^dev:u_max:(\d+)$"))
async def cb_dev_u_max(cb: CallbackQuery, state: FSMContext) -> None:
    if not _only_dev(cb.from_user.id):
        return
    target_uid = int(cb.data.split(":")[2])
    await state.update_data(admin_target_uid=target_uid)
    await state.set_state(AdminStates.waiting_user_maxacc)
    await cb.message.edit_text("<blockquote>أرسل الحد الأقصى الجديد للحسابات لهذا المستخدم:</blockquote>", parse_mode="HTML")
    await cb.answer()


@router.message(AdminStates.waiting_user_maxacc)
async def msg_dev_u_max(message: Message, state: FSMContext, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    data = await state.get_data()
    target_uid = int(data["admin_target_uid"])
    try:
        val = max(1, int((message.text or "").strip()))
    except ValueError:
        await message.answer("أرسل رقماً صحيحاً.")
        return
    await db.set_user_max_accounts(target_uid, val)
    await state.clear()
    txt, kb = await _render_admin_user_card(db, target_uid)
    await message.answer("تم تحديث حد الحسابات ✅\n" + txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.regexp(r"^dev:u_plan:(\d+):(\d+)$"))
async def cb_dev_u_plan(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    parts = cb.data.split(":")
    target_uid, plan_id = int(parts[2]), int(parts[3])
    plan = await db.get_plan(plan_id)
    await db.set_user_plan(target_uid, plan_id)
    if plan:
        await db.set_user_max_accounts(target_uid, int(plan["max_accounts"]))
    await cb.answer("تم تعيين الباقة ✅")
    txt, kb = await _render_admin_user_card(db, target_uid)
    await cb.message.edit_text(txt, reply_markup=kb, parse_mode="HTML")


@router.callback_query(F.data.regexp(r"^dev:u_ban:(\d+):(0|1)$"))
async def cb_dev_u_ban(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    parts = cb.data.split(":")
    target_uid, ban_flag = int(parts[2]), int(parts[3])
    await db.set_user_banned(target_uid, bool(ban_flag))
    await cb.answer("تم تحديث حالة الحظر ✅")
    txt, kb = await _render_admin_user_card(db, target_uid)
    await cb.message.edit_text(txt, reply_markup=kb, parse_mode="HTML")


# -------------------------- الباقات (Plans) --------------------------
@router.callback_query(F.data == "dev:plans")
async def cb_dev_plans(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    plans = await db.list_plans()
    lines = ["<blockquote><b>الباقات المتاحة</b>"]
    for p in plans:
        smart_txt = "حماية ذكية ✅" if p["allow_smart_protection"] else "بدون حماية ذكية"
        lines.append(
            f"ID: <code>{p['id']}</code> | <b>{p['name']}</b> — {p['max_accounts']} حساب | {smart_txt}"
        )
    lines.append("</blockquote>")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ إضافة/تحديث باقة", callback_data="dev:plan:add", style="success")],
            [await styled_btn(db, "back_home", callback_data="dev:panel")],
        ]
    )
    await cb.message.edit_text("\n".join(lines), reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@router.callback_query(F.data == "dev:plan:add")
async def cb_dev_plan_add(cb: CallbackQuery, state: FSMContext) -> None:
    if not _only_dev(cb.from_user.id):
        return
    await state.set_state(AdminStates.waiting_new_plan)
    await cb.message.edit_text(
        "<blockquote>أرسل بيانات الباقة بالصيغة:\n<code>الاسم | حد_الحسابات | سماح_الحماية(1/0) | أيام_افتراضية</code>\nمثال:\n<code>ماسية | 25 | 1 | 30</code></blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(AdminStates.waiting_new_plan)
async def msg_dev_plan_add(message: Message, state: FSMContext, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    parts = [p.strip() for p in (message.text or "").split("|")]
    try:
        name = parts[0]
        max_acc = max(1, int(parts[1]))
        allow_smart = bool(int(parts[2])) if len(parts) > 2 else True
        days = max(1, int(parts[3])) if len(parts) > 3 else 30
    except (ValueError, IndexError):
        await message.answer("صيغة غير صحيحة!")
        return
    await db.create_plan(name, max_acc, allow_smart, True, days)
    await state.clear()
    await message.answer(f"تم حفظ الباقة <b>{name}</b> بنجاح ✅", reply_markup=await dev_panel_kb(db), parse_mode="HTML")


# -------------------------- تعديل رسائل البوت --------------------------
@router.callback_query(F.data == "dev:texts")
async def cb_dev_texts(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    texts = await db.list_texts()
    rows = [
        [InlineKeyboardButton(text=t["label"], callback_data=f"dev:edittext:{t['key']}", style="primary")]
        for t in texts
    ]
    rows.append([await styled_btn(db, "back_home", callback_data="dev:panel")])
    await cb.message.edit_text(
        "<blockquote>اختر الرسالة التي تريد تعديلها (يدعم الاقتباس والإيموجي المميز وعلامات التوثيق):</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.startswith("dev:edittext:"))
async def cb_dev_edit_text(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    key = cb.data.split(":", 2)[2]
    current = await db.get_text(key)
    await state.update_data(edit_text_key=key)
    await state.set_state(AdminStates.waiting_text_value)
    await cb.message.edit_text(
        f"النص الحالي:\n{current}\n\n<blockquote>أرسل النص الجديد الآن (سيُحفظ بكل التنسيقات والاقتباسات والإيموجي المميز):</blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(AdminStates.waiting_text_value)
async def msg_dev_text_value(message: Message, state: FSMContext, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    data = await state.get_data()
    key = data["edit_text_key"]
    await db.update_text(key, message.html_text or message.text or "")
    await state.clear()
    await message.answer(
        f"تم تحديث النص <code>{key}</code> بنجاح ✅",
        reply_markup=await dev_panel_kb(db),
        parse_mode="HTML",
    )


# -------------------------- تخصيص ألوان وإيموجي برميوم للأزرار --------------------------
@router.callback_query(F.data.regexp(r"^dev:buttons:(\d+)$"))
async def cb_dev_buttons(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    page = int(cb.data.split(":")[2])
    buttons = await db.list_buttons()
    per_page = 8
    total_pages = max(1, (len(buttons) + per_page - 1) // per_page)
    page = min(page, total_pages - 1)
    chunk = buttons[page * per_page : (page + 1) * per_page]

    rows = [
        [
            InlineKeyboardButton(
                text=f"{b['label']} ({b['style'] or 'default'})",
                callback_data=f"dev:btn:{b['btn_key']}",
                style=b["style"] if b["style"] in ("primary", "success", "danger") else "primary",
                icon_custom_emoji_id=b["icon_custom_emoji_id"] or None,
            )
        ]
        for b in chunk
    ]
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="السابق", callback_data=f"dev:buttons:{page-1}", style="primary"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="التالي", callback_data=f"dev:buttons:{page+1}", style="primary"))
    if nav:
        rows.append(nav)
    rows.append([await styled_btn(db, "back_home", callback_data="dev:panel")])

    await cb.message.edit_text(
        f"<blockquote><b>تخصيص الأزرار</b> (صفحة {page+1}/{total_pages})\nاضغط على أي زر لتغيير لونه أو إضافة إيموجي برميوم له.</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.startswith("dev:btn:"))
async def cb_dev_btn_detail(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    btn_key = cb.data.split(":", 2)[2]
    b = await db.get_button_style(btn_key)
    rows = [
        [
            InlineKeyboardButton(text="أزرق (primary)", callback_data=f"dev:btncol:{btn_key}:primary", style="primary"),
            InlineKeyboardButton(text="أخضر (success)", callback_data=f"dev:btncol:{btn_key}:success", style="success"),
            InlineKeyboardButton(text="أحمر (danger)", callback_data=f"dev:btncol:{btn_key}:danger", style="danger"),
        ],
        [
            InlineKeyboardButton(text="تعيين إيموجي برميوم (ID)", callback_data=f"dev:btnico:{btn_key}", style="primary"),
            InlineKeyboardButton(text="إزالة الإيموجي", callback_data=f"dev:btnclrico:{btn_key}", style="danger"),
        ],
        [await styled_btn(db, "back_home", callback_data="dev:buttons:0")],
    ]
    await cb.message.edit_text(
        f"<blockquote>الزر: <b>{b['label']}</b>\nاللون الحالي: <code>{b['style']}</code>\nمعرف الإيموجي: <code>{b['icon_custom_emoji_id'] or 'لا يوجد'}</code></blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.startswith("dev:btncol:"))
async def cb_dev_btn_color(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    _, _, btn_key, color = cb.data.split(":", 3)
    await db.update_button_color(btn_key, color)
    await cb.answer("تم تغيير اللون ✅")
    cb.data = f"dev:btn:{btn_key}"
    await cb_dev_btn_detail(cb, db)


@router.callback_query(F.data.startswith("dev:btnclrico:"))
async def cb_dev_btn_clear_emoji(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    btn_key = cb.data.split(":", 2)[2]
    await db.update_button_emoji(btn_key, None)
    await cb.answer("تمت إزالة الإيموجي")
    cb.data = f"dev:btn:{btn_key}"
    await cb_dev_btn_detail(cb, db)


@router.callback_query(F.data.startswith("dev:btnico:"))
async def cb_dev_btn_emoji_prompt(cb: CallbackQuery, state: FSMContext) -> None:
    if not _only_dev(cb.from_user.id):
        return
    btn_key = cb.data.split(":", 2)[2]
    await state.update_data(edit_btn_key=btn_key)
    await state.set_state(AdminStates.waiting_btn_emoji)
    await cb.message.edit_text(
        "<blockquote>أرسل <b>إيموجي برميوم</b> مباشرة أو أرسل <code>custom_emoji_id</code> الرقمي الخاص به:</blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(AdminStates.waiting_btn_emoji)
async def msg_dev_btn_emoji(message: Message, state: FSMContext, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    data = await state.get_data()
    btn_key = data["edit_btn_key"]
    emoji_id: str | None = None

    if message.entities:
        for ent in message.entities:
            if ent.type == "custom_emoji" and ent.custom_emoji_id:
                emoji_id = str(ent.custom_emoji_id)
                break
    if not emoji_id and (message.text or "").strip().isdigit():
        emoji_id = message.text.strip()

    if not emoji_id:
        await message.answer("لم يتم العثور على إيموجي برميوم صالح!")
        return

    await db.update_button_emoji(btn_key, emoji_id)
    await state.clear()
    await message.answer(
        f"تم إضافة الإيموجي المميز <code>{emoji_id}</code> للزر بنجاح ✅",
        reply_markup=await dev_panel_kb(db),
        parse_mode="HTML",
    )


# -------------------------- الاشتراك الإجباري --------------------------
@router.callback_query(F.data == "dev:fsub")
async def cb_dev_fsub(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    channels = await db.list_force_sub_channels()
    rows = [[InlineKeyboardButton(text="➕ إضافة قناة", callback_data="dev:fsub:add", style="success")]]
    for ch in channels:
        rows.append(
            [InlineKeyboardButton(text=f"حذف: {ch['title']}", callback_data=f"dev:fsub:del:{ch['id']}", style="danger")]
        )
    rows.append([await styled_btn(db, "back_home", callback_data="dev:panel")])
    await cb.message.edit_text(
        f"<blockquote><b>قنوات الاشتراك الإجباري ({len(channels)})</b>\nارفع البوت أدمن في كل قناة ليتمكن من التحقق.</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data == "dev:fsub:add")
async def cb_dev_fsub_add(cb: CallbackQuery, state: FSMContext) -> None:
    if not _only_dev(cb.from_user.id):
        return
    await state.set_state(AdminStates.waiting_fsub_channel)
    await cb.message.edit_text(
        "<blockquote>أرسل بيانات القناة بالصيغة:\n<code>@username | اسم الزر | https://t.me/username</code></blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(AdminStates.waiting_fsub_channel)
async def msg_dev_fsub_add(message: Message, state: FSMContext, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    parts = [p.strip() for p in (message.text or "").split("|")]
    if len(parts) != 3:
        await message.answer("صيغة غير صحيحة! استخدم: <code>channel_id | title | link</code>", parse_mode="HTML")
        return
    await db.add_force_sub_channel(parts[0], parts[1], parts[2])
    await state.clear()
    await message.answer("تمت إضافة القناة بنجاح ✅", reply_markup=await dev_panel_kb(db))


@router.callback_query(F.data.regexp(r"^dev:fsub:del:(\d+)$"))
async def cb_dev_fsub_del(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    row_id = int(cb.data.split(":")[3])
    await db.remove_force_sub_channel(row_id)
    await cb.answer("تم حذف القناة.")
    await cb_dev_fsub(cb, db)


# -------------------------- الحدود والتجربة والإحالة وفحص الجلسات --------------------------
@router.callback_query(F.data == "dev:limits")
async def cb_dev_limits(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    dmax = await db.get_setting("default_max_accounts", "5")
    trial = await db.get_setting("trial_hours", "24")
    ref_h = await db.get_setting("referral_reward_hours", "24")
    hc_m = await db.get_setting("health_check_minutes", "60")
    await state.set_state(AdminStates.waiting_limits_value)
    await cb.message.edit_text(
        (
            f"<blockquote>الإعدادات الحالية:\n"
            f"حد الحسابات: <b>{dmax}</b> | التجربة: <b>{trial} ساعة</b>\n"
            f"مكافأة الإحالة: <b>{ref_h} ساعة</b> | فحص الجلسات كل: <b>{hc_m} دقيقة</b>\n\n"
            f"أرسل القيم الجديدة بالصيغة:\n<code>5 | 24 | 24 | 60</code></blockquote>"
        ),
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(AdminStates.waiting_limits_value)
async def msg_dev_limits(message: Message, state: FSMContext, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    try:
        parts = [int(x.strip()) for x in (message.text or "").split("|")]
        dmax, trial = max(1, parts[0]), max(0, parts[1])
        ref_h = max(0, parts[2]) if len(parts) > 2 else 24
        hc_m = max(10, parts[3]) if len(parts) > 3 else 60
    except (ValueError, IndexError):
        await message.answer("أرسل بصيغة صحيحة مثل: <code>5 | 24 | 24 | 60</code>", parse_mode="HTML")
        return
    await db.set_setting("default_max_accounts", str(dmax))
    await db.set_setting("trial_hours", str(trial))
    await db.set_setting("referral_reward_hours", str(ref_h))
    await db.set_setting("health_check_minutes", str(hc_m))
    await state.clear()
    await message.answer(
        f"تم التحديث ✅\nالحسابات: <b>{dmax}</b> | التجربة: <b>{trial}س</b> | الإحالة: <b>{ref_h}س</b> | الفحص: <b>{hc_m}د</b>",
        reply_markup=await dev_panel_kb(db),
        parse_mode="HTML",
    )


# -------------------------- أكواد الاشتراكات (مرتبطة بالباقات) --------------------------
@router.callback_query(F.data == "dev:codes")
async def cb_dev_codes(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    codes = await db.list_redeem_codes()
    rows = [[InlineKeyboardButton(text="➕ إنشاء كود جديد", callback_data="dev:code:add", style="success")]]
    lines = ["<blockquote><b>أكواد الاشتراك الحالية</b>"]
    for c in codes[:10]:
        acc_txt = f" | حسابات:{c['max_accounts']}" if c["max_accounts"] else ""
        plan_txt = f" | باقة:{c['plan_id']}" if c.get("plan_id") else ""
        lines.append(
            f"<code>{c['code']}</code> — {c['days']} يوم | {c['used_count']}/{c['max_uses']}{acc_txt}{plan_txt}"
        )
        rows.append(
            [InlineKeyboardButton(text=f"حذف {c['code']}", callback_data=f"dev:code:del:{c['code']}", style="danger")]
        )
    lines.append("</blockquote>")
    rows.append([await styled_btn(db, "back_home", callback_data="dev:panel")])
    await cb.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")
    await cb.answer()


@router.callback_query(F.data == "dev:code:add")
async def cb_dev_code_add(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    plans = await db.list_plans()
    plans_str = " | ".join(f"{p['id']}:{p['name']}" for p in plans)
    await state.set_state(AdminStates.waiting_code_spec)
    await cb.message.edit_text(
        (
            f"<blockquote>أرسل مواصفات الكود بالصيغة:\n"
            f"<code>أيام | مستخدمين | حد_حسابات(اختياري) | اسم_كود(اختياري) | رقم_باقة(اختياري)</code>\n"
            f"الباقات المتاحة: {plans_str}\n"
            f"أمثلة:\n<code>30 | 10</code>\n<code>30 | 5 |  | GOLD30 | 3</code></blockquote>"
        ),
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(AdminStates.waiting_code_spec)
async def msg_dev_code_spec(message: Message, state: FSMContext, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    parts = [p.strip() for p in (message.text or "").split("|")]
    try:
        days = max(1, int(parts[0]))
        max_uses = max(1, int(parts[1]))
        max_acc = int(parts[2]) if len(parts) >= 3 and parts[2] else None
        custom = parts[3] if len(parts) >= 4 and parts[3] else None
        plan_id = int(parts[4]) if len(parts) >= 5 and parts[4] else None
    except (ValueError, IndexError):
        await message.answer("صيغة غير صحيحة! مثال: <code>30 | 10</code>", parse_mode="HTML")
        return
    code = await db.create_redeem_code(
        days=days, max_uses=max_uses, max_accounts=max_acc, custom_code=custom, plan_id=plan_id
    )
    await state.clear()
    await message.answer(
        f"تم إنشاء الكود بنجاح ✅\n<code>{code}</code>\nالمدة: {days} يوم | الاستخدامات: {max_uses}",
        reply_markup=await dev_panel_kb(db),
        parse_mode="HTML",
    )


@router.callback_query(F.data.startswith("dev:code:del:"))
async def cb_dev_code_del(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    code = cb.data.split(":", 3)[3]
    await db.delete_redeem_code(code)
    await cb.answer("تم حذف الكود.")
    await cb_dev_codes(cb, db)


# -------------------------- إذاعة للمستخدمين --------------------------
@router.callback_query(F.data == "dev:broadcast")
async def cb_dev_broadcast(cb: CallbackQuery, state: FSMContext) -> None:
    if not _only_dev(cb.from_user.id):
        return
    await state.set_state(AdminStates.waiting_broadcast)
    await cb.message.edit_text(
        "<blockquote>أرسل الرسالة التي تريد إذاعتها لجميع المستخدمين (يدعم الاقتباسات والإيموجي المميز):</blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(AdminStates.waiting_broadcast)
async def msg_dev_broadcast(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    await state.clear()
    user_ids = await db.list_all_user_ids()
    sent = 0
    html_text = message.html_text or ""
    for uid in user_ids:
        try:
            await bot.send_message(uid, html_text, parse_mode="HTML")
            sent += 1
            await asyncio.sleep(0.05)
        except Exception:
            pass
    await message.answer(
        f"تمت الإذاعة لـ <b>{sent}/{len(user_ids)}</b> مستخدم ✅",
        reply_markup=await dev_panel_kb(db),
        parse_mode="HTML",
    )


# -------------------------- إدارة الدفع والإيصالات --------------------------
@router.callback_query(F.data == "dev:payments")
async def cb_dev_payments(cb: CallbackQuery, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    instr = await db.get_setting("payment_instructions", "-")
    plans = await db.list_plans()
    rows = [
        [InlineKeyboardButton(text="تعديل تعليمات التحويل اليدوي", callback_data="dev:pay_instr", style="primary")]
    ]
    for p in plans:
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"تسعير {p['name']} ({p.get('price_stars', 50)} ⭐ | {p.get('price_text', '')})",
                    callback_data=f"dev:plan_price:{p['id']}",
                    style="success",
                )
            ]
        )
    rows.append([await styled_btn(db, "back_home", callback_data="dev:panel")])
    await cb.message.edit_text(
        f"<blockquote><b>إعدادات الدفع والأسعار</b>\nتعليمات التحويل الحالية:\n{instr}</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data == "dev:pay_instr")
async def cb_dev_pay_instr(cb: CallbackQuery, state: FSMContext) -> None:
    if not _only_dev(cb.from_user.id):
        return
    await state.set_state(AdminStates.waiting_pay_instr)
    await cb.message.edit_text(
        "<blockquote>أرسل تعليمات التحويل اليدوي الجديدة (أرقام فودافون كاش / انستاباي / USDT):</blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(AdminStates.waiting_pay_instr)
async def msg_dev_pay_instr(message: Message, state: FSMContext, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    await db.set_setting("payment_instructions", message.html_text or message.text or "")
    await state.clear()
    await message.answer("تم تحديث تعليمات الدفع بنجاح ✅", reply_markup=await dev_panel_kb(db))


@router.callback_query(F.data.regexp(r"^dev:plan_price:(\d+)$"))
async def cb_dev_plan_price(cb: CallbackQuery, state: FSMContext) -> None:
    if not _only_dev(cb.from_user.id):
        return
    await state.update_data(price_plan_id=int(cb.data.split(":")[2]))
    await state.set_state(AdminStates.waiting_plan_price)
    await cb.message.edit_text(
        "<blockquote>أرسل السعر بالصيغة:\n<code>عدد_النجوم | النص_اليدوي</code>\nمثال: <code>150 | 250 ج.م أو 5$</code></blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(AdminStates.waiting_plan_price)
async def msg_dev_plan_price(message: Message, state: FSMContext, db: Database) -> None:
    if not _only_dev(message.from_user.id):
        return
    plan_id = int((await state.get_data())["price_plan_id"])
    try:
        stars_s, txt = [x.strip() for x in (message.text or "").split("|", 1)]
        stars = max(1, int(stars_s))
    except ValueError:
        await message.answer("صيغة غير صحيحة!")
        return
    await db.update_plan_prices(plan_id, stars, txt)
    await state.clear()
    await message.answer("تم تحديث سعر الباقة بنجاح ✅", reply_markup=await dev_panel_kb(db))


@router.callback_query(F.data.regexp(r"^dev:pay_(ok|no):(\d+)$"))
async def cb_dev_pay_decision(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    if not _only_dev(cb.from_user.id):
        return
    action = cb.data.split(":")[1]
    req_id = int(cb.data.split(":")[2])
    req = await db.get_payment_request(req_id)
    if not req or req["status"] != "pending":
        await cb.answer("هذا الطلب تمت معالجته مسبقاً.", show_alert=True)
        return
    uid = int(req["user_id"])
    p = await db.get_plan(int(req["plan_id"]))
    if action == "pay_ok" and p:
        await db.set_payment_request_status(req_id, "approved")
        new_exp = await db.extend_user_days(uid, int(p["default_days"]))
        await db.set_user_plan(uid, int(p["id"]))
        await db.set_user_max_accounts(uid, int(p["max_accounts"]))
        exp_str = new_exp.strftime("%Y-%m-%d %H:%M UTC") if new_exp else "-"
        try:
            await bot.send_message(
                uid,
                f"<blockquote><b>تمت الموافقة على إيصال الدفع! ✅</b>\nتم تفعيل باقة <b>{p['name']}</b> حتى <code>{exp_str}</code>.</blockquote>",
                parse_mode="HTML",
            )
        except Exception:
            pass
        await cb.message.edit_caption(
            (cb.message.caption or "") + "\n\n<b>✅ تم القبول وتفعيل الباقة.</b>",
            parse_mode="HTML",
        )
        await cb.answer("تم تفعيل الباقة ✅")
    else:
        await db.set_payment_request_status(req_id, "rejected")
        try:
            await bot.send_message(
                uid,
                "<blockquote><b>تم رفض إيصال الدفع ❌</b>\nتأكد من صحة التحويل أو تواصل مع المطور.</blockquote>",
                parse_mode="HTML",
            )
        except Exception:
            pass
        await cb.message.edit_caption(
            (cb.message.caption or "") + "\n\n<b>❌ تم رفض الإيصال.</b>",
            parse_mode="HTML",
        )
        await cb.answer("تم رفض الطلب.")
