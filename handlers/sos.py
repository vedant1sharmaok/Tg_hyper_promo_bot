"""
SOS: Users contact admin directly. Edit-in-place with styled coloured buttons.
"""
import logging
from aiogram import Router, types, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from utils.styled_buttons import SB_ROW, send_styled
from database import sos_col
from config import ADMINS

router = Router()
logger = logging.getLogger("handlers.sos")

class SosStates(StatesGroup):
    waiting_message = State()

class SosReplyState(StatesGroup):
    waiting_reply = State()


async def _menu_edit_or_send(call_or_msg, text: str, rows: list):
    """
    Edit current message in-place with styled coloured buttons.
    Chain: editMessageText → editMessageCaption → deleteMessage+send.
    """
    import httpx as _httpx, os as _os
    from utils.styled_buttons import build_styled_keyboard, send_styled
    tok = _os.getenv("BOT_TOKEN")
    is_cb  = hasattr(call_or_msg, "message")
    msg    = call_or_msg.message if is_cb else call_or_msg
    chat_id    = msg.chat.id
    message_id = msg.message_id
    keyboard   = build_styled_keyboard(rows)
    reply_markup = {"inline_keyboard": keyboard}

    if tok:
        base = f"https://api.telegram.org/bot{tok}"
        async with _httpx.AsyncClient(timeout=15) as client:
            r = await client.post(f"{base}/editMessageText", json={
                "chat_id": chat_id, "message_id": message_id,
                "text": text, "parse_mode": "HTML",
                "reply_markup": reply_markup, "disable_web_page_preview": True,
            })
            if r.json().get("ok"): return
            r2 = await client.post(f"{base}/editMessageCaption", json={
                "chat_id": chat_id, "message_id": message_id,
                "caption": text, "parse_mode": "HTML", "reply_markup": reply_markup,
            })
            if r2.json().get("ok"): return
            try:
                await client.post(f"{base}/deleteMessage",
                    json={"chat_id": chat_id, "message_id": message_id})
            except Exception: pass
        await send_styled(chat_id=chat_id, text=text, rows=rows, bot_token=tok)
    else:
        from aiogram.utils.keyboard import InlineKeyboardBuilder
        from aiogram.types import InlineKeyboardButton
        b = InlineKeyboardBuilder()
        for row in rows:
            btns = row if isinstance(row, list) else [row]
            b.row(*[InlineKeyboardButton(
                text=btn["text"], callback_data=btn.get("callback_data"), url=btn.get("url")
            ) for btn in btns if btn.get("text")])
        kb = b.as_markup()
        try:
            await msg.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            try:
                await msg.edit_caption(caption=text, reply_markup=kb, parse_mode="HTML")
            except Exception:
                await msg.answer(text, reply_markup=kb, parse_mode="HTML")



@router.callback_query(F.data == "menu_sos")
async def cb_menu_sos(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    rows = [
        [SB_ROW("❌ Cancel", callback_data="menu_main", style="danger")],
    ]
    await _menu_edit_or_send(
    call,
    '<tg-emoji id="5238025132177369293">📟</tg-emoji> <b>Contact Admin (SOS)</b>\n\n',
        "Type your message below and send it.\n"
        "Admin will reply to you directly here.\n\n"
        "<i>Use for payment issues, account problems, or urgent help.</i>",
        rows
    )
    await state.set_state(SosStates.waiting_message)


@router.message(SosStates.waiting_message)
async def receive_sos_message(msg: types.Message, state: FSMContext):
    uid   = msg.from_user.id
    uname = msg.from_user.username or "no_username"
    name  = msg.from_user.first_name or ""
    text  = msg.text or msg.caption or "[media message]"
    admin_uid = ADMINS[0] if ADMINS else None

    if not admin_uid:
        await send_styled(
            chat_id=uid, text="⚠️ Admin contact not configured.",
            rows=[[SB_ROW("🏠 Main Menu", callback_data="menu_main", style="primary")]]
        )
        await state.clear(); return

    b_admin = InlineKeyboardBuilder()
    b_admin.row(InlineKeyboardButton(
        text=f"💬 Reply to @{uname}", callback_data=f"sos_reply:{uid}"
    ))
    try:
        fwd = await msg.bot.send_message(
            admin_uid,
            f"📟 <b>SOS from User</b>\n\n"
            f"👤 Name: {name}\n🔗 @{uname}\n🆔 <code>{uid}</code>\n\n"
            f"💬 <b>Message:</b>\n{text}\n\n<i>Tap Reply to respond.</i>",
            reply_markup=b_admin.as_markup()
        )
        await sos_col.insert_one({
            "from_uid": uid, "from_username": uname,
            "text": text, "admin_msg_id": fwd.message_id, "status": "open",
        })
    except Exception as e:
        logger.error(f"SOS forward failed: {e}")

    await send_styled(
        chat_id=uid,
        text="✅ <b>Message sent to admin!</b>\n\nYou\'ll be notified here when admin replies.",
        rows=[[SB_ROW("🏠 Main Menu", callback_data="menu_main", style="primary")]]
    )
    await state.clear()


@router.callback_query(F.data.startswith("sos_reply:"))
async def cb_sos_reply_start(call: types.CallbackQuery, state: FSMContext):
    if call.from_user.id not in ADMINS:
        await call.answer("Not authorized.", show_alert=True); return
    await call.answer()
    target_uid = int(call.data.replace("sos_reply:", ""))
    await state.update_data(sos_target_uid=target_uid)
    await state.set_state(SosReplyState.waiting_reply)
    await call.message.answer(
        f"✏️ Type your reply to <code>{target_uid}</code>:\n"
        "<i>Send /cancel to abort.</i>",
        parse_mode="HTML"
    )


@router.message(SosReplyState.waiting_reply)
async def send_sos_reply(msg: types.Message, state: FSMContext):
    if msg.from_user.id not in ADMINS: await state.clear(); return
    if msg.text and msg.text.strip() == "/cancel":
        await msg.answer("❌ Reply cancelled."); await state.clear(); return
    data       = await state.get_data()
    target_uid = data.get("sos_target_uid")
    admin_name = msg.from_user.first_name or "Admin"
    reply_text = msg.text or msg.caption or "[media]"
    try:
        await send_styled(
            chat_id=target_uid,
            text=f"📬 <b>Reply from Admin ({admin_name}):</b>\n\n{reply_text}",
            rows=[
                [SB_ROW("📟 Send Another Message", callback_data="menu_sos",  style="success")],
                [SB_ROW("🏠 Main Menu",             callback_data="menu_main", style="primary")],
            ]
        )
        await msg.answer("✅ Reply sent to user.")
    except Exception as e:
        await msg.answer(f"❌ Could not send: {e}")
    await state.clear()
