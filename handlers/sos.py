"""
Item 5: Admin SOS — users can contact admin directly from main menu.
Admin replies by replying to the forwarded message in the bot.
"""
import logging
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from database import sos_col, get_setting
from config import ADMINS

router = Router()
logger = logging.getLogger("handlers.sos")

class SosStates(StatesGroup):
    waiting_message = State()

# ── User side ─────────────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_sos")
async def cb_menu_sos(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="❌ Cancel", callback_data="menu_main"))
    try:
        await call.message.edit_text(
            "📟 <b>Contact Admin (SOS)</b>\n\n"
            "Type your message below and send it.\n"
            "Admin will reply directly to you.\n\n"
            "<i>Use this for urgent issues, payment problems, or account help.</i>",
            reply_markup=b.as_markup()
        )
    except Exception:
        await call.message.answer(
            "📟 <b>Contact Admin (SOS)</b>\n\nType your message:",
            reply_markup=b.as_markup()
        )
    await state.set_state(SosStates.waiting_message)

@router.message(SosStates.waiting_message)
async def receive_sos_message(msg: types.Message, state: FSMContext):
    uid      = msg.from_user.id
    uname    = msg.from_user.username or "no_username"
    name     = msg.from_user.first_name or ""
    text     = msg.text or msg.caption or "[media message]"

    # Find admin to notify
    admin_uid = ADMINS[0] if ADMINS else None
    if not admin_uid:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
        await msg.answer("⚠️ Admin contact not configured.", reply_markup=b.as_markup())
        await state.clear(); return

    # Forward to admin
    admin_text = (
        f"📟 <b>SOS from User</b>\n\n"
        f"👤 Name: {name}\n"
        f"🔗 Username: @{uname}\n"
        f"🆔 ID: <code>{uid}</code>\n\n"
        f"💬 Message:\n{text}\n\n"
        f"<i>Reply to this message to respond to the user.</i>"
    )
    b_admin = InlineKeyboardBuilder()
    b_admin.row(InlineKeyboardButton(
        text=f"💬 Reply to @{uname}",
        callback_data=f"sos_reply:{uid}"
    ))
    try:
        fwd_msg = await msg.bot.send_message(admin_uid, admin_text, reply_markup=b_admin.as_markup())
        # Store SOS in DB
        await sos_col.insert_one({
            "from_uid":      uid,
            "from_username": uname,
            "text":          text,
            "admin_msg_id":  fwd_msg.message_id,
            "status":        "open",
        })
    except Exception as e:
        logger.error(f"SOS forward to admin failed: {e}")

    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    await msg.answer(
        "✅ <b>Message sent to admin!</b>\n\nYou'll receive a reply here when admin responds.",
        reply_markup=b.as_markup()
    )
    await state.clear()

# ── Admin reply side ──────────────────────────────────────────────────────────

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
        f"<i>Send /cancel to abort.</i>"
    )

class SosReplyState(StatesGroup):
    waiting_reply = State()

@router.message(SosReplyState.waiting_reply)
async def send_sos_reply(msg: types.Message, state: FSMContext):
    if msg.from_user.id not in ADMINS:
        await state.clear(); return
    if msg.text and msg.text.strip() == "/cancel":
        await msg.answer("❌ Reply cancelled."); await state.clear(); return
    data       = await state.get_data()
    target_uid = data.get("sos_target_uid")
    admin_name = msg.from_user.first_name or "Admin"
    reply_text = msg.text or msg.caption or "[media]"
    try:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="📟 Reply Again", callback_data="menu_sos"))
        b.row(InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"))
        await msg.bot.send_message(
            target_uid,
            f"📬 <b>Reply from Admin ({admin_name}):</b>\n\n{reply_text}",
            reply_markup=b.as_markup()
        )
        await msg.answer("✅ Reply sent!")
    except Exception as e:
        await msg.answer(f"❌ Could not send: {e}")
    await state.clear()
