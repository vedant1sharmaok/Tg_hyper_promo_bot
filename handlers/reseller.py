import os
"""
Items 12 & 13: Reseller system.
- Admin adds resellers by UID with commission % and discount %.
- Resellers get promo code = their UID.
- Before payment, user is asked for promo code (skippable).
- Reseller earns commission; user gets discount.
- Reseller can set payout info (UPI, TON wallet, Stars username).
- Withdraw flow: request → admin notified → accept/reject → mark paid.
"""
import logging
import datetime
from aiogram import Router, types, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from database import (
    resellers_col, withdrawals_col, users_col, get_setting
)
from config import ADMINS
from utils.styled_buttons import send_styled, edit_styled, SB_ROW

router = Router()
logger = logging.getLogger("handlers.reseller")


async def _send_reseller_sub(call, title: str, rows: list):
    """Edit current message in-place with styled buttons, fallback to new message."""
    import os, httpx
    from utils.styled_buttons import build_styled_keyboard
    tok = os.getenv("BOT_TOKEN")
    msg = call.message
    if tok:
        keyboard = build_styled_keyboard(rows)
        base = f"https://api.telegram.org/bot{tok}"
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                resp = await client.post(f"{base}/editMessageText", json={
                    "chat_id": msg.chat.id,
                    "message_id": msg.message_id,
                    "text": title,
                    "parse_mode": "HTML",
                    "reply_markup": {"inline_keyboard": keyboard},
                    "disable_web_page_preview": True,
                })
                if resp.json().get("ok"):
                    return
        except Exception:
            pass
        await send_styled(chat_id=msg.chat.id, text=title, rows=rows, bot_token=tok)
    else:
        b = InlineKeyboardBuilder()
        for row in rows:
            btns = row if isinstance(row, list) else [row]
            b.row(*[InlineKeyboardButton(
                text=btn["text"], callback_data=btn.get("callback_data"), url=btn.get("url")
            ) for btn in btns if btn.get("text")])
        try:
            await msg.edit_text(title, reply_markup=b.as_markup(), parse_mode="HTML")
        except Exception:
            await msg.answer(title, reply_markup=b.as_markup(), parse_mode="HTML")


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


class ResellerStates(StatesGroup):
    set_upi     = State()
    set_ton     = State()
    set_stars   = State()
    withdraw_confirm = State()


# ── Reseller panel (main menu entry) ─────────────────────────────────────────

@router.callback_query(F.data == "menu_reseller")
async def cb_menu_reseller(call: types.CallbackQuery):
    await call.answer()
    uid     = call.from_user.id
    res_doc = await resellers_col.find_one({"uid": uid})
    if not res_doc:
        await _menu_edit_or_send(call,
            "❌ You are not a registered reseller.",
            [[SB_ROW("🏠 Main Menu", callback_data="menu_main", style="primary")]]
        )
        return

    comm_pct     = res_doc.get("commission_pct", 0)
    disc_pct     = res_doc.get("discount_pct", 0)
    earnings_inr = res_doc.get("earnings_inr", 0.0)
    earnings_st  = res_doc.get("earnings_stars", 0)
    earnings_cr  = res_doc.get("earnings_crypto", 0.0)
    upi          = res_doc.get("upi_id", "Not set")
    ton          = res_doc.get("ton_wallet", "Not set")
    stars_uname  = res_doc.get("stars_username", "Not set")

    txt = (
        f"🤝 <b>Reseller Panel</b>\n\n"
        f"🏷️ Your Promo Code: <code>{uid}</code>\n"
        f"📈 Commission: <b>{comm_pct}%</b> | Discount given: <b>{disc_pct}%</b>\n\n"
        f"💰 <b>Earnings</b>\n"
        f"  ₹ INR: <b>{earnings_inr:.2f}</b>\n"
        f"  ⭐ Stars: <b>{earnings_st}</b>\n"
        f"  🪙 Crypto: <b>{earnings_cr:.4f}</b>\n\n"
        f"💳 <b>Payout Info</b>\n"
        f"  UPI: {upi}\n"
        f"  TON: {ton}\n"
        f"  Stars @: {stars_uname}"
    )
    rows = [
        [
            SB_ROW("💳 Set UPI ID",     callback_data="res_set_upi",  style="success"),
            SB_ROW("🪙 Set TON Wallet", callback_data="res_set_ton",  style="success"),
        ],
        [SB_ROW("⭐ Set Stars @",       callback_data="res_set_stars", style="success")],
        [
            SB_ROW("💸 Withdraw INR",   callback_data="res_withdraw_inr",   style="primary"),
            SB_ROW("⭐ Withdraw Stars", callback_data="res_withdraw_stars", style="primary"),
        ],
        [SB_ROW("🪙 Withdraw Crypto",   callback_data="res_withdraw_crypto", style="primary")],
        [SB_ROW("🏠 Main Menu",         callback_data="menu_main",           style="primary")],
    ]
    await _menu_edit_or_send(call, txt, rows)


# ── Set payout info ───────────────────────────────────────────────────────────

@router.callback_query(F.data.in_({"res_set_upi", "res_set_ton", "res_set_stars"}))
async def cb_res_set_payout(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    uid = call.from_user.id
    res_doc = await resellers_col.find_one({"uid": uid})
    if not res_doc:
        await call.answer("Not a reseller.", show_alert=True); return

    prompts = {
        "res_set_upi":   ("🏦 Send your UPI ID (e.g. name@bank):", ResellerStates.set_upi, "upi_id"),
        "res_set_ton":   ("🪙 Send your TON wallet address:", ResellerStates.set_ton, "ton_wallet"),
        "res_set_stars": ("⭐ Send your Telegram @username for Stars payment:", ResellerStates.set_stars, "stars_username"),
    }
    prompt, new_state, field = prompts[call.data]
    await state.update_data(res_payout_field=field)
    await state.set_state(new_state)
    rows = [[SB_ROW("❌ Cancel", callback_data="menu_reseller", style="danger")]]
    tok = os.getenv("BOT_TOKEN")
    if tok:
        await send_styled(chat_id=call.message.chat.id, text=prompt, rows=rows, bot_token=tok)
    else:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="❌ Cancel", callback_data="menu_reseller"))
        await call.message.answer(prompt, reply_markup=b.as_markup())


@router.message(ResellerStates.set_upi)
@router.message(ResellerStates.set_ton)
@router.message(ResellerStates.set_stars)
async def step_set_payout(msg: types.Message, state: FSMContext):
    uid  = msg.from_user.id
    data = await state.get_data()
    field = data.get("res_payout_field")
    val   = msg.text.strip().lstrip("@") if field == "stars_username" else msg.text.strip()
    await resellers_col.update_one({"uid": uid}, {"$set": {field: val}})
    rows = [[SB_ROW("◀️ Reseller Panel", callback_data="menu_reseller", style="success")]]
    tok = os.getenv("BOT_TOKEN")
    if tok:
        await send_styled(chat_id=msg.chat.id, text=f"✅ Updated: <code>{val}</code>", rows=rows, bot_token=tok)
    else:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="◀️ Reseller Panel", callback_data="menu_reseller"))
        await msg.answer(f"✅ Updated: <code>{val}</code>", reply_markup=b.as_markup())
    await state.clear()


# ── Withdraw flow ─────────────────────────────────────────────────────────────

@router.callback_query(F.data.in_({"res_withdraw_inr", "res_withdraw_stars", "res_withdraw_crypto", "reseller_withdraw"}))
async def cb_res_withdraw(call: types.CallbackQuery):
    await call.answer()
    uid     = call.from_user.id
    res_doc = await resellers_col.find_one({"uid": uid})
    if not res_doc:
        await call.answer("Not a reseller.", show_alert=True); return

    method_map = {
        "res_withdraw_inr":    ("inr",    "earnings_inr",    f"₹{res_doc.get('earnings_inr', 0):.2f}", res_doc.get("upi_id", "Not set")),
        "res_withdraw_stars":  ("stars",  "earnings_stars",  f"⭐{res_doc.get('earnings_stars', 0)}",   res_doc.get("stars_username", "Not set")),
        "res_withdraw_crypto": ("crypto", "earnings_crypto", f"${res_doc.get('earnings_crypto', 0):.4f}", res_doc.get("ton_wallet", "Not set")),
        "reseller_withdraw":   ("inr",    "earnings_inr",    f"₹{res_doc.get('earnings_inr', 0):.2f}", res_doc.get("upi_id", "Not set")),
    }
    method, field, amount_txt, payout_info = method_map[call.data]

    if method == "inr" and res_doc.get("earnings_inr", 0) <= 0:
        await call.answer("No INR earnings to withdraw.", show_alert=True); return
    if method == "stars" and res_doc.get("earnings_stars", 0) <= 0:
        await call.answer("No Stars earnings to withdraw.", show_alert=True); return
    if method == "crypto" and res_doc.get("earnings_crypto", 0) <= 0:
        await call.answer("No crypto earnings to withdraw.", show_alert=True); return

    admin_uid = ADMINS[0] if ADMINS else None
    uname     = (await users_col.find_one({"telegram_id": uid}, {"username": 1}) or {}).get("username", "")

    # Create withdrawal request
    req = {
        "reseller_uid":  uid,
        "username":      uname,
        "method":        method,
        "amount":        amount_txt,
        "payout_info":   payout_info,
        "status":        "pending",
        "created_at":    datetime.datetime.utcnow(),
    }
    from bson import ObjectId
    res_ins = await withdrawals_col.insert_one(req)
    wid = str(res_ins.inserted_id)

    # Notify admin
    if admin_uid:
        b_admin = InlineKeyboardBuilder()
        b_admin.row(
            InlineKeyboardButton(text="✅ Accept",  callback_data=f"wadmin_accept:{wid}"),
            InlineKeyboardButton(text="❌ Reject",  callback_data=f"wadmin_reject:{wid}"),
        )
        try:
            await call.bot.send_message(
                admin_uid,
                f"💸 <b>Withdrawal Request</b>\n\n"
                f"👤 Reseller: @{uname} (<code>{uid}</code>)\n"
                f"💰 Amount: <b>{amount_txt}</b>\n"
                f"📤 Method: <b>{method.upper()}</b>\n"
                f"🏦 Payout to: <code>{payout_info}</code>\n\n"
                f"Request ID: <code>{wid}</code>",
                reply_markup=b_admin.as_markup()
            )
        except Exception as e:
            logger.error(f"Withdraw notify admin failed: {e}")

    rows = [
        [SB_ROW("◀️ Reseller Panel", callback_data="menu_reseller", style="success")],
        [SB_ROW("🏠 Main Menu",      callback_data="menu_main",     style="primary")],
    ]
    await _menu_edit_or_send(
        call,
        f"✅ <b>Withdrawal Requested!</b>\n\n"
        f"Amount: <b>{amount_txt}</b> via <b>{method.upper()}</b>\n"
        f"Payout to: <code>{payout_info}</code>\n\n"
        f"Admin will process your request. You'll be notified here.",
        rows
    )


# ── Admin: accept/reject/mark paid ───────────────────────────────────────────

@router.callback_query(F.data.startswith("wadmin_accept:"))
async def cb_wadmin_accept(call: types.CallbackQuery):
    if call.from_user.id not in ADMINS:
        await call.answer("Not authorized.", show_alert=True); return
    await call.answer()
    from bson import ObjectId
    wid = call.data.replace("wadmin_accept:", "")
    req = await withdrawals_col.find_one({"_id": ObjectId(wid)})
    if not req:
        await call.answer("Not found.", show_alert=True); return

    # Recheck current balance
    res_doc = await resellers_col.find_one({"uid": req["reseller_uid"]})
    method  = req["method"]
    field_map = {"inr": "earnings_inr", "stars": "earnings_stars", "crypto": "earnings_crypto"}
    current_bal = res_doc.get(field_map.get(method, "earnings_inr"), 0) if res_doc else 0

    await withdrawals_col.update_one({"_id": ObjectId(wid)}, {"$set": {"status": "processing"}})
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="✅ Mark Paid",  callback_data=f"wadmin_paid:{wid}"))
    b.row(InlineKeyboardButton(text="❌ Mark Failed", callback_data=f"wadmin_failed:{wid}"))
    try:
        await call.message.edit_text(
            f"⏳ <b>Processing Withdrawal</b>\n\n"
            f"Reseller: @{req['username']} (<code>{req['reseller_uid']}</code>)\n"
            f"Amount: {req['amount']} | Method: {method.upper()}\n"
            f"Current balance: <b>{current_bal}</b>\n\n"
            f"Send payment to: <code>{req['payout_info']}</code>\n\n"
            f"After sending, mark as paid or failed.",
            reply_markup=b.as_markup()
        )
    except Exception: pass
    # Notify reseller
    try:
        await call.bot.send_message(
            req["reseller_uid"],
            f"⏳ <b>Withdrawal Processing</b>\n\n"
            f"Your withdrawal of {req['amount']} via {method.upper()} is being processed.\n"
            f"You'll receive a confirmation shortly."
        )
    except Exception: pass


@router.callback_query(F.data.startswith("wadmin_reject:"))
async def cb_wadmin_reject(call: types.CallbackQuery):
    if call.from_user.id not in ADMINS:
        await call.answer("Not authorized.", show_alert=True); return
    await call.answer()
    from bson import ObjectId
    wid = call.data.replace("wadmin_reject:", "")
    req = await withdrawals_col.find_one({"_id": ObjectId(wid)})
    if not req: return
    await withdrawals_col.update_one({"_id": ObjectId(wid)}, {"$set": {"status": "rejected"}})
    try:
        await call.message.edit_text(f"❌ Withdrawal {wid} rejected.")
    except Exception: pass
    try:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="📟 Contact Admin", callback_data="menu_sos"))
        b.row(InlineKeyboardButton(text="🏠 Main Menu",     callback_data="menu_main"))
        await call.bot.send_message(
            req["reseller_uid"],
            f"❌ <b>Withdrawal Rejected</b>\n\n"
            f"Your withdrawal of {req['amount']} was rejected.\n"
            f"Contact admin via SOS for details.",
            reply_markup=b.as_markup()
        )
    except Exception: pass


@router.callback_query(F.data.startswith("wadmin_paid:"))
async def cb_wadmin_paid(call: types.CallbackQuery):
    if call.from_user.id not in ADMINS:
        await call.answer("Not authorized.", show_alert=True); return
    await call.answer()
    from bson import ObjectId
    wid = call.data.replace("wadmin_paid:", "")
    req = await withdrawals_col.find_one({"_id": ObjectId(wid)})
    if not req: return
    # Deduct from reseller earnings
    method = req["method"]
    field_map = {"inr": "earnings_inr", "stars": "earnings_stars", "crypto": "earnings_crypto"}
    # Parse amount
    raw = req["amount"].replace("₹", "").replace("⭐", "").replace("$", "").strip()
    try: amt = float(raw)
    except Exception: amt = 0
    field = field_map.get(method, "earnings_inr")
    await resellers_col.update_one({"uid": req["reseller_uid"]}, {"$inc": {field: -amt}})
    await withdrawals_col.update_one({"_id": ObjectId(wid)}, {"$set": {"status": "paid"}})
    try:
        await call.message.edit_text(f"✅ Withdrawal {wid} marked as paid. Balance deducted.")
    except Exception: pass
    try:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="📟 SOS / Contact Admin", callback_data="menu_sos"))
        b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
        await call.bot.send_message(
            req["reseller_uid"],
            f"💰 <b>Payment Received!</b>\n\n"
            f"Your withdrawal of {req['amount']} via {method.upper()} has been sent.\n"
            f"Check your {method.upper()} account.\n\n"
            f"If you have any issues, contact admin via the SOS button.",
            reply_markup=b.as_markup()
        )
    except Exception: pass


@router.callback_query(F.data.startswith("wadmin_failed:"))
async def cb_wadmin_failed(call: types.CallbackQuery):
    if call.from_user.id not in ADMINS:
        await call.answer("Not authorized.", show_alert=True); return
    await call.answer()
    from bson import ObjectId
    wid = call.data.replace("wadmin_failed:", "")
    req = await withdrawals_col.find_one({"_id": ObjectId(wid)})
    if not req: return
    await withdrawals_col.update_one({"_id": ObjectId(wid)}, {"$set": {"status": "failed"}})
    try:
        await call.message.edit_text(f"❌ Withdrawal {wid} marked as failed.")
    except Exception: pass
    try:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="📟 Contact Admin (SOS)", callback_data="menu_sos"))
        await call.bot.send_message(
            req["reseller_uid"],
            f"⚠️ <b>Withdrawal Failed</b>\n\nThere was a problem processing your payment of {req['amount']}.\n"
            f"Please contact admin via SOS.",
            reply_markup=b.as_markup()
        )
    except Exception: pass
