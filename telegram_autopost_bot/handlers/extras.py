from __future__ import annotations

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from telethon import functions, types

from config import settings
from database import Database, compute_health_score
from i18n import next_lang, tr
from keyboards import account_detail_kb, dev_panel_kb, main_menu_kb, styled_btn
from worker import make_telethon_client

router = Router()


class ExtrasStates(StatesGroup):
    waiting_ticket_msg = State()
    waiting_ticket_reply = State()
    waiting_msg_gap_count = State()
    waiting_jitter_sigma = State()
    waiting_wm_template = State()
    waiting_sniper_limit = State()
    waiting_sniper_rule_kw = State()
    waiting_sniper_rule_reply = State()
    waiting_disc_template = State()
    waiting_disc_limit = State()
    waiting_pw_range = State()
    waiting_pw_channels = State()


def _is_dev(user_id: int) -> bool:
    return user_id in settings.developer_ids


# -------------------------- تعدد اللغات (عربي / إنجليزي / تركي) --------------------------
@router.callback_query(F.data == "menu:lang")
async def cb_switch_lang(cb: CallbackQuery, db: Database) -> None:
    cur = await db.get_user_lang(cb.from_user.id)
    new_l = next_lang(cur)
    await db.set_user_lang(cb.from_user.id, new_l)
    await cb.answer(tr(new_l, "lang_updated"), show_alert=False)
    await cb.message.edit_text(
        f"<blockquote><b>{tr(new_l, 'menu_title')}</b></blockquote>",
        reply_markup=await main_menu_kb(db, _is_dev(cb.from_user.id), lang=new_l, user_id=cb.from_user.id),
        parse_mode="HTML",
    )


# -------------------------- وضع القراءة السريعة (Compact Mode) --------------------------
@router.callback_query(F.data == "menu:compact")
async def cb_compact_mode(cb: CallbackQuery, db: Database) -> None:
    accounts = await db.list_user_accounts(cb.from_user.id)
    if not accounts:
        await cb.answer("لا توجد حسابات مربوطة.", show_alert=True)
        return
    lines = ["<blockquote><b>ملخص سريع لكل الحسابات</b>"]
    total_sent = 0
    for acc in accounts:
        st = await db.get_today_stats(acc["id"])
        score = compute_health_score(acc, st)
        sent = int(st.get("sent_count") or 0)
        total_sent += sent
        dot = "🟢" if acc["is_running"] else "🔴"
        lines.append(
            f"{dot} <b>{acc.get('first_name') or 'حساب'}</b> | اليوم: <b>{sent}</b> | الصحة: <b>{score}/100</b>"
        )
    lines.append(f"\nالإجمالي اليوم: <b>{total_sent} رسالة</b></blockquote>")
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[await styled_btn(db, "back_home", callback_data="menu:home")]]
    )
    await cb.message.edit_text("\n".join(lines), reply_markup=kb, parse_mode="HTML")
    await cb.answer()


# -------------------------- تذاكر الدعم الفني (Support Tickets) --------------------------
@router.callback_query(F.data == "menu:support")
async def cb_support_open(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    lang = await db.get_user_lang(cb.from_user.id)
    await state.set_state(ExtrasStates.waiting_ticket_msg)
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[await styled_btn(db, "back_home", callback_data="menu:home")]]
    )
    await cb.message.edit_text(
        f"<blockquote>{tr(lang, 'ticket_prompt')}</blockquote>",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(ExtrasStates.waiting_ticket_msg)
async def msg_create_ticket(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    await state.clear()
    lang = await db.get_user_lang(message.from_user.id)
    tid = await db.create_ticket(message.from_user.id, message.text or "")
    await message.answer(
        f"<blockquote>{tr(lang, 'ticket_created', id=tid)}</blockquote>",
        reply_markup=await main_menu_kb(db, _is_dev(message.from_user.id), lang=lang, user_id=message.from_user.id),
        parse_mode="HTML",
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=f"الرد على التذكرة #{tid}", callback_data=f"dev:treply:{tid}", style="success")]]
    )
    for dev_id in settings.developer_ids:
        try:
            await bot.send_message(
                dev_id,
                (
                    f"<blockquote><b>تذكرة دعم جديدة #{tid}</b>\n"
                    f"المستخدم: <code>{message.from_user.id}</code> (@{message.from_user.username or '-'})\n"
                    f"الرسالة:\n{message.text or ''}</blockquote>"
                ),
                reply_markup=kb,
                parse_mode="HTML",
            )
        except Exception:
            pass


@router.callback_query(F.data == "dev:tickets")
async def cb_dev_tickets(cb: CallbackQuery, db: Database) -> None:
    if not _is_dev(cb.from_user.id):
        return
    tickets = await db.list_open_tickets()
    if not tickets:
        await cb.answer("لا توجد تذاكر مفتوحة حالياً ✅", show_alert=True)
        return
    rows = [
        [
            InlineKeyboardButton(
                text=f"#{t['id']} — {t['user_id']}: {(t['message_text'] or '')[:22]}",
                callback_data=f"dev:treply:{t['id']}",
                style="primary",
            )
        ]
        for t in tickets
    ]
    rows.append([await styled_btn(db, "back_home", callback_data="dev:panel")])
    await cb.message.edit_text(
        f"<blockquote><b>تذاكر الدعم المفتوحة ({len(tickets)})</b></blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^dev:treply:(\d+)$"))
async def cb_dev_treply(cb: CallbackQuery, state: FSMContext, db: Database) -> None:
    if not _is_dev(cb.from_user.id):
        return
    tid = int(cb.data.split(":")[2])
    t = await db.get_ticket(tid)
    if not t:
        await cb.answer("التذكرة غير موجودة.", show_alert=True)
        return
    await state.update_data(reply_ticket_id=tid)
    await state.set_state(ExtrasStates.waiting_ticket_reply)
    await cb.message.edit_text(
        f"<blockquote><b>تذكرة #{tid}</b>\n{t['message_text']}\n\nأرسل ردك الآن لإرساله للمستخدم وإغلاق التذكرة:</blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(ExtrasStates.waiting_ticket_reply)
async def msg_dev_treply(message: Message, state: FSMContext, bot: Bot, db: Database) -> None:
    if not _is_dev(message.from_user.id):
        return
    tid = int((await state.get_data())["reply_ticket_id"])
    await state.clear()
    t = await db.get_ticket(tid)
    if not t:
        return
    reply_txt = message.text or ""
    await db.reply_ticket(tid, reply_txt)
    try:
        await bot.send_message(
            int(t["user_id"]),
            f"<blockquote><b>رد الدعم الفني على التذكرة #{tid}</b>\n{reply_txt}</blockquote>",
            parse_mode="HTML",
        )
    except Exception:
        pass
    await message.answer(f"تم إرسال الرد وإغلاق التذكرة #{tid} ✅", reply_markup=await dev_panel_kb(db))


# -------------------------- إعدادات خصوصية سريعة للحساب --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):privacy$"))
async def cb_acc_privacy(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="إخفاء رقم الهاتف", callback_data=f"acc:{acc_id}:priv:phone", style="primary")],
            [InlineKeyboardButton(text="إخفاء آخر ظهور", callback_data=f"acc:{acc_id}:priv:lastseen", style="primary")],
            [InlineKeyboardButton(text="منع الإضافة العشوائية للجروبات", callback_data=f"acc:{acc_id}:priv:invite", style="success")],
            [InlineKeyboardButton(text="تطبيق الكل معاً 🔒", callback_data=f"acc:{acc_id}:priv:all", style="danger")],
            [
                InlineKeyboardButton(
                    text=f"تصفح طبيعي: {'✅' if pw_on else '❌'}",
                    callback_data=f"acc:{acc_id}:adv_tog:passive_warmup_enabled",
                    style="success" if pw_on else "primary",
                ),
                InlineKeyboardButton(
                    text=f"كل {pw_min}-{pw_max} د",
                    callback_data=f"acc:{acc_id}:adv_set:pw_range",
                    style="primary",
                ),
                InlineKeyboardButton(
                    text="قنوات التصفح",
                    callback_data=f"acc:{acc_id}:adv_set:pw_chs",
                    style="primary",
                ),
            ],
            [await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")],
        ]
    )
    await cb.message.edit_text(
        "<blockquote><b>إعدادات الخصوصية السريعة للحساب</b>\nاختر الخيار المطلوب تطبيقه فوراً على الحساب:</blockquote>",
        reply_markup=kb,
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):priv:(phone|lastseen|invite|all)$"))
async def cb_acc_priv_apply(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    acc_id, kind = int(parts[1]), parts[3]
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    client = make_telethon_client(acc)
    await client.connect()
    try:
        rules = [types.InputPrivacyValueDisallowAll()]
        if kind in ("phone", "all"):
            await client(functions.account.SetPrivacyRequest(key=types.InputPrivacyKeyPhoneNumber(), rules=rules))
        if kind in ("lastseen", "all"):
            await client(functions.account.SetPrivacyRequest(key=types.InputPrivacyKeyStatusTimestamp(), rules=rules))
        if kind in ("invite", "all"):
            await client(functions.account.SetPrivacyRequest(key=types.InputPrivacyKeyChatInvite(), rules=rules))
        await cb.answer("تم تطبيق إعدادات الخصوصية بنجاح ✅", show_alert=True)
    except Exception as exc:
        await cb.answer(f"فشل التطبيق: {exc}", show_alert=True)
    finally:
        await client.disconnect()


# -------------------------- Pre-Flight Check --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):preflight$"))
async def cb_acc_preflight(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    await cb.answer("جاري فحص صلاحية الإرسال في الجروبات...")
    client = make_telethon_client(acc)
    await client.connect()
    ok_cnt = 0
    bad_cnt = 0
    try:
        gmode = acc.get("selected_groups_mode") or "all"
        if gmode == "list":
            gl = await db.get_group_list(acc.get("selected_group_list_id"))
            targets = Database.decode_list_group_ids(gl) if gl else []
        elif gmode == "selected":
            targets = db.decode_groups(acc)
        else:
            targets = [d.id async for d in client.iter_dialogs() if d.is_group]

        for gid in targets[:40]:
            try:
                perms = await client.get_permissions(gid, "me")
                if getattr(perms, "send_messages", True):
                    ok_cnt += 1
                else:
                    bad_cnt += 1
            except Exception:
                bad_cnt += 1
    finally:
        await client.disconnect()

    await cb.message.edit_text(
        (
            f"<blockquote><b>نتيجة فحص ما قبل النشر (Pre-Flight Check)</b>\n"
            f"✅ جروبات جاهزة للإرسال: <b>{ok_cnt}</b>\n"
            f"🚫 جروبات ممنوعة/غير متاحة: <b>{bad_cnt}</b></blockquote>"
        ),
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")]]
        ),
        parse_mode="HTML",
    )


# -------------------------- ترتيب الجروبات + أوقات التوقف + Health Score --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):rankings$"))
async def cb_acc_rankings(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    st = await db.get_today_stats(acc_id)
    score = compute_health_score(acc, st)
    best, worst = await db.get_group_rankings(acc_id, limit=5)

    best_txt = "\n".join(f"• {g['title'] or g['chat_id']}: <b>{g['sent_count']}</b> نجاح" for g in best) or "لا توجد بيانات بعد"
    worst_txt = "\n".join(f"• {g['title'] or g['chat_id']}: <b>{g['fail_count']}</b> فشل" for g in worst) or "لا توجد إخفاقات"

    p_min = int((st.get("prayer_pause_sec") or 0) // 60)
    s_min = int((st.get("schedule_pause_sec") or 0) // 60)
    w_min = int((st.get("warmup_pause_sec") or 0) // 60)

    text = (
        f"<blockquote><b>التحليلات المتقدمة للحساب</b>\n"
        f"🩺 مؤشر الصحة العام (Health Score): <b>{score}/100</b>\n"
        f"📱 بصمة الجهاز: <code>{acc.get('device_model') or '-'} / {acc.get('system_version') or '-'}</code>\n\n"
        f"<b>أوقات التوقف اليوم:</b>\n"
        f"• الصلاة: <b>{p_min} د</b> | الجدولة: <b>{s_min} د</b> | الإحماء: <b>{w_min} د</b>\n\n"
        f"<b>أفضل الجروبات نجاحاً:</b>\n{best_txt}\n\n"
        f"<b>أكثر الجروبات فشلاً:</b>\n{worst_txt}</blockquote>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✈️ فحص صلاحية الإرسال (Pre-Flight)", callback_data=f"acc:{acc_id}:preflight", style="success")],
            [await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")],
        ]
    )
    await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await cb.answer()


# -------------------------- أزرار محاكاة الكتابة والقراءة التلقائية --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):toggle_typing$"))
async def cb_toggle_typing(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if acc:
        new_v = 0 if acc.get("typing_sim", 1) else 1
        await db.update_account_fields(acc_id, typing_sim=new_v)
        await cb.answer(f"محاكاة الكتابة: {'مفعّلة ✅' if new_v else 'معطّلة ❌'}")
    acc = await db.get_account(acc_id, cb.from_user.id)
    await cb.message.edit_reply_markup(reply_markup=await account_detail_kb(db, acc))


@router.callback_query(F.data.regexp(r"^acc:(\d+):toggle_autoread$"))
async def cb_toggle_autoread(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if acc:
        new_v = 0 if acc.get("auto_mark_read") else 1
        await db.update_account_fields(acc_id, auto_mark_read=new_v)
        await cb.answer(f"قراءة الرسائل الواردة تلقائياً: {'مفعّلة ✅' if new_v else 'معطّلة ❌'}")
    acc = await db.get_account(acc_id, cb.from_user.id)
    await cb.message.edit_reply_markup(reply_markup=await account_detail_kb(db, acc))


# -------------------------- تخصيص رسالة مختلفة لكل فولدر جروبات --------------------------
@router.callback_query(F.data.regexp(r"^glist:msg:(\d+)$"))
async def cb_glist_pick_msg(cb: CallbackQuery, db: Database) -> None:
    list_id = int(cb.data.split(":")[2])
    msgs = await db.list_messages(cb.from_user.id)
    if not msgs:
        await cb.answer("أضف رسالة أولاً من قسم رسائل النشر!", show_alert=True)
        return
    rows = [
        [
            InlineKeyboardButton(
                text=m["title"],
                callback_data=f"glist:setmsg:{list_id}:{m['id']}",
                style="primary",
            )
        ]
        for m in msgs
    ]
    rows.append([InlineKeyboardButton(text="إلغاء تخصيص الرسالة", callback_data=f"glist:setmsg:{list_id}:0", style="danger")])
    rows.append([await styled_btn(db, "back_home", callback_data="menu:glists")])
    await cb.message.edit_text(
        "<blockquote>اختر رسالة مخصصة لهذا الفولدر:</blockquote>",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        parse_mode="HTML",
    )
    await cb.answer()


@router.callback_query(F.data.regexp(r"^glist:setmsg:(\d+):(\d+)$"))
async def cb_glist_set_msg(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    list_id, msg_id = int(parts[2]), int(parts[3])
    await db.set_group_list_message(cb.from_user.id, list_id, msg_id if msg_id > 0 else None)
    await cb.answer("تم تحديث رسالة الفولدر بنجاح ✅", show_alert=True)
    await cb.message.edit_text(
        "<blockquote>تم حفظ الرسالة المخصصة للفولدر ✅</blockquote>",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[await styled_btn(db, "back_home", callback_data="menu:glists")]]
        ),
        parse_mode="HTML",
    )


# -------------------------- إعدادات النشر المتقدمة (v6) --------------------------
async def _render_adv_menu(db: Database, acc: dict) -> tuple[str, InlineKeyboardMarkup]:
    acc_id = int(acc["id"])
    gap_on = bool(acc.get("msg_gap_enabled"))
    gap_n = int(acc.get("msg_gap_count") or 20)
    jit_on = bool(acc.get("jitter_enabled"))
    jit_mode = (acc.get("jitter_mode") or "gaussian").lower()
    jit_sigma = int(acc.get("jitter_sigma_pct") or 25)
    shuf_on = bool(acc.get("shuffle_targets", 1))
    scroll_on = bool(acc.get("scroll_read_sim", 1))
    wm_on = bool(acc.get("watermark_enabled"))
    wm_tpl = acc.get("watermark_template") or "{group_name} | {account_username}"
    sniper_on = bool(acc.get("sniper_enabled"))
    sniper_lim = int(acc.get("sniper_daily_limit") or 10)
    sniper_done = await db.get_action_count(acc_id, "sniper")
    disc_on = bool(acc.get("disc_comment_enabled"))
    disc_lim = int(acc.get("disc_comment_daily_limit") or 15)
    disc_done = await db.get_action_count(acc_id, "disc_comment")
    pw_on = bool(acc.get("passive_warmup_enabled"))
    pw_min = int(acc.get("passive_warmup_min_min") or 10)
    pw_max = int(acc.get("passive_warmup_max_min") or 25)
    pw_chs = (acc.get("passive_warmup_channels") or "").strip()

    text = (
        f"<blockquote><b>إعدادات النشر المتقدمة ⚡</b>\n"
        f"• فجوة الرسائل (Message-Gap): <b>{'مفعّل' if gap_on else 'معطّل'}</b> ({gap_n} رسالة)\n"
        f"• التوزيع غير الخطي (Jitter): <b>{'مفعّل' if jit_on else 'معطّل'}</b> ({jit_mode}, σ={jit_sigma}%)\n"
        f"• ترتيب الجروبات العشوائي: <b>{'مفعّل' if shuf_on else 'معطّل'}</b>\n"
        f"• التمرير والقراءة (ReadHistory): <b>{'مفعّل' if scroll_on else 'معطّل'}</b>\n"
        f"• العلامة المائية للصور: <b>{'مفعّل' if wm_on else 'معطّل'}</b>\n"
        f"  القالب: <code>{wm_tpl}</code>\n"
        f"• القنص بالكلمات (Sniper): <b>{'مفعّل' if sniper_on else 'معطّل'}</b> ({sniper_done}/{sniper_lim} اليوم)\n"
        f"• تعليق منشورات القنوات: <b>{'مفعّل' if disc_on else 'معطّل'}</b> ({disc_done}/{disc_lim} اليوم)\n"
        f"• التصفح الطبيعي (Passive Warm-up): <b>{'مفعّل' if pw_on else 'معطّل'}</b> ({pw_min}-{pw_max} د | {'مخصصة' if pw_chs else 'تلقائي من قنواتك'})\n\n"
        f"<i>💡 لإضافة Voice أو فيديو دائري، أرسله مباشرة من قسم «رسائل النشر».</i></blockquote>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=f"فجوة الرسائل: {'✅' if gap_on else '❌'}",
                    callback_data=f"acc:{acc_id}:adv_tog:msg_gap_enabled",
                    style="success" if gap_on else "primary",
                ),
                InlineKeyboardButton(
                    text=f"عدد الرسائل ({gap_n})",
                    callback_data=f"acc:{acc_id}:adv_set:gap",
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"توزيع Jitter: {'✅' if jit_on else '❌'}",
                    callback_data=f"acc:{acc_id}:adv_tog:jitter_enabled",
                    style="success" if jit_on else "primary",
                ),
                InlineKeyboardButton(
                    text=f"النوع: {jit_mode}",
                    callback_data=f"acc:{acc_id}:adv_jmode",
                    style="primary",
                ),
                InlineKeyboardButton(
                    text=f"σ={jit_sigma}%",
                    callback_data=f"acc:{acc_id}:adv_set:sigma",
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"ترتيب عشوائي: {'✅' if shuf_on else '❌'}",
                    callback_data=f"acc:{acc_id}:adv_tog:shuffle_targets",
                    style="success" if shuf_on else "primary",
                ),
                InlineKeyboardButton(
                    text=f"قراءة وتمرير: {'✅' if scroll_on else '❌'}",
                    callback_data=f"acc:{acc_id}:adv_tog:scroll_read_sim",
                    style="success" if scroll_on else "primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"Watermark: {'✅' if wm_on else '❌'}",
                    callback_data=f"acc:{acc_id}:adv_tog:watermark_enabled",
                    style="success" if wm_on else "primary",
                ),
                InlineKeyboardButton(
                    text="نص Watermark",
                    callback_data=f"acc:{acc_id}:adv_set:wm",
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"Sniper Reply: {'✅' if sniper_on else '❌'}",
                    callback_data=f"acc:{acc_id}:adv_tog:sniper_enabled",
                    style="success" if sniper_on else "primary",
                ),
                InlineKeyboardButton(
                    text="قواعد Sniper",
                    callback_data=f"acc:{acc_id}:sniper:list",
                    style="primary",
                ),
                InlineKeyboardButton(
                    text=f"الحد ({sniper_lim})",
                    callback_data=f"acc:{acc_id}:adv_set:sniper_lim",
                    style="primary",
                ),
            ],
            [
                InlineKeyboardButton(
                    text=f"تعليق القنوات: {'✅' if disc_on else '❌'}",
                    callback_data=f"acc:{acc_id}:adv_tog:disc_comment_enabled",
                    style="success" if disc_on else "primary",
                ),
                InlineKeyboardButton(
                    text="نص التعليق",
                    callback_data=f"acc:{acc_id}:adv_set:disc_tpl",
                    style="primary",
                ),
                InlineKeyboardButton(
                    text=f"الحد ({disc_lim})",
                    callback_data=f"acc:{acc_id}:adv_set:disc_lim",
                    style="primary",
                ),
            ],
            [await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:open")],
        ]
    )
    return text, kb


@router.callback_query(F.data.regexp(r"^acc:(\d+):adv_menu$"))
async def cb_adv_menu(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    text, kb = await _render_adv_menu(db, acc)
    await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):adv_tog:([a-z_]+)$"))
async def cb_adv_toggle(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    acc_id, field = int(parts[1]), parts[3]
    allowed = {
        "msg_gap_enabled": 0,
        "jitter_enabled": 0,
        "shuffle_targets": 1,
        "scroll_read_sim": 1,
        "watermark_enabled": 0,
        "sniper_enabled": 0,
        "disc_comment_enabled": 0,
        "passive_warmup_enabled": 0,
    }
    if field not in allowed:
        return
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    cur = int(acc.get(field) if acc.get(field) is not None else allowed[field])
    new_v = 0 if cur else 1
    await db.update_account_fields(acc_id, **{field: new_v})
    acc = await db.get_account(acc_id, cb.from_user.id)
    text, kb = await _render_adv_menu(db, acc)
    await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await cb.answer(f"تم {'التفعيل ✅' if new_v else 'الإيقاف ❌'}")


@router.callback_query(F.data.regexp(r"^acc:(\d+):adv_jmode$"))
async def cb_adv_jmode(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    cur = (acc.get("jitter_mode") or "gaussian").lower()
    nxt = "poisson" if cur == "gaussian" else "gaussian"
    await db.update_account_fields(acc_id, jitter_mode=nxt)
    acc = await db.get_account(acc_id, cb.from_user.id)
    text, kb = await _render_adv_menu(db, acc)
    await cb.message.edit_text(text, reply_markup=kb, parse_mode="HTML")
    await cb.answer(f"تم التبديل إلى {nxt} ✅")


@router.callback_query(F.data.regexp(r"^acc:(\d+):adv_set:(gap|sigma|wm|sniper_lim|disc_tpl|disc_lim|pw_range|pw_chs)$"))
async def cb_adv_set_prompt(cb: CallbackQuery, state: FSMContext) -> None:
    parts = cb.data.split(":")
    acc_id, kind = int(parts[1]), parts[3]
    await state.update_data(adv_acc_id=acc_id)
    prompts = {
        "gap": (ExtrasStates.waiting_msg_gap_count, "أرسل عدد الرسائل المطلوبة من الأعضاء بعد آخر منشور لك (مثلاً 15 أو 30):"),
        "sigma": (ExtrasStates.waiting_jitter_sigma, "أرسل نسبة التشتت (Sigma %) لتوزيع Gaussian (بين 5 و 80، مثلاً 25):"),
        "wm": (
            ExtrasStates.waiting_wm_template,
            "أرسل قالب العلامة المائية (يدعم <code>{group_name}</code> و <code>{group_username}</code> و <code>{account_username}</code> و <code>{date}</code>):",
        ),
        "sniper_lim": (ExtrasStates.waiting_sniper_limit, "أرسل الحد اليومي الصارم لردود Sniper (مثلاً 10):"),
        "disc_tpl": (
            ExtrasStates.waiting_disc_template,
            "أرسل قالب التعليق على منشورات القنوات (يدعم Spintax مثل <code>{رائع|ممتاز|بالتوفيق}</code>):",
        ),
        "disc_lim": (ExtrasStates.waiting_disc_limit, "أرسل الحد اليومي لتعليقات القنوات (مثلاً 15):"),
        "pw_range": (ExtrasStates.waiting_pw_range, "أرسل الفاصل الزمني للتصفح الطبيعي بالدقائق بصيغة <code>من-إلى</code> (مثلاً <code>10-25</code>):"),
        "pw_chs": (ExtrasStates.waiting_pw_channels, "أرسل يوزرات القنوات العامة للتصفح (كل يوزر في سطر مثل <code>@channel</code>)، أو أرسل <code>تلقائي</code> للاختيار من قنوات الحساب:"),
    }
    st, msg_txt = prompts[kind]
    await state.set_state(st)
    await cb.message.edit_text(f"<blockquote>{msg_txt}</blockquote>", parse_mode="HTML")
    await cb.answer()


async def _finish_adv_set(message: Message, state: FSMContext, db: Database, acc_id: int) -> None:
    await state.clear()
    acc = await db.get_account(acc_id, message.from_user.id)
    if not acc:
        return
    text, kb = await _render_adv_menu(db, acc)
    await message.answer(text, reply_markup=kb, parse_mode="HTML")


@router.message(ExtrasStates.waiting_msg_gap_count)
async def msg_adv_gap(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["adv_acc_id"])
    raw = (message.text or "").strip()
    if not raw.isdigit() or int(raw) < 1:
        await message.answer("أرسل رقماً صحيحاً أكبر من 0.")
        return
    await db.update_account_fields(acc_id, msg_gap_count=min(500, int(raw)))
    await _finish_adv_set(message, state, db, acc_id)


@router.message(ExtrasStates.waiting_jitter_sigma)
async def msg_adv_sigma(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["adv_acc_id"])
    raw = (message.text or "").strip()
    if not raw.isdigit() or not (5 <= int(raw) <= 80):
        await message.answer("أرسل رقماً بين 5 و 80.")
        return
    await db.update_account_fields(acc_id, jitter_sigma_pct=int(raw))
    await _finish_adv_set(message, state, db, acc_id)


@router.message(ExtrasStates.waiting_wm_template)
async def msg_adv_wm(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["adv_acc_id"])
    tpl = (message.text or "").strip()[:120]
    if not tpl:
        await message.answer("أرسل نصاً صالحاً للعلامة المائية.")
        return
    await db.update_account_fields(acc_id, watermark_template=tpl)
    await _finish_adv_set(message, state, db, acc_id)


@router.message(ExtrasStates.waiting_sniper_limit)
async def msg_adv_sniper_lim(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["adv_acc_id"])
    raw = (message.text or "").strip()
    if not raw.isdigit() or int(raw) < 1:
        await message.answer("أرسل رقماً صحيحاً أكبر من 0.")
        return
    await db.update_account_fields(acc_id, sniper_daily_limit=min(200, int(raw)))
    await _finish_adv_set(message, state, db, acc_id)


@router.message(ExtrasStates.waiting_disc_template)
async def msg_adv_disc_tpl(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["adv_acc_id"])
    tpl = (message.text or "").strip()[:500]
    if not tpl:
        await message.answer("أرسل نصاً صالحاً للتعليق.")
        return
    await db.update_account_fields(acc_id, disc_comment_template=tpl)
    await _finish_adv_set(message, state, db, acc_id)


@router.message(ExtrasStates.waiting_disc_limit)
async def msg_adv_disc_lim(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["adv_acc_id"])
    raw = (message.text or "").strip()
    if not raw.isdigit() or int(raw) < 1:
        await message.answer("أرسل رقماً صحيحاً أكبر من 0.")
        return
    await db.update_account_fields(acc_id, disc_comment_daily_limit=min(200, int(raw)))
    await _finish_adv_set(message, state, db, acc_id)


# -------------------------- قواعد Sniper Reply --------------------------
@router.callback_query(F.data.regexp(r"^acc:(\d+):sniper:list$"))
async def cb_sniper_list(cb: CallbackQuery, db: Database) -> None:
    acc_id = int(cb.data.split(":")[1])
    acc = await db.get_account(acc_id, cb.from_user.id)
    if not acc:
        return
    rules = await db.list_sniper_rules(acc_id)
    lines = ["<blockquote><b>قواعد القنص بالكلمات المفتاحية (Sniper Reply)</b>"]
    rows: list[list[InlineKeyboardButton]] = []
    if not rules:
        lines.append("لا توجد قواعد بعد. اضغط إضافة قاعدة للبدء.")
    else:
        for r in rules:
            lines.append(f"• <b>{r['keywords']}</b> → {(r['reply_text'] or '')[:40]}")
            rows.append([
                InlineKeyboardButton(
                    text=f"حذف: {r['keywords'][:25]}",
                    callback_data=f"acc:{acc_id}:sniper:del:{r['id']}",
                    style="danger",
                )
            ])
    lines.append("</blockquote>")
    rows.append([InlineKeyboardButton(text="➕ إضافة قاعدة جديدة", callback_data=f"acc:{acc_id}:sniper:add", style="success")])
    rows.append([await styled_btn(db, "back_home", callback_data=f"acc:{acc_id}:adv_menu")])
    await cb.message.edit_text("\n".join(lines), reply_markup=InlineKeyboardMarkup(inline_keyboard=rows), parse_mode="HTML")
    await cb.answer()


@router.callback_query(F.data.regexp(r"^acc:(\d+):sniper:add$"))
async def cb_sniper_add(cb: CallbackQuery, state: FSMContext) -> None:
    acc_id = int(cb.data.split(":")[1])
    await state.update_data(adv_acc_id=acc_id)
    await state.set_state(ExtrasStates.waiting_sniper_rule_kw)
    await cb.message.edit_text(
        "<blockquote>أرسل الكلمات المفتاحية مفصولة بفاصلة <code>,</code>\nمثال: <code>عايز مبرمج, مطلوب مصمم, مين بيبيع</code></blockquote>",
        parse_mode="HTML",
    )
    await cb.answer()


@router.message(ExtrasStates.waiting_sniper_rule_kw)
async def msg_sniper_kw(message: Message, state: FSMContext) -> None:
    kws = (message.text or "").strip()
    if not kws:
        await message.answer("أرسل كلمة مفتاحية واحدة على الأقل.")
        return
    await state.update_data(sniper_kw=kws)
    await state.set_state(ExtrasStates.waiting_sniper_rule_reply)
    await message.answer(
        "<blockquote>أرسل الآن <b>نص الرد</b> عند ظهور أي من هذه الكلمات (يدعم Spintax و HTML):</blockquote>",
        parse_mode="HTML",
    )


@router.message(ExtrasStates.waiting_sniper_rule_reply)
async def msg_sniper_reply(message: Message, state: FSMContext, db: Database) -> None:
    data = await state.get_data()
    acc_id = int(data["adv_acc_id"])
    kws = data["sniper_kw"]
    await state.clear()
    await db.add_sniper_rule(acc_id, kws, message.html_text or message.text or "")
    await message.answer(
        "تم حفظ قاعدة Sniper Reply بنجاح ✅",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="عرض القواعد", callback_data=f"acc:{acc_id}:sniper:list", style="primary")]]
        ),
    )


@router.callback_query(F.data.regexp(r"^acc:(\d+):sniper:del:(\d+)$"))
async def cb_sniper_del(cb: CallbackQuery, db: Database) -> None:
    parts = cb.data.split(":")
    acc_id, rule_id = int(parts[1]), int(parts[4])
    await db.delete_sniper_rule(acc_id, rule_id)
    await cb.answer("تم حذف القاعدة ✅")
    await cb_sniper_list(cb, db)


@router.message(ExtrasStates.waiting_pw_range)
async def msg_adv_pw_range(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["adv_acc_id"])
    raw = (message.text or "").strip().replace(" ", "")
    if "-" not in raw:
        await message.answer("استخدم الصيغة <code>10-25</code>.", parse_mode="HTML")
        return
    parts = raw.split("-", 1)
    if not (parts[0].isdigit() and parts[1].isdigit()):
        await message.answer("أرسل رقمين صحيحين مثل <code>10-25</code>.", parse_mode="HTML")
        return
    lo, hi = max(1, int(parts[0])), max(1, int(parts[1]))
    if lo > hi:
        lo, hi = hi, lo
    await db.update_account_fields(acc_id, passive_warmup_min_min=lo, passive_warmup_max_min=min(360, hi))
    await _finish_adv_set(message, state, db, acc_id)


@router.message(ExtrasStates.waiting_pw_channels)
async def msg_adv_pw_channels(message: Message, state: FSMContext, db: Database) -> None:
    acc_id = int((await state.get_data())["adv_acc_id"])
    raw = (message.text or "").strip()
    if raw in ("تلقائي", "auto", "clear", "مسح", "-"):
        val = ""
    else:
        val = raw[:600]
    await db.update_account_fields(acc_id, passive_warmup_channels=val)
    await _finish_adv_set(message, state, db, acc_id)
