from __future__ import annotations

import json
import os
import random
import shutil
from datetime import datetime, timezone
from typing import Optional

from aiogram import Bot, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, Message, PreCheckoutQuery
from telethon import TelegramClient, functions
from telethon.errors import SessionPasswordNeededError
from telethon.sessions import StringSession

from config import settings
from database import Database, parse_iso, utc_now_iso
from keyboards import account_detail_kb, force_sub_kb, link_methods_kb, main_menu_kb, styled_btn, timing_kb
from monitor import check_account_health
from prayer_times import detect_location_from_phone, fetch_prayer_times
from session_utils import (
    detect_and_normalize_session,
    sqlite_session_to_string,
    tdata_zip_to_telethon_session,
    verify_telethon_session,
)
from worker import AccountWorkerManager, get_warmup_limits

router = Router()

_PENDING_PHONE_CLIENTS: dict[int, tuple[TelegramClient, str, str]] = {}
_DAY_LABELS = [
    (0, "الإثنين"),
    (1, "الثلاثاء"),
    (2, "الأربعاء"),
    (3, "الخميس"),
    (4, "الجمعة"),
    (5, "السبت"),
    (6, "الأحد"),
]


class UserStates(StatesGroup):
    waiting_redeem_code = State()
    waiting_phone = State()
    waiting_otp = State()
    waiting_2fa = State()
    waiting_session_str = State()
    waiting_session_file = State()
    waiting_tdata_zip = State()
    waiting_new_msg_title = State()
    waiting_new_msg_content = State()
    waiting_msg_buttons = State()
    waiting_bot_pub_target = State()
    waiting_delay_value = State()
    waiting_story_range = State()
    waiting_schedule_hours = State()
    waiting_autojoin_links = State()
    waiting_glist_name = State()
    waiting_glist_ids = State()
    waiting_profile_photo = State()
    waiting_profile_bio = State()
    waiting_profile_username = State()
    waiting_profile_name = State()
    waiting_auto_reply_text = State()
    waiting_payment_proof = State()


def is_dev(user_id: int) -> bool:
    return user_id in settings.developer_ids


async def check_force_sub(bot: Bot, db: Database, user_id: int) -> tuple[bool, list[dict]]:
    if is_dev(user_id):
        return True, []
    channels = await db.list_force_sub_channels()
    missing: list[dict] = []
    for ch in channels:
        try:
            member = await bot.get_chat_member(chat_id=ch["channel_id"], user_id=user_id)
            if member.status in ("left", "kicked"):
                missing.append(ch)
        except Exception:
            missing.append(ch)
    return len(missing) == 0, missing


async def _maybe_reward_referrer(bot: Bot, db: Database, user_id: int) -> None:
    reward = await db.grant_referral_reward_if_eligible(user_id)
    if reward:
        ref_id, hours = reward
        try:
            await bot.send_message(
                ref_id,
                f"<blockquote><b>مكافأة إحالة جديدة! 🎉</b>\nدخل مستخدم عبر رابط دعوتك وتمت إضافة <b>{hours} ساعة</b> إلى اشتراكك تلقائياً.</blockquote>",
                parse_mode="HTML",
            )
        except Exception:
            pass


async def _ensure_sub_and_active(
    bot: Bot, db: Database, user_id: int, reply_target: Message | CallbackQuery
) -> bool:
    ok_fsub, missing = await check_force_sub(bot, db, user_id)
    if not ok_fsub:
        txt = await db.get_text("force_sub")
        kb = await force_sub_kb(db, missing)
        if isinstance(reply_target, CallbackQuery):
            await reply_target.message.edit_text(txt, reply_markup=kb, parse_mode="HTML")
            await reply_target.answer()
        else:
            await reply_target.answer(txt, reply_markup=kb, parse_mode="HTML")
        return False

    if not await db.is_subscription_active(user_id, settings.developer_ids):
        txt = await db.get_text("sub_expired")
        kb = InlineKeyboardMarkup(
            inline_keyboard=[
                [await styled_btn(db, "redeem_code", callback_data="menu:redeem")],
                [await styled_btn(db, "back_home", callback_data="menu:home")],
            ]
        )
        if isinstance(reply_target, CallbackQuery):
            await reply_target.message.edit_text(txt, reply_markup=kb, parse_mode="HTML")
            await reply_target.answer()
        else:
            await reply_target.answer(txt, reply_markup=kb, parse_mode="HTML")
        return False

    return True


async def _check_account_limit(db: Database, user_id: int) -> tuple[bool, int, int]:
    count = await db.count_user_accounts(user_id)
    limit = await db.get_user_max_accounts(user_id)
    if is_dev(user_id):
        return True, count, limit
    return count < limit, count, limit


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    await state.clear()
    user = message.from_user
    if not user:
        return
    referred_by: Optional[int] = None
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) > 1 and parts[1].startswith("ref_"):
        raw_ref = parts[1][4:]
        if raw_ref.isdigit():
            referred_by = int(raw_ref)

    await db.ensure_user(user.id, user.username, user.first_name, referred_by=referred_by)
    ok_fsub, missing = await check_force_sub(bot, db, user.id)
    if not ok_fsub:
        txt = await db.get_text("force_sub")
        await message.answer(txt, reply_markup=await force_sub_kb(db, missing), parse_mode="HTML")
        return

    await _maybe_reward_referrer(bot, db, user.id)
    welcome = await db.get_text("welcome")
    await message.answer(welcome, reply_markup=await main_menu_kb(db, is_dev(user.id)), parse_mode="HTML")


@router.callback_query(F.data == "check_sub")
async def cb_check_sub(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    ok_fsub, missing = await check_force_sub(bot, db, cb.from_user.id)
    if not ok_fsub:
        await cb.answer("لم تشترك في كل القنوات المطلوبة بعد!", show_alert=True)
        await cb.message.edit_text(
            await db.get_text("force_sub"),
            reply_markup=await force_sub_kb(db, missing),
            parse_mode="HTML",
        )
        return
    await _maybe_reward_referrer(bot, db, cb.from_user.id)
    await cb.answer("تم التحقق بنجاح ✅")
    await cb.message.edit_text(
        await db.get_text("welcome"),
        reply_markup=await main_menu_kb(db, is_dev(cb.from_user.id)),
        parse_mode="HTML",
    )


@router.callback_query(F.data == "menu:home")
async def cb_home(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.clear()
    await cb.message.edit_text(
        await db.get_text("welcome"),
        reply_markup=await main_menu_kb(db, is_dev(cb.from_user.id)),
        parse_mode="HTML",
    )
    await cb.answer()


# -------------------------- الاشتراك والإحالة --------------------------
@router.callback_query(F.data == "menu:sub")
async def cb_my_sub(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    u = await db.ensure_user(cb.from_user.id, cb.from_user.username, cb.from_user.first_name)
    exp = parse_iso(u.get("sub_expires_at"))
    now = datetime.now(timezone.utc)
    count = await db.count_user_accounts(cb.from_user.id)
    limit = await db.get_user_max_accounts(cb.from_user.id)
    plan = await db.get_plan(u.get("plan_id"))
    plan_name = plan["name"] if plan else "افتراضية / تجريبية"
    reward_h = await db.get_setting("referral_reward_hours", "24")
    me = await bot.get_me()
    ref_link = f"https://t.me/{me.username}?start=ref_{cb.from_user.id}"

    if is_dev(cb.from_user.id):
        status = "حساب مطور (مفتوح بلا حدود)"
    elif exp and exp > now:
        left = exp - now
        status = f"نشط ✅ (متبقي {left.days} يوم و {left.seconds // 3600} ساعة)\nينتهي: <code>{exp.strftime('%Y-%m-%d %H:%M UTC')}</code>"
    else:
        status = "منتهي ❌"

    text = (
        f"<blockquote><b>حالة اشتراكك والإحالة</b>\n"
        f"الباقة: <b>{plan_name}</b>\n"
        f"الحالة: {status}\n"
        f"الحسابات المربوطة: <b>{count} / {limit}</b>\n\n"
        f"<b>رابط الدعوة:</b> (تكسب <b>{reward_h} ساعة</b> عن كل إحالة)\n"
        f"<code>{ref_link}</code>\n"
        f"عدد إحالاتك: <b>{u.get('referral_count') or 0}</b></blockquote>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [await styled_btn(db, "redeem_code", callback_data="menu:redeem")],
            [await styled_btn(db, "back_home", callback_data="menu:home")],
        ]
    )
    await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@router.callback_query(F.data == "menu:redeem")
async def cb_redeem(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(UserStates.waiting_redeem_code)
    await cb.message.edit_text(
        "<blockquote>أرسل الآن <b>كود الاشتراك</b> لتفعيله على حسابك:</blockquote>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[await styled_btn(db, "back_home", callback_data="menu:home")]]
        ),
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(UserStates.waiting_redeem_code)
async def msg_redeem_code(message: Message, state: FSMContext, db: Database) -> None:
    await state.clear()
    ok, reply = await db.redeem_code(message.from_user.id, message.text or "")
    await message.answer(
        f"<blockquote>{reply}</blockquote>",
        reply_markup=await main_menu_kb(db, is_dev(message.from_user.id)),
        parse_mode="HTML",
    )


# -------------------------- فولدرات الجروبات (Group Lists) --------------------------
@router.callback_query(F.data == "menu:glists")
async def cb_glists_menu(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    if not await _ensure_sub_and_active(bot, db, cb.from_user.id, cb):
        return
    glists = await db.list_group_lists(cb.from_user.id)
    rows = [[InlineKeyboardButton(text="➕ إنشاء فولدر جديد", callback_data="glist:add", style="success")]]
    for gl in glists:
        cnt = len(Database.decode_list_group_ids(gl))
        rows.append(
            [InlineKeyboardButton(text=f"رسالة {gl['name']}", callback_data=f"glist:msg:{gl['id']}", style="primary"), InlineKeyboardButton(text=f"حذف ({cnt})", callback_data=f"glist:del:{gl['id']}", style="danger")]
        )
    rows.append([await styled_btn(db, "back_home", callback_data="menu:home")])
    await cb.message.edit_text(
        "<blockquote><b>فولدرات الجروبات (Group Lists)</b>\nقسّم جروباتك إلى فئات (مثل: جروبات بيع، برمجة) وطبقها على أي حساب بضغطة واحدة.</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data == "glist:add")
async def cb_glist_add(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(UserStates.waiting_glist_name)
    await cb.message.edit_text("<blockquote>أرسل اسم الفولدر الجديد (مثال: <code>جروبات بيع</code>):</blockquote>", parse_mode="HTML")
    await cb.answer()


@router.message(UserStates.waiting_glist_name)
async def msg_glist_name(message: Message, state: FSMContext) -> None:
    await state.update_data(glist_name=(message.text or "فولدر").strip()[:40])
    await state.set_state(UserStates.waiting_glist_ids)
    await message.answer(
        "<blockquote>أرسل آيديات الجروبات (كل ID في سطر أو مفصولة بمسافة/فاصلة)، مثال:\n<code>-1001234567890\n-1009876543210</code></blockquote>",
        parse_mode="HTML",
    )


@router.message(UserStates.waiting_glist_ids)
async def msg_glist_ids(message: Message, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    name = data.get("glist_name", "فولدر")
    await state.clear()
    raw = (message.text or "").replace(",", " ").replace("\n", " ")
    ids: list[int] = []
    for tok in raw.split():
        try:
            ids.append(int(tok))
        except ValueError:
            pass
    if not ids:
        await message.answer("لم يتم العثور على آيديات أرقام صالحة!")
        return
    await db.create_group_list(message.from_user.id, name, sorted(set(ids)))
    await message.answer(
        f"تم إنشاء الفولدر <b>{name}</b> بعدد <b>{len(set(ids))}</b> جروب ✅",
        reply_markup=await main_menu_kb(db, is_dev(message.from_user.id)),
        parse_mode="HTML",
    )


@router.callback_query(F.data.regexp(r"^glist:del:(\d+)$"))
async def cb_glist_del(cb: CallbackQuery, db: Database) -> None:
    lid = int(cb.data.split(":")[2])
    await db.delete_group_list(cb.from_user.id, lid)
    await cb.answer("تم حذف الفولدر.")
    await cb_glists_menu(cb, cb.bot, db)


# -------------------------- ربط الحسابات --------------------------
@router.callback_query(F.data == "menu:link")
async def cb_link_menu(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    if not await _ensure_sub_and_active(bot, db, cb.from_user.id, cb):
        return
    ok, count, limit = await _check_account_limit(db, cb.from_user.id)
    if not ok:
        txt = await db.get_text("account_limit")
        await cb.message.edit_text(
            f"{txt}\n(المربوط حالياً: <b>{count}/{limit}</b>)",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[await styled_btn(db, "back_home", callback_data="menu:home")]]
            ),
            parse_mode="HTML",
        )
        await cb.answer()
        return
    await cb.message.edit_text(
        f"<blockquote><b>اختر طريقة ربط الحساب</b>\nالحسابات المربوطة: <b>{count}/{limit}</b></blockquote>",
        reply_markup=await link_methods_kb(db),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data == "link:phone")
async def cb_link_phone(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(UserStates.waiting_phone)
    await cb.message.edit_text(
        "<blockquote>أرسل رقم الهاتف مع كود الدولة (مثال: <code>+201012345678</code>):</blockquote>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[await styled_btn(db, "back_home", callback_data="menu:link")]]
        ),
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(UserStates.waiting_phone)
async def msg_phone(message: Message, state: FSMContext, db: Database) -> None:
    phone = (message.text or "").strip().replace(" ", "")
    if not phone.startswith("+") or not phone[1:].isdigit():
        await message.answer("الرجاء إرسال الرقم بشكل صحيح مع علامة + وكود الدولة.")
        return
    client = TelegramClient(StringSession(), settings.api_id, settings.api_hash)
    await client.connect()
    try:
        sent = await client.send_code_request(phone)
        _PENDING_PHONE_CLIENTS[message.from_user.id] = (client, phone, sent.phone_code_hash)
        await state.set_state(UserStates.waiting_otp)
        await message.answer(
            "<blockquote>تم إرسال كود التحقق. أرسل الكود مفصولاً بمسافات (مثال: <code>1 2 3 4 5</code>):</blockquote>",
            parse_mode="HTML",
        )
    except Exception as exc:
        await client.disconnect()
        await state.clear()
        await message.answer(f"تعذر إرسال الكود: <code>{exc}</code>", parse_mode="HTML")


@router.message(UserStates.waiting_otp)
async def msg_otp(message: Message, state: FSMContext, db: Database) -> None:
    pending = _PENDING_PHONE_CLIENTS.get(message.from_user.id)
    if not pending:
        await state.clear()
        await message.answer("انتهت الجلسة، ابدأ من جديد.")
        return
    client, phone, code_hash = pending
    code = "".join(ch for ch in (message.text or "") if ch.isdigit())
    try:
        await client.sign_in(phone=phone, code=code, phone_code_hash=code_hash)
    except SessionPasswordNeededError:
        await state.set_state(UserStates.waiting_2fa)
        await message.answer("<blockquote>أرسل كلمة مرور التحقق بخطوتين (2FA):</blockquote>", parse_mode="HTML")
        return
    except Exception as exc:
        await client.disconnect()
        _PENDING_PHONE_CLIENTS.pop(message.from_user.id, None)
        await state.clear()
        await message.answer(f"فشل التحقق: <code>{exc}</code>", parse_mode="HTML")
        return
    await _finalize_phone_login(message, state, db, client)


@router.message(UserStates.waiting_2fa)
async def msg_2fa(message: Message, state: FSMContext, db: Database) -> None:
    pending = _PENDING_PHONE_CLIENTS.get(message.from_user.id)
    if not pending:
        await state.clear()
        return
    client, _phone, _code_hash = pending
    try:
        await client.sign_in(password=(message.text or "").strip())
    except Exception as exc:
        await client.disconnect()
        _PENDING_PHONE_CLIENTS.pop(message.from_user.id, None)
        await state.clear()
        await message.answer(f"كلمة المرور غير صحيحة: <code>{exc}</code>", parse_mode="HTML")
        return
    await _finalize_phone_login(message, state, db, client)


async def _finalize_phone_login(
    message: Message, state: FSMContext, db: Database, client: TelegramClient
) -> None:
    try:
        session_str = StringSession.save(client.session)
        me = await client.get_me()
        acc_id = await db.add_account(
            user_id=message.from_user.id,
            tg_user_id=me.id,
            phone=getattr(me, "phone", None) or "",
            first_name=getattr(me, "first_name", None) or "",
            username=getattr(me, "username", None) or "",
            session_str=session_str,
        )
        await message.answer(
            f"<blockquote>تم ربط الحساب بنجاح ✅\nالاسم: <b>{me.first_name}</b></blockquote>",
            reply_markup=await account_detail_kb(db, await db.get_account(acc_id)),
            parse_mode="HTML",
        )
    finally:
        await client.disconnect()
        _PENDING_PHONE_CLIENTS.pop(message.from_user.id, None)
        await state.clear()


@router.callback_query(F.data == "link:str")
async def cb_link_str(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(UserStates.waiting_session_str)
    await cb.message.edit_text(
        "<blockquote>أرسل كود جلسة <b>Telethon</b> أو <b>Pyrogram</b>:</blockquote>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[await styled_btn(db, "back_home", callback_data="menu:link")]]
        ),
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(UserStates.waiting_session_str)
async def msg_session_str(message: Message, state: FSMContext, db: Database) -> None:
    await state.clear()
    try:
        telethon_str = detect_and_normalize_session(message.text or "")
        info = await verify_telethon_session(telethon_str, settings.api_id, settings.api_hash)
        acc_id = await db.add_account(
            user_id=message.from_user.id,
            tg_user_id=int(info["tg_user_id"]),
            phone=str(info["phone"]),
            first_name=str(info["first_name"]),
            username=str(info["username"]),
            session_str=telethon_str,
        )
        await message.answer(
            f"<blockquote>تم ربط الجلسة بنجاح ✅\nالاسم: <b>{info['first_name']}</b></blockquote>",
            reply_markup=await account_detail_kb(db, await db.get_account(acc_id)),
            parse_mode="HTML",
        )
    except Exception as exc:
        await message.answer(f"فشل ربط الجلسة: <code>{exc}</code>", parse_mode="HTML")


@router.callback_query(F.data == "link:file")
async def cb_link_file(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    await state.set_state(UserStates.waiting_session_file)
    await cb.message.edit_text("<blockquote>أرسل ملف الجلسة <code>.session</code>:</blockquote>", parse_mode="HTML")
    await cb.answer()


@router.message(UserStates.waiting_session_file, F.document)
async def msg_session_file(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    await state.clear()
    doc = message.document
    if not doc or not (doc.file_name or "").endswith(".session"):
        await message.answer("الرجاء إرسال ملف ينتهي بـ <code>.session</code>.", parse_mode="HTML")
        return
    dest = os.path.join(settings.sessions_dir, f"{message.from_user.id}_{random.randint(1000,9999)}.session")
    try:
        await bot.download(doc.file_id, destination=dest)
        telethon_str = sqlite_session_to_string(dest)
        info = await verify_telethon_session(telethon_str, settings.api_id, settings.api_hash)
        acc_id = await db.add_account(
            user_id=message.from_user.id,
            tg_user_id=int(info["tg_user_id"]),
            phone=str(info["phone"]),
            first_name=str(info["first_name"]),
            username=str(info["username"]),
            session_str=telethon_str,
        )
        await message.answer(
            f"<blockquote>تم ربط ملف .session بنجاح ✅\nالاسم: <b>{info['first_name']}</b></blockquote>",
            reply_markup=await account_detail_kb(db, await db.get_account(acc_id)),
            parse_mode="HTML",
        )
    except Exception as exc:
        await message.answer(f"فشل قراءة الملف: <code>{exc}</code>", parse_mode="HTML")
    finally:
        if os.path.isfile(dest):
            os.remove(dest)


@router.callback_query(F.data == "link:tdata")
async def cb_link_tdata(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(UserStates.waiting_tdata_zip)
    await cb.message.edit_text("<blockquote>أرسل أرشيف <code>tdata.zip</code>:</blockquote>", parse_mode="HTML")
    await cb.answer()


@router.message(UserStates.waiting_tdata_zip, F.document)
async def msg_tdata_zip(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    await state.clear()
    doc = message.document
    if not doc or not (doc.file_name or "").lower().endswith(".zip"):
        await message.answer("الرجاء إرسال ملف <code>.zip</code>.", parse_mode="HTML")
        return
    tag = f"{message.from_user.id}_{random.randint(1000,9999)}"
    zip_path = os.path.join(settings.sessions_dir, f"tdata_{tag}.zip")
    extract_dir = os.path.join(settings.sessions_dir, f"tdata_{tag}")
    try:
        await bot.download(doc.file_id, destination=zip_path)
        telethon_str = await tdata_zip_to_telethon_session(
            zip_path, extract_dir, settings.api_id, settings.api_hash
        )
        info = await verify_telethon_session(telethon_str, settings.api_id, settings.api_hash)
        acc_id = await db.add_account(
            user_id=message.from_user.id,
            tg_user_id=int(info["tg_user_id"]),
            phone=str(info["phone"]),
            first_name=str(info["first_name"]),
            username=str(info["username"]),
            session_str=telethon_str,
        )
        await message.answer(
            f"<blockquote>تم تحويل وربط tdata بنجاح ✅\nالاسم: <b>{info['first_name']}</b></blockquote>",
            reply_markup=await account_detail_kb(db, await db.get_account(acc_id)),
            parse_mode="HTML",
        )
    except Exception as exc:
        await message.answer(f"تعذر تحويل tdata: <code>{exc}</code>", parse_mode="HTML")
    finally:
        if os.path.isfile(zip_path):
            os.remove(zip_path)
        shutil.rmtree(extract_dir, ignore_errors=True)


# -------------------------- قائمة الحسابات وتفاصيل الحساب --------------------------
@router.callback_query(F.data == "menu:accounts")
async def cb_accounts(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    if not await _ensure_sub_and_active(bot, db, cb.from_user.id, cb):
        return
    accounts = await db.list_user_accounts(cb.from_user.id)
    if not accounts:
        await cb.message.edit_text(
            await db.get_text("no_accounts"),
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[
                    [await styled_btn(db, "link_account", callback_data="menu:link")],
                    [await styled_btn(db, "back_home", callback_data="menu:home")],
                ]
            ),
            parse_mode="HTML",
        )
        await cb.answer()
        return

    rows = [
        [
            InlineKeyboardButton(
                text=f"{'🟢' if acc['is_running'] else '🔴'} {acc['first_name'] or 'حساب'} (+{acc['phone'] or '-'})",
                callback_data=f"acc:{acc['id']}:open",
                style="success" if acc["is_running"] else "primary",
            )
        ]
        for acc in accounts
    ]
    rows.append([await styled_btn(db, "back_home", callback_data="menu:home")])
    await cb.message.edit_text(
        "<blockquote>اختر الحساب للتحكم في النشر والإعدادات:</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


async def _format_account_summary(db: Database, acc: dict) -> str:
    msg_ids = db.decode_message_ids(acc)
    rot_ar = "بالتناوب" if (acc.get("msg_rotation_mode") or "cycle") == "cycle" else "عشوائي"
    gmode = acc.get("selected_groups_mode") or "all"
    if gmode == "list":
        gl = await db.get_group_list(acc.get("selected_group_list_id"))
        groups_mode = f"فولدر: {gl['name']}" if gl else "فولدر غير موجود"
    elif gmode == "selected":
        groups_mode = f"{len(db.decode_groups(acc))} جروب محدد"
    else:
        groups_mode = "كل الجروبات"
    post_mode = "كل جروب بفارق الوقت" if acc["post_mode"] == "per_group" else "كل الجروبات بعد فارق الوقت"
    unit_map = {"seconds": "ثانية", "minutes": "دقيقة", "hours": "ساعة"}
    unit_ar = unit_map.get(acc["delay_unit"], acc["delay_unit"])
    delay_txt = (
        f"ثابت: {acc['delay_min']} {unit_ar}"
        if acc["delay_type"] == "fixed"
        else f"متغير: {acc['delay_min']}-{acc['delay_max']} {unit_ar}"
    )
    city, country, _ = detect_location_from_phone(acc.get("phone") or "")
    status = "يعمل الآن 🟢" if acc["is_running"] else "متوقف 🔴"
    sched_txt = (
        f"{acc.get('active_start_hour', 10)}:00–{acc.get('active_end_hour', 23)}:00"
        if acc.get("schedule_enabled")
        else "24 ساعة"
    )
    warmup_cap, warmup_mult = get_warmup_limits(acc)
    warmup_txt = f"مفعّل ({warmup_cap or 'مفتوح'}/يوم | {warmup_mult}x)" if acc.get("warmup_enabled") else "معطّل"
    skip_txt = "مفعّل" if acc.get("smart_skip") else "معطّل"
    del_txt = "مفعّل" if acc.get("delete_prev_msg") else "معطّل"
    return (
        f"<blockquote><b>إدارة الحساب: {acc['first_name']}</b>\n"
        f"الرقم: <code>+{acc['phone'] or '-'}</code> | {country} ({city})\n"
        f"الحالة: <b>{status}</b> | الجروبات: <b>{groups_mode}</b>\n"
        f"الرسائل: <b>{len(msg_ids)}</b> ({rot_ar}) | الطريقة: <b>{post_mode}</b>\n"
        f"المهلة: <b>{delay_txt}</b> | الجدولة: <b>{sched_txt}</b>\n"
        f"Smart Skip: <b>{skip_txt}</b> | حذف السابقة: <b>{del_txt}</b> | الإحماء: <b>{warmup_txt}</b></blockquote>"
    )


@router.callback_query(F.data.regexp(r"^acc:(\d+):open$"))
async def cb_acc_open(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        await cb.answer("الحساب غير موجود.", show_alert=True)
        return
    await cb.message.edit_text(
        await _format_account_summary(db, acc),
        reply_markup=await account_detail_kb(db, acc),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):(start|stop)$"))
async def cb_acc_toggle_run(cb: CallbackQuery, db: Database, worker: AccountWorkerManager) -> None:
    parts = cb.data.split(":")
    acc_id, action = int(parts[1]), parts[2]
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    if action == "start":
        if not db.decode_message_ids(acc):
            await cb.answer("حدد رسالة نشر واحدة على الأقل أولاً!", show_alert=True)
            return
        await worker.start_account(acc_id)
        await cb.answer("تم تشغيل النشر التلقائي ✅")
    else:
        await worker.stop_account(acc_id)
        await cb.answer("تم إيقاف النشر ⛔")
    acc = await db.get_account(acc_id, cb.from_user.id)
    await cb.message.edit_text(
        await _format_account_summary(db, acc),
        reply_markup=await account_detail_kb(db, acc),
        parse_mode="HTML",
    )


@router.callback_query(F.data.regexp(r"^acc:(\d+):delete$"))
async def cb_acc_delete(cb: CallbackQuery, db: Database, worker: AccountWorkerManager) -> None:
    acc_id = int(cb.data.split(":")[1])
    await worker.stop_account(acc_id)
    await db.delete_account(acc_id, cb.from_user.id)
    await cb.answer("تم حذف الحساب.", show_alert=True)
    await cb.message.edit_text(
        "<blockquote>تم حذف الحساب بنجاح.</blockquote>",
        reply_markup=await main_menu_kb(db, is_dev(cb.from_user.id)),
        parse_mode="HTML",
    )


# -------------------------- استنساخ إعدادات الحساب (Clone Config) --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):clone$"))
async def cb_acc_clone(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    others = [a for a in await db.list_user_accounts(cb.from_user.id) if a["id"] != acc_id]
    if not others:
        await cb.answer("لا يوجد حساب آخر لنسخ إعداداته!", show_alert=True)
        return
    rows = [
        [
            InlineKeyboardButton(
                text=f"نسخ من: {a['first_name'] or 'حساب'} (+{a['phone'] or '-'})",
                callback_data=f"acc:{acc_id}:clone_from:{a['id']}",
                style="primary",
            )
        ]
        for a in others
    ]
    rows.append([await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")])
    await cb.message.edit_text(
        "<blockquote>اختر الحساب الذي تريد نسخ كل إعداداته (الرسائل، المهلة، الجدولة، الحماية الذكية، الجروبات) إلى هذا الحساب:</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):clone_from:(\d+)$"))
async def cb_acc_clone_do(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    dst_id, src_id = int(parts[1]), int(parts[3])
    ok = await db.clone_account_config(src_id, dst_id, cb.from_user.id)
    if ok:
        await cb.answer("تم استنساخ الإعدادات بنجاح ✅", show_alert=True)
    else:
        await cb.answer("فشل النسخ.", show_alert=True)
    acc = await db.get_account(dst_id, cb.from_user.id)
    await cb.message.edit_text(
        await _format_account_summary(db, acc),
        reply_markup=await account_detail_kb(db, acc),
        parse_mode="HTML",
    )


# -------------------------- الانضمام التلقائي الآمن للجروبات --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):autojoin$"))
async def cb_acc_autojoin(cb: CallbackQuery, state: FSMContext) -> None:
    acc_id = int(cb.data.split(":")[1])
    await state.update_data(target_acc_id=acc_id)
    await state.set_state(UserStates.waiting_autojoin_links)
    await cb.message.edit_text(
        "<blockquote><b>الانضمام التلقائي الآمن للجروبات</b>\nأرسل روابط الجروبات (كل رابط في سطر).\nسينضم الحساب تلقائياً بمعدل <b>جروب واحد كل 5 إلى 10 دقائق</b> لتجنب التقييد.</blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(UserStates.waiting_autojoin_links)
async def msg_autojoin_links(message: Message, state: FSMContext, db: Database, worker: AccountWorkerManager) -> None:
    data = await state.get_data()
    acc_id = int(data["target_acc_id"])
    await state.clear()
    links = [ln.strip() for ln in (message.text or "").splitlines() if ln.strip()]
    if not links:
        await message.answer("لم يتم إرسال أي روابط!")
        return
    worker.start_auto_join(acc_id, message.from_user.id, links, min_min=5, max_min=10)
    acc = await db.get_account(acc_id, message.from_user.id)
    await message.answer(
        f"<blockquote>تم بدء الانضمام التلقائي لـ <b>{len(links)}</b> جروب في الخلفية ✅\nسيصلك تقرير فور الانتهاء.</blockquote>",
        reply_markup=await account_detail_kb(db, acc),
        parse_mode="HTML",
    )


# -------------------------- القائمة السوداء التلقائية --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):blacklist$"))
async def cb_acc_blacklist(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    items = await db.list_blacklisted_groups(acc_id)
    if not items:
        await cb.answer("القائمة السوداء فارغة حالياً ✅", show_alert=True)
        return
    rows = [
        [
            InlineKeyboardButton(
                text=f"إزالة: {it['title'] or it['chat_id']} ({it['reason']})",
                callback_data=f"acc:{acc_id}:bl_rm:{it['chat_id']}",
                style="danger",
            )
        ]
        for it in items[:15]
    ]
    rows.append([await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")])
    await cb.message.edit_text(
        f"<blockquote><b>القائمة السوداء التلقائية ({len(items)})</b>\nاضغط على أي جروب لإزالته من الحظر.</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):bl_rm:(-?\d+)$"))
async def cb_acc_bl_rm(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    acc_id, chat_id = int(parts[1]), int(parts[3])
    await db.remove_from_blacklist(acc_id, chat_id)
    await cb.answer("تمت إزالة الجروب من القائمة السوداء.")
    cb.data = f"acc:{acc_id}:blacklist"
    await cb_acc_blacklist(cb, db)


# -------------------------- تقرير اليوم وفحص صحة الجلسة --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):stats$"))
async def cb_acc_stats(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    st = await db.get_today_stats(acc_id)
    text = (
        f"<blockquote><b>تقرير النشر اليومي ({st['date_str']})</b>\n"
        f"✅ تم الإرسال بنجاح: <b>{st['sent_count']}</b>\n"
        f"⏳ تخطي/انتظار SlowMode: <b>{st['slowmode_fail']}</b>\n"
        f"🚫 ممنوع/محظور كتابة: <b>{st['forbidden_fail']}</b>\n"
        f"⚠️ تقييد FloodWait: <b>{st['flood_fail']}</b>\n"
        f"❌ أخطاء أخرى: <b>{st['other_fail']}</b>\n"
        f"آخر خطأ: <code>{st['last_error'] or 'لا يوجد'}</code>\n\n"
        f"<b>حالة الجلسة:</b> <code>{acc.get('health_status') or 'unknown'}</code>\n"
        f"{acc.get('health_detail') or ''}</blockquote>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔍 فحص الجلسة و SpamBot الآن", callback_data=f"acc:{acc_id}:health_check", style="success")],
            [await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")],
        ]
    )
    await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):health_check$"))
async def cb_acc_health_check(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    await cb.answer("جاري فحص الجلسة...")
    status, detail = await check_account_health(acc, check_spambot=True)
    await db.update_account_health(acc_id, status, detail)
    cb.data = f"acc:{acc_id}:stats"
    await cb_acc_stats(cb, db)


# -------------------------- تحديد جروبات النشر (يدعم الفولدرات) --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):groups:(\d+)$"))
async def cb_acc_groups(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    acc_id, page = int(parts[1]), int(parts[3])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    selected = set(db.decode_groups(acc))
    is_all = acc["selected_groups_mode"] == "all"
    glists = await db.list_group_lists(cb.from_user.id)

    groups: list[tuple[int, str]] = []
    client = TelegramClient(StringSession(acc["session_str"]), settings.api_id, settings.api_hash)
    await client.connect()
    try:
        async for dialog in client.iter_dialogs():
            if dialog.is_group:
                groups.append((dialog.id, (dialog.name or "جروب")[:28]))
    finally:
        await client.disconnect()

    per_page = 7
    total_pages = max(1, (len(groups) + per_page - 1) // per_page)
    page = min(page, total_pages - 1)
    chunk = groups[page * per_page : (page + 1) * per_page]

    rows = [
        [
            InlineKeyboardButton(
                text=f"{'✅ ' if is_all else ''}تحديد كل الجروبات ({len(groups)})",
                callback_data=f"acc:{acc_id}:g_all",
                style="success" if is_all else "primary",
            )
        ]
    ]
    for gl in glists:
        is_this_list = acc.get("selected_groups_mode") == "list" and acc.get("selected_group_list_id") == gl["id"]
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{'📁✅ ' if is_this_list else '📁 '}{gl['name']} ({len(Database.decode_list_group_ids(gl))})",
                    callback_data=f"acc:{acc_id}:g_list:{gl['id']}",
                    style="success" if is_this_list else "primary",
                )
            ]
        )
    for gid, gname in chunk:
        picked = (acc.get("selected_groups_mode") == "selected") and (gid in selected)
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{'✅ ' if picked else '⬜ '}{gname}",
                    callback_data=f"acc:{acc_id}:g_tog:{gid}:{page}",
                    style="success" if picked else "primary",
                )
            ]
        )

    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(text="السابق", callback_data=f"acc:{acc_id}:groups:{page-1}", style="primary"))
    if page < total_pages - 1:
        nav.append(InlineKeyboardButton(text="التالي", callback_data=f"acc:{acc_id}:groups:{page+1}", style="primary"))
    if nav:
        rows.append(nav)
    rows.append([await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")])

    await cb.message.edit_text(
        f"<blockquote><b>تحديد جروبات النشر أو الفولدر</b> (صفحة {page+1}/{total_pages})</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):g_all$"))
async def cb_acc_g_all(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    await db.update_account_fields(acc_id, selected_groups_mode="all", selected_group_list_id=None)
    await cb.answer("تم تفعيل كل الجروبات ✅")
    cb.data = f"acc:{acc_id}:groups:0"
    await cb_acc_groups(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):g_list:(\d+)$"))
async def cb_acc_g_list(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    acc_id, list_id = int(parts[1]), int(parts[3])
    await db.update_account_fields(acc_id, selected_groups_mode="list", selected_group_list_id=list_id)
    await cb.answer("تم تطبيق الفولدر ✅")
    cb.data = f"acc:{acc_id}:groups:0"
    await cb_acc_groups(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):g_tog:(-?\d+):(\d+)$"))
async def cb_acc_g_tog(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    acc_id, gid, page = int(parts[1]), int(parts[3]), int(parts[4])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    selected = set(db.decode_groups(acc))
    if gid in selected:
        selected.remove(gid)
    else:
        selected.add(gid)
    await db.update_account_fields(
        acc_id,
        selected_groups_mode="selected",
        selected_group_list_id=None,
        selected_groups_json=json.dumps(list(selected)),
    )
    cb.data = f"acc:{acc_id}:groups:{page}"
    await cb_acc_groups(cb, db)


# -------------------------- المهلة وطريقة النشر --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):timing$"))
async def cb_acc_timing(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    await cb.message.edit_text(
        await _format_account_summary(db, acc) + "\n\nاختر طريقة النشر، نوع المهلة (ثابت/متغير)، ثم وحدة الوقت:",
        reply_markup=await timing_kb(db, acc_id),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):pmode:(per_group|after_all)$"))
async def cb_acc_pmode(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    await db.update_account_fields(int(parts[1]), post_mode=parts[3])
    cb.data = f"acc:{parts[1]}:timing"
    await cb_acc_timing(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):dtype:(fixed|random)$"))
async def cb_acc_dtype(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    await db.update_account_fields(int(parts[1]), delay_type=parts[3])
    cb.data = f"acc:{parts[1]}:timing"
    await cb_acc_timing(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):unit:(seconds|minutes|hours)$"))
async def cb_acc_unit(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    parts = cb.data.split(":")
    acc_id, unit = int(parts[1]), parts[3]
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    await db.update_account_fields(acc_id, delay_unit=unit)
    await state.update_data(target_acc_id=acc_id, delay_type=acc["delay_type"])
    await state.set_state(UserStates.waiting_delay_value)
    prompt = (
        "<blockquote>أرسل المدى العشوائي بالصيغة <code>20-60</code>:</blockquote>"
        if acc["delay_type"] == "random"
        else "<blockquote>أرسل رقم المهلة الثابتة (مثال: <code>20</code>):</blockquote>"
    )
    await cb.message.edit_text(prompt, parse_mode="HTML")
    await cb.answer()


@router.message(UserStates.waiting_delay_value)
async def msg_delay_value(message: Message, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    acc_id = int(data["target_acc_id"])
    dtype = data["delay_type"]
    raw = (message.text or "").strip().replace(" ", "")
    try:
        if dtype == "random" and "-" in raw:
            a, b = map(int, raw.split("-", 1))
            dmin, dmax = max(1, min(a, b)), max(1, max(a, b))
        else:
            val = max(1, int(raw))
            dmin, dmax = val, val
    except ValueError:
        await message.answer("صيغة غير صحيحة!")
        return
    await db.update_account_fields(acc_id, delay_min=dmin, delay_max=dmax)
    await state.clear()
    acc = await db.get_account(acc_id, message.from_user.id)
    await message.answer(
        "تم حفظ المهلة ✅\n" + await _format_account_summary(db, acc),
        reply_markup=await account_detail_kb(db, acc),
        parse_mode="HTML",
    )


# -------------------------- الجدولة (ساعات وأيام) --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):sched_menu$"))
async def cb_sched_menu(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    on = bool(acc.get("schedule_enabled"))
    days = set(db.decode_active_days(acc))
    rows = [
        [
            InlineKeyboardButton(
                text=f"الجدولة: {'تعطيل (24 ساعة)' if on else 'تفعيل الجدولة'}",
                callback_data=f"acc:{acc_id}:sched_toggle",
                style="danger" if on else "success",
            )
        ],
        [
            InlineKeyboardButton(
                text=f"ساعات العمل ({acc.get('active_start_hour', 10)}:00 - {acc.get('active_end_hour', 23)}:00)",
                callback_data=f"acc:{acc_id}:sched_hours",
                style="primary",
            )
        ],
    ]
    day_row: list[InlineKeyboardButton] = []
    for d_idx, d_name in _DAY_LABELS:
        picked = d_idx in days
        day_row.append(
            InlineKeyboardButton(
                text=f"{'✅' if picked else '⬜'} {d_name}",
                callback_data=f"acc:{acc_id}:sched_day:{d_idx}",
                style="success" if picked else "danger",
            )
        )
        if len(day_row) == 3:
            rows.append(day_row)
            day_row = []
    if day_row:
        rows.append(day_row)
    rows.append([await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")])
    await cb.message.edit_text(
        "<blockquote><b>الجدولة بالساعة والأيام (Quiet Hours)</b></blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):sched_toggle$"))
async def cb_sched_toggle(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if acc:
        await db.update_account_fields(acc_id, schedule_enabled=0 if acc.get("schedule_enabled") else 1)
    cb.data = f"acc:{acc_id}:sched_menu"
    await cb_sched_menu(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):sched_day:(\d)$"))
async def cb_sched_day(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    acc_id, day_idx = int(parts[1]), int(parts[3])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if acc:
        days = set(db.decode_active_days(acc))
        days.discard(day_idx) if day_idx in days else days.add(day_idx)
        await db.update_account_fields(acc_id, active_days_json=json.dumps(sorted(days)))
    cb.data = f"acc:{acc_id}:sched_menu"
    await cb_sched_menu(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):sched_hours$"))
async def cb_sched_hours(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(target_acc_id=int(cb.data.split(":")[1]))
    await state.set_state(UserStates.waiting_schedule_hours)
    await cb.message.edit_text("<blockquote>أرسل ساعات العمل (مثال: <code>10-23</code>):</blockquote>", parse_mode="HTML")
    await cb.answer()


@router.message(UserStates.waiting_schedule_hours)
async def msg_sched_hours(message: Message, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    acc_id = int(data["target_acc_id"])
    try:
        sh, eh = map(int, (message.text or "").strip().split("-", 1))
        if not (0 <= sh <= 23 and 0 <= eh <= 23):
            raise ValueError
    except ValueError:
        await message.answer("أرسل بصيغة <code>10-23</code>.", parse_mode="HTML")
        return
    await db.update_account_fields(acc_id, schedule_enabled=1, active_start_hour=sh, active_end_hour=eh)
    await state.clear()
    acc = await db.get_account(acc_id, message.from_user.id)
    await message.answer(
        f"تم ضبط ساعات العمل: <b>{sh}:00 – {eh}:00</b> ✅",
        reply_markup=await account_detail_kb(db, acc),
        parse_mode="HTML",
    )


# -------------------------- الحماية الذكية (الاستوريهات + Smart Skip + حذف السابقة + الإحماء) --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):smart_menu$"))
async def cb_smart_menu(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    on = bool(acc["smart_protection"])
    skip_on = bool(acc.get("smart_skip"))
    del_on = bool(acc.get("delete_prev_msg"))
    warm_on = bool(acc.get("warmup_enabled"))
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"مشاهدة الاستوريهات: {'إيقاف' if on else 'تفعيل'}",
                    callback_data=f"acc:{acc_id}:toggle_smart",
                    style="danger" if on else "success",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"تخطي الجروب الذكي (Smart Skip): {'مفعّل ✅' if skip_on else 'معطّل ❌'}",
                    callback_data=f"acc:{acc_id}:toggle_skip",
                    style="success" if skip_on else "primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"حذف آخر رسالة قبل النشر: {'مفعّل ✅' if del_on else 'معطّل ❌'}",
                    callback_data=f"acc:{acc_id}:toggle_delprev",
                    style="success" if del_on else "danger",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"الإحماء التدريجي (Warm-up): {'مفعّل ✅' if warm_on else 'معطّل ❌'}",
                    callback_data=f"acc:{acc_id}:toggle_warmup",
                    style="success" if warm_on else "primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"التفاعل التلقائي (Auto-Reaction): {'مفعّل ✅' if acc.get('auto_reaction') else 'معطّل ❌'}",
                    callback_data=f"acc:{acc_id}:toggle_autoreact",
                    style="success" if acc.get('auto_reaction') else "primary",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"الرد التلقائي على الخاص: {'مفعّل ✅' if acc.get('auto_reply_enabled') else 'معطّل ❌'}",
                    callback_data=f"acc:{acc_id}:toggle_autoreply",
                    style="success" if acc.get('auto_reply_enabled') else "primary",
                ),
                InlineKeyboardButton(
                    text="نص الرد",
                    callback_data=f"acc:{acc_id}:set_autoreply",
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"فترة الاستوريهات ({acc['story_min_min']}-{acc['story_max_min']} د)",
                    callback_data=f"acc:{acc_id}:story_range",
                    style="primary",
                )
            ],
            [await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")],
        ]
    )
    await cb.message.edit_text(
        (
            "<blockquote><b>الحماية الذكية (Smart Protection)</b>\n"
            "• مشاهدة استوريهات الأعضاء عشوائياً.\n"
            "• <b>Smart Skip</b>: يتخطى الجروب لو آخر رسالة فيه هي رسالتك أنت.\n"
            "• حذف آخر رسالة للحساب قبل نشر الجديدة.\n"
            "• الإحماء التدريجي للحسابات الجديدة.</blockquote>"
        ),
        reply_markup=kb,
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):toggle_smart$"))
async def cb_toggle_smart(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    if not acc["smart_protection"] and not await db.user_allows_smart_protection(cb.from_user.id, settings.developer_ids):
        await cb.answer("باقتك الحالية لا تدعم الحماية الذكية.", show_alert=True)
        return
    await db.update_account_fields(acc_id, smart_protection=0 if acc["smart_protection"] else 1)
    cb.data = f"acc:{acc_id}:smart_menu"
    await cb_smart_menu(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):toggle_skip$"))
async def cb_toggle_skip(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if acc:
        await db.update_account_fields(acc_id, smart_skip=0 if acc.get("smart_skip") else 1)
    cb.data = f"acc:{acc_id}:smart_menu"
    await cb_smart_menu(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):toggle_delprev$"))
async def cb_toggle_delprev(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if acc:
        await db.update_account_fields(acc_id, delete_prev_msg=0 if acc.get("delete_prev_msg") else 1)
    cb.data = f"acc:{acc_id}:smart_menu"
    await cb_smart_menu(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):toggle_warmup$"))
async def cb_toggle_warmup(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if acc:
        new_val = 0 if acc.get("warmup_enabled") else 1
        fields = {"warmup_enabled": new_val}
        if new_val == 1:
            fields["warmup_started_at"] = utc_now_iso()
        await db.update_account_fields(acc_id, **fields)
    cb.data = f"acc:{acc_id}:smart_menu"
    await cb_smart_menu(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):story_range$"))
async def cb_story_range(cb: CallbackQuery, state: FSMContext) -> None:
    await state.update_data(target_acc_id=int(cb.data.split(":")[1]))
    await state.set_state(UserStates.waiting_story_range)
    await cb.message.edit_text("<blockquote>أرسل المدى بالدقائق (مثال: <code>5-15</code>):</blockquote>", parse_mode="HTML")
    await cb.answer()


@router.message(UserStates.waiting_story_range)
async def msg_story_range(message: Message, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    acc_id = int(data["target_acc_id"])
    try:
        a, b = map(int, (message.text or "").strip().split("-", 1))
        smin, smax = max(1, min(a, b)), max(1, max(a, b))
    except ValueError:
        await message.answer("أرسل بصيغة <code>5-15</code>.", parse_mode="HTML")
        return
    await db.update_account_fields(acc_id, story_min_min=smin, story_max_min=smax)
    await state.clear()
    acc = await db.get_account(acc_id, message.from_user.id)
    await message.answer(
        f"تم ضبط الاستوريهات كل {smin}–{smax} دقيقة ✅",
        reply_markup=await account_detail_kb(db, acc),
    )


@router.callback_query(F.data.regexp(r"^acc:(\d+):toggle_prayer$"))
async def cb_toggle_prayer(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    new_val = 0 if acc["prayer_pause"] else 1
    await db.update_account_fields(acc_id, prayer_pause=new_val)
    timings, tz_name = await fetch_prayer_times(acc.get("phone") or "")
    extra = f" ({tz_name})" if timings else ""
    await cb.answer(f"مواقيت الصلاة: {'مفعّلة' if new_val else 'معطّلة'}{extra}", show_alert=True)
    acc = await db.get_account(acc_id, cb.from_user.id)
    await cb.message.edit_text(
        await _format_account_summary(db, acc),
        reply_markup=await account_detail_kb(db, acc),
        parse_mode="HTML",
    )


# -------------------------- التحكم في بيانات الحساب --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):profile$"))
async def cb_profile_menu(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="تغيير الصورة", callback_data=f"acc:{acc_id}:prof:photo", style="primary"),
                InlineKeyboardButton(text="تغيير الاسم", callback_data=f"acc:{acc_id}:prof:name", style="primary"),
            ],
            [
                InlineKeyboardButton(text="تغيير البايو", callback_data=f"acc:{acc_id}:prof:bio", style="success"),
                InlineKeyboardButton(text="تغيير اليوزر", callback_data=f"acc:{acc_id}:prof:user", style="success"),
            ],
            [await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")],
        ]
    )
    await cb.message.edit_text("<blockquote>اختر التعديل المطلوب على الحساب:</blockquote>", reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):prof:(photo|name|bio|user)$"))
async def cb_profile_action(cb: CallbackQuery, state: FSMContext) -> None:
    parts = cb.data.split(":")
    await state.update_data(target_acc_id=int(parts[1]))
    prompts = {
        "photo": (UserStates.waiting_profile_photo, "أرسل الصورة الجديدة للحساب:"),
        "name": (UserStates.waiting_profile_name, "أرسل الاسم الجديد (أو الاسم الأول | الاسم الثاني):"),
        "bio": (UserStates.waiting_profile_bio, "أرسل البايو الجديد:"),
        "user": (UserStates.waiting_profile_username, "أرسل اليوزرنيم الجديد بدون @:"),
    }
    st, txt = prompts[parts[3]]
    await state.set_state(st)
    await cb.message.edit_text(f"<blockquote>{txt}</blockquote>", parse_mode="HTML")
    await cb.answer()


@router.message(UserStates.waiting_profile_photo, F.photo)
async def msg_prof_photo(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    acc_id = int((await state.get_data())["target_acc_id"])
    acc = await db.get_account(acc_id, message.from_user.id)
    await state.clear()
    if not acc:
        return
    dest = os.path.join(settings.sessions_dir, f"avatar_{acc_id}.jpg")
    await bot.download(message.photo[-1].file_id, destination=dest)
    client = TelegramClient(StringSession(acc["session_str"]), settings.api_id, settings.api_hash)
    await client.connect()
    try:
        uploaded = await client.upload_file(dest)
        await client(functions.photos.UploadProfilePhotoRequest(file=uploaded))
        await message.answer("تم تغيير الصورة ✅", reply_markup=await account_detail_kb(db, acc))
    except Exception as exc:
        await message.answer(f"فشل: <code>{exc}</code>", parse_mode="HTML")
    finally:
        await client.disconnect()
        if os.path.isfile(dest):
            os.remove(dest)


@router.message(UserStates.waiting_profile_name)
async def msg_prof_name(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["target_acc_id"])
    acc = await db.get_account(acc_id, message.from_user.id)
    await state.clear()
    if not acc:
        return
    parts = [p.strip() for p in (message.text or "").split("|", 1)]
    first, last = parts[0], (parts[1] if len(parts) > 1 else "")
    client = TelegramClient(StringSession(acc["session_str"]), settings.api_id, settings.api_hash)
    await client.connect()
    try:
        await client(functions.account.UpdateProfileRequest(first_name=first, last_name=last))
        await db.update_account_fields(acc_id, first_name=first)
        acc = await db.get_account(acc_id, message.from_user.id)
        await message.answer("تم تحديث الاسم ✅", reply_markup=await account_detail_kb(db, acc))
    except Exception as exc:
        await message.answer(f"فشل: <code>{exc}</code>", parse_mode="HTML")
    finally:
        await client.disconnect()


@router.message(UserStates.waiting_profile_bio)
async def msg_prof_bio(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["target_acc_id"])
    acc = await db.get_account(acc_id, message.from_user.id)
    await state.clear()
    if not acc:
        return
    client = TelegramClient(StringSession(acc["session_str"]), settings.api_id, settings.api_hash)
    await client.connect()
    try:
        await client(functions.account.UpdateProfileRequest(about=(message.text or "").strip()))
        await message.answer("تم تحديث البايو ✅", reply_markup=await account_detail_kb(db, acc))
    except Exception as exc:
        await message.answer(f"فشل: <code>{exc}</code>", parse_mode="HTML")
    finally:
        await client.disconnect()


@router.message(UserStates.waiting_profile_username)
async def msg_prof_username(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["target_acc_id"])
    acc = await db.get_account(acc_id, message.from_user.id)
    await state.clear()
    if not acc:
        return
    new_user = (message.text or "").strip().lstrip("@")
    client = TelegramClient(StringSession(acc["session_str"]), settings.api_id, settings.api_hash)
    await client.connect()
    try:
        await client(functions.account.UpdateUsernameRequest(username=new_user))
        await db.update_account_fields(acc_id, username=new_user)
        acc = await db.get_account(acc_id, message.from_user.id)
        await message.answer("تم تحديث اليوزر ✅", reply_markup=await account_detail_kb(db, acc))
    except Exception as exc:
        await message.answer(f"فشل: <code>{exc}</code>", parse_mode="HTML")
    finally:
        await client.disconnect()


# -------------------------- رسائل النشر + أزرار الروابط + النشر عبر البوت --------------------------
@router.callback_query(F.data == "menu:messages")
async def cb_messages_menu(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    if not await _ensure_sub_and_active(bot, db, cb.from_user.id, cb):
        return
    msgs = await db.list_messages(cb.from_user.id)
    rows = [[InlineKeyboardButton(text="➕ إضافة رسالة نشر جديدة", callback_data="msg:add", style="success")]]
    for m in msgs:
        btn_cnt = len(Database.decode_buttons(m))
        rows.append(
            [
                InlineKeyboardButton(text=f"⚙️ {m['title']} ({btn_cnt} زر)", callback_data=f"msg:open:{m['id']}", style="primary"),
                InlineKeyboardButton(text="حذف", callback_data=f"msg:del:{m['id']}", style="danger"),
            ]
        )
    rows.append([await styled_btn(db, "back_home", callback_data="menu:home")])
    await cb.message.edit_text(
        (
            f"<blockquote><b>رسائل النشر المحفوظة ({len(msgs)})</b>\n"
            "يدعم الاقتباس، الإيموجي المميز، الميديا، Spintax:\n"
            "<code>{أهلاً|مرحباً} بكم!</code>\n"
            "وإضافة أزرار رابط (تظهر كأزرار شفافة عند النشر عبر البوت، وكروابط منسّقة عبر الحساب الشخصي).</blockquote>"
        ),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^msg:open:(\d+)$"))
async def cb_msg_open(cb: CallbackQuery, db: Database) -> None:
    msg_id = int(cb.data.split(":")[2])
    m = await db.get_message(msg_id)
    if not m or m["user_id"] != cb.from_user.id:
        return
    buttons = Database.decode_buttons(m)
    btxt = "\n".join(f"• {b['text']} -> {b['url']}" for b in buttons) or "لا توجد أزرار"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🔗 تعديل أزرار الرابط", callback_data=f"msg:btns:{msg_id}", style="primary")],
            [InlineKeyboardButton(text="📢 نشر عبر البوت بأزرار شفافة", callback_data=f"msg:botpub:{msg_id}", style="success")],
            [await styled_btn(db, "back_home", callback_data="menu:messages")],
        ]
    )
    await cb.message.edit_text(
        f"<blockquote><b>الرسالة: {m['title']}</b>\nالأزرار الحالية:\n{btxt}</blockquote>",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^msg:btns:(\d+)$"))
async def cb_msg_btns(cb: CallbackQuery, state: FSMContext) -> None:
    msg_id = int(cb.data.split(":")[2])
    await state.update_data(edit_msg_id=msg_id)
    await state.set_state(UserStates.waiting_msg_buttons)
    await cb.message.edit_text(
        "<blockquote>أرسل أزرار الرابط (كل زر في سطر) بالصيغة:\n<code>نص الزر | https://example.com</code>\nأو أرسل <code>مسح</code> لإزالة كل الأزرار.</blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(UserStates.waiting_msg_buttons)
async def msg_save_buttons(message: Message, state: FSMContext, db: Database) -> None:
    msg_id = int((await state.get_data())["edit_msg_id"])
    await state.clear()
    raw = (message.text or "").strip()
    if raw == "مسح":
        await db.update_message_buttons(message.from_user.id, msg_id, [])
        await message.answer("تم مسح الأزرار ✅", reply_markup=await main_menu_kb(db, is_dev(message.from_user.id)))
        return
    parsed: list[dict[str, str]] = []
    for line in raw.splitlines():
        if "|" in line:
            t, u = [x.strip() for x in line.split("|", 1)]
            if t and (u.startswith("http://") or u.startswith("https://") or u.startswith("tg://")):
                parsed.append({"text": t[:40], "url": u})
    await db.update_message_buttons(message.from_user.id, msg_id, parsed)
    await message.answer(
        f"تم حفظ <b>{len(parsed)}</b> زر رابط بنجاح ✅",
        reply_markup=await main_menu_kb(db, is_dev(message.from_user.id)),
        parse_mode="HTML",
    )


@router.callback_query(F.data.regexp(r"^msg:botpub:(\d+)$"))
async def cb_msg_botpub(cb: CallbackQuery, state: FSMContext) -> None:
    msg_id = int(cb.data.split(":")[2])
    await state.update_data(pub_msg_id=msg_id)
    await state.set_state(UserStates.waiting_bot_pub_target)
    await cb.message.edit_text(
        "<blockquote>أرسل يوزر أو آيدي القناة/الجروب الذي البوت فيه أدمن (مثال: <code>@mychannel</code> أو <code>-1001234567890</code>):</blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(UserStates.waiting_bot_pub_target)
async def msg_do_botpub(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    msg_id = int((await state.get_data())["pub_msg_id"])
    target = (message.text or "").strip()
    await state.clear()
    m = await db.get_message(msg_id)
    if not m or m["user_id"] != message.from_user.id:
        return
    buttons = Database.decode_buttons(m)
    kb = (
        InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text=b["text"], url=b["url"], style="primary")] for b in buttons
            ]
        )
        if buttons
        else None
    )
    try:
        if m.get("media_file_id") and m.get("media_type") == "photo":
            await bot.send_photo(target, m["media_file_id"], caption=m["text_html"], reply_markup=kb, parse_mode="HTML")
        elif m.get("media_file_id") and m.get("media_type") == "video":
            await bot.send_video(target, m["media_file_id"], caption=m["text_html"], reply_markup=kb, parse_mode="HTML")
        else:
            await bot.send_message(target, m["text_html"], reply_markup=kb, parse_mode="HTML")
        await message.answer("تم النشر عبر البوت بالأزرار الشفافة الملونة بنجاح ✅")
    except Exception as exc:
        await message.answer(f"فشل النشر (تأكد أن البوت أدمن في الوجهة): <code>{exc}</code>", parse_mode="HTML")


@router.callback_query(F.data == "msg:add")
async def cb_msg_add(cb: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(UserStates.waiting_new_msg_title)
    await cb.message.edit_text("<blockquote>أرسل اسماً مختصراً للرسالة:</blockquote>", parse_mode="HTML")
    await cb.answer()


@router.message(UserStates.waiting_new_msg_title)
async def msg_new_title(message: Message, state: FSMContext) -> None:
    await state.update_data(new_msg_title=(message.text or "رسالة").strip()[:40])
    await state.set_state(UserStates.waiting_new_msg_content)
    await message.answer(
        "<blockquote>أرسل الآن <b>محتوى الرسالة</b> (نص، صورة، فيديو، صوت Voice، فيديو دائري Video Note، Spintax، أو إيموجي برميوم):</blockquote>",
        parse_mode="HTML",
    )


@router.message(UserStates.waiting_new_msg_content)
async def msg_new_content(message: Message, state: FSMContext, db: Database) -> None:
    title = (await state.get_data()).get("new_msg_title", "رسالة")
    await state.clear()
    text_html = message.html_text or ""
    media_file_id, media_type = None, None
    if message.photo:
        media_file_id, media_type = message.photo[-1].file_id, "photo"
    elif message.video:
        media_file_id, media_type = message.video.file_id, "video"
    elif message.animation:
        media_file_id, media_type = message.animation.file_id, "animation"
    elif message.voice:
        media_file_id, media_type = message.voice.file_id, "voice"
    elif message.video_note:
        media_file_id, media_type = message.video_note.file_id, "video_note"
    elif message.document:
        media_file_id, media_type = message.document.file_id, "document"
    await db.add_message(message.from_user.id, title, text_html, media_file_id, media_type)
    await message.answer(
        f"تم حفظ الرسالة <b>{title}</b> بنجاح ✅",
        reply_markup=await main_menu_kb(db, is_dev(message.from_user.id)),
        parse_mode="HTML",
    )


@router.callback_query(F.data.regexp(r"^msg:del:(\d+)$"))
async def cb_msg_del(cb: CallbackQuery, db: Database) -> None:
    await db.delete_message(cb.from_user.id, int(cb.data.split(":")[2]))
    await cb.answer("تم حذف الرسالة.")
    await cb_messages_menu(cb, cb.bot, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):msgs$"))
async def cb_acc_select_msg(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    msgs = await db.list_messages(cb.from_user.id)
    if not msgs or not acc:
        await cb.answer("أضف رسالة من قسم رسائل النشر أولاً!", show_alert=True)
        return
    picked_ids = set(db.decode_message_ids(acc))
    rot = acc.get("msg_rotation_mode") or "cycle"
    rows = [
        [
            InlineKeyboardButton(
                text=f"وضع التدوير: {'بالتناوب 🔁' if rot == 'cycle' else 'عشوائي 🎲'}",
                callback_data=f"acc:{acc_id}:rot_toggle",
                style="success" if rot == "random" else "primary",
            )
        ]
    ]
    for m in msgs:
        is_on = m["id"] in picked_ids
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{'✅ ' if is_on else '⬜ '}{m['title']}",
                    callback_data=f"acc:{acc_id}:togmsg:{m['id']}",
                    style="success" if is_on else "primary",
                )
            ]
        )
    rows.append([await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")])
    await cb.message.edit_text(
        "<blockquote>اختر رسالة أو أكثر لتدويرها تلقائياً أثناء النشر:</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):togmsg:(\d+)$"))
async def cb_acc_tog_msg(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    acc_id, msg_id = int(parts[1]), int(parts[3])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if acc:
        picked = set(db.decode_message_ids(acc))
        picked.discard(msg_id) if msg_id in picked else picked.add(msg_id)
        ordered = sorted(picked)
        await db.update_account_fields(
            acc_id,
            selected_message_ids_json=json.dumps(ordered),
            selected_message_id=ordered[0] if ordered else None,
        )
    cb.data = f"acc:{acc_id}:msgs"
    await cb_acc_select_msg(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):rot_toggle$"))
async def cb_acc_rot_toggle(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if acc:
        new_rot = "random" if (acc.get("msg_rotation_mode") or "cycle") == "cycle" else "cycle"
        await db.update_account_fields(acc_id, msg_rotation_mode=new_rot)
    cb.data = f"acc:{acc_id}:msgs"
    await cb_acc_select_msg(cb, db)


# -------------------------- التفاعل التلقائي والرد على الخاص --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):toggle_autoreact$"))
async def cb_toggle_autoreact(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if acc:
        await db.update_account_fields(acc_id, auto_reaction=0 if acc.get("auto_reaction") else 1)
    cb.data = f"acc:{acc_id}:smart_menu"
    await cb_smart_menu(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):toggle_autoreply$"))
async def cb_toggle_autoreply(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if acc:
        if not acc.get("auto_reply_enabled") and not (acc.get("auto_reply_text") or "").strip():
            await cb.answer("اضبط نص الرد التلقائي أولاً من زر (نص الرد)!", show_alert=True)
            return
        await db.update_account_fields(acc_id, auto_reply_enabled=0 if acc.get("auto_reply_enabled") else 1)
    cb.data = f"acc:{acc_id}:smart_menu"
    await cb_smart_menu(cb, db)


@router.callback_query(F.data.regexp(r"^acc:(\d+):set_autoreply$"))
async def cb_set_autoreply(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    await state.update_data(target_acc_id=acc_id)
    await state.set_state(UserStates.waiting_auto_reply_text)
    current = (acc.get("auto_reply_text") or "لا يوجد") if acc else "لا يوجد"
    await cb.message.edit_text(
        f"الرد الحالي:\n{current}\n\n<blockquote>أرسل رسالة <b>الرد التلقائي على الخاص</b> (يدعم الاقتباس و Spintax):</blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(UserStates.waiting_auto_reply_text)
async def msg_save_autoreply(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["target_acc_id"])
    await state.clear()
    await db.update_account_fields(acc_id, auto_reply_text=message.html_text or message.text or "", auto_reply_enabled=1)
    acc = await db.get_account(acc_id, message.from_user.id)
    await message.answer(
        "تم حفظ وتفعيل الرد التلقائي على الخاص بنجاح ✅",
        reply_markup=await account_detail_kb(db, acc),
    )


# -------------------------- شراء باقة: نجوم تليجرام (XTR) أو تحويل يدوي --------------------------
@router.callback_query(F.data == "menu:buy_plan")
async def cb_buy_plan(cb: CallbackQuery, db: Database) -> None:
    plans = await db.list_plans()
    rows = []
    for p in plans:
        smart_txt = " + حماية ذكية" if p["allow_smart_protection"] else ""
        rows.append(
            [
                InlineKeyboardButton(
                    text=f"{p['name']} ({p['max_accounts']} حساب{smart_txt}) — {p.get('price_stars', 50)} ⭐ / {p.get('price_text', '100 ج.م')}",
                    callback_data=f"buy:plan:{p['id']}",
                    style="success",
                )
            ]
        )
    rows.append([await styled_btn(db, "back_home", callback_data="menu:home")])
    await cb.message.edit_text(
        "<blockquote><b>اختر الباقة المناسبة لك</b>\nيمكنك الدفع فوراً عبر <b>نجوم تليجرام (Stars)</b> أو <b>التحويل اليدوي</b> (فودافون كاش / انستاباي / USDT).</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^buy:plan:(\d+)$"))
async def cb_buy_plan_detail(cb: CallbackQuery, db: Database) -> None:
    plan_id = int(cb.data.split(":")[2])
    p = await db.get_plan(plan_id)
    if not p:
        await cb.answer("الباقة غير موجودة.", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"دفع فوري بالنجوم ({p.get('price_stars', 50)} ⭐)",
                    callback_data=f"buy:stars:{plan_id}",
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(
                    text=f"تحويل يدوي ({p.get('price_text', '100 ج.م')})",
                    callback_data=f"buy:manual:{plan_id}",
                    style="primary",
                )
            ],
            [await styled_btn(db, "back_home", callback_data="menu:buy_plan")],
        ]
    )
    await cb.message.edit_text(
        (
            f"<blockquote><b>باقة: {p['name']}</b>\n"
            f"المدة: <b>{p['default_days']} يوم</b> | الحسابات: <b>{p['max_accounts']}</b>\n"
            f"الحماية الذكية: <b>{'مسموحة ✅' if p['allow_smart_protection'] else 'غير مشمولة'}</b>\n"
            "اختر طريقة الدفع المناسبة:</blockquote>"
        ),
        reply_markup=kb,
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^buy:stars:(\d+)$"))
async def cb_buy_stars(cb: CallbackQuery, bot: Bot, db: Database) -> None:
    plan_id = int(cb.data.split(":")[2])
    p = await db.get_plan(plan_id)
    if not p:
        return
    stars = max(1, int(p.get("price_stars") or 50))
    await bot.send_invoice(
        chat_id=cb.from_user.id,
        title=f"اشتراك باقة {p['name']}",
        description=f"تفعيل باقة {p['name']} لمدة {p['default_days']} يوم ({p['max_accounts']} حساب).",
        payload=f"stars_plan:{plan_id}:{cb.from_user.id}",
        currency="XTR",
        prices=[LabeledPrice(label=f"باقة {p['name']}", amount=stars)],
    )
    await cb.answer()


@router.pre_checkout_query()
async def on_pre_checkout(query: PreCheckoutQuery) -> None:
    await query.answer(ok=True)


@router.message(F.successful_payment)
async def on_successful_payment(message: Message, bot: Bot, db: Database) -> None:
    payload = message.successful_payment.invoice_payload or ""
    if not payload.startswith("stars_plan:"):
        return
    _, plan_id_str, _uid_str = payload.split(":", 2)
    plan_id = int(plan_id_str)
    p = await db.get_plan(plan_id)
    if not p:
        return
    new_exp = await db.extend_user_days(message.from_user.id, int(p["default_days"]))
    await db.set_user_plan(message.from_user.id, plan_id)
    await db.set_user_max_accounts(message.from_user.id, int(p["max_accounts"]))
    await db.create_payment_request(message.from_user.id, plan_id, "stars")
    exp_str = new_exp.strftime("%Y-%m-%d %H:%M UTC") if new_exp else "-"
    await message.answer(
        f"<blockquote><b>تم الدفع وتفعيل باقة {p['name']} بنجاح! ⭐✅</b>\nينتهي اشتراكك في: <code>{exp_str}</code></blockquote>",
        reply_markup=await main_menu_kb(db, is_dev(message.from_user.id)),
        parse_mode="HTML",
    )
    for dev_id in settings.developer_ids:
        try:
            await bot.send_message(
                dev_id,
                f"<blockquote><b>عملية دفع نجوم جديدة ⭐</b>\nالمستخدم: <code>{message.from_user.id}</code>\nالباقة: <b>{p['name']}</b> ({p.get('price_stars', 50)} ⭐)</blockquote>",
                parse_mode="HTML",
            )
        except Exception:
            pass


@router.callback_query(F.data.regexp(r"^buy:manual:(\d+)$"))
async def cb_buy_manual(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    plan_id = int(cb.data.split(":")[2])
    p = await db.get_plan(plan_id)
    if not p:
        return
    instr = await db.get_setting("payment_instructions", "حول المبلغ ثم أرسل صورة الإيصال هنا.")
    await state.update_data(pay_plan_id=plan_id)
    await state.set_state(UserStates.waiting_payment_proof)
    await cb.message.edit_text(
        (
            f"<blockquote><b>الدفع اليدوي — باقة {p['name']} ({p.get('price_text', '')})</b>\n\n"
            f"{instr}\n\n"
            "بعد التحويل، <b>أرسل صورة الإيصال</b> هنا لمراجعتها وتفعيل الباقة:</blockquote>"
        ),
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(UserStates.waiting_payment_proof, F.photo)
async def msg_payment_proof(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    plan_id = int((await state.get_data())["pay_plan_id"])
    await state.clear()
    p = await db.get_plan(plan_id)
    if not p:
        return
    proof_id = message.photo[-1].file_id
    req_id = await db.create_payment_request(message.from_user.id, plan_id, "manual", proof_id)
    await message.answer(
        "<blockquote>تم استلام إيصال التحويل بنجاح ✅\nتم إرساله للمطور للمراجعة وسيتم تفعيل باقتك فور الموافقة.</blockquote>",
        reply_markup=await main_menu_kb(db, is_dev(message.from_user.id)),
        parse_mode="HTML",
    )
    admin_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="قبول وتفعيل الباقة ✅", callback_data=f"dev:pay_ok:{req_id}", style="success"),
                InlineKeyboardButton(text="رفض الإيصال ❌", callback_data=f"dev:pay_no:{req_id}", style="danger"),
            ]
        ]
    )
    caption = (
        f"<blockquote><b>طلب تفعيل باقة (تحويل يدوي) #{req_id}</b>\n"
        f"المستخدم: <code>{message.from_user.id}</code> (@{message.from_user.username or '-'})\n"
        f"الباقة: <b>{p['name']}</b> ({p.get('price_text', '')} / {p['default_days']} يوم)</blockquote>"
    )
    for dev_id in settings.developer_ids:
        try:
            await bot.send_photo(dev_id, proof_id, caption=caption, reply_markup=admin_kb, parse_mode="HTML")
        except Exception:
            pass
