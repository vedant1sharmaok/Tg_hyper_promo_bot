"""
Item 11: User profile/account status page.
Shows tier, accounts, campaigns, referral stats, points, reseller info.
"""
import logging
import datetime
import os
import httpx
from aiogram import Router, types, F
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from database import (
    users_col, accounts_col, campaigns_col, referrals_col,
    get_user_referral, get_free_limits, get_premium_limits, is_reseller, resellers_col
)
from config import ADMINS
from utils.styled_buttons import send_styled, SB_ROW, build_styled_keyboard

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


router = Router()
logger = logging.getLogger("handlers.profile")


async def _get_tier_label(uid: int, user: dict) -> str:
    is_res = await is_reseller(uid)
    if uid in ADMINS:
        base = "👑 Owner"
    elif user and user.get("is_premium"):
        base = "💎 Premium"
    else:
        base = "🆓 Free"
    if is_res:
        return f"{base} & 🤝 Reseller"
    return base


@router.callback_query(F.data == "menu_profile")
async def cb_menu_profile(call: types.CallbackQuery):
    await call.answer()
    uid  = call.from_user.id
    user = await users_col.find_one({"telegram_id": uid})

    tier = await _get_tier_label(uid, user)
    acc_count  = await accounts_col.count_documents({"owner_id": uid})
    camp_count = await campaigns_col.count_documents({"owner_id": uid})

    # Limits
    if uid in ADMINS:
        acc_limit = camp_limit = "∞"
    elif user and user.get("is_premium"):
        prem = await get_premium_limits()
        acc_limit  = "∞" if prem["accounts"]  == 0 else str(prem["accounts"])
        camp_limit = "∞" if prem["campaigns"] == 0 else str(prem["campaigns"])
    else:
        lims = await get_free_limits()
        acc_limit  = str(lims["accounts"])
        camp_limit = str(lims["campaigns"])

    # Premium expiry
    expiry_txt = ""
    if user and user.get("is_premium") and user.get("premium_expiry"):
        exp = user["premium_expiry"]
        if isinstance(exp, datetime.datetime):
            rem = (exp - datetime.datetime.utcnow()).days
            expiry_txt = f"\n⏳ Premium expires in <b>{max(0,rem)}</b> days ({exp.strftime('%Y-%m-%d')})"

    # Referral stats
    ref_doc   = await get_user_referral(uid)
    ref_pts   = ref_doc.get("points", 0)
    ref_count = len(ref_doc.get("referrals", []))

    # Reseller info
    reseller_section = ""
    res_doc = await resellers_col.find_one({"uid": uid})
    if res_doc:
        comm_pct     = res_doc.get("commission_pct", 0)
        earnings_inr = res_doc.get("earnings_inr", 0.0)
        earnings_st  = res_doc.get("earnings_stars", 0)
        earnings_cr  = res_doc.get("earnings_crypto", 0.0)
        reseller_section = (
            f"\n\n🤝 <b>Reseller Info</b>\n"
            f"Commission: <b>{comm_pct}%</b>\n"
            f"💰 Earnings INR: ₹{earnings_inr:.2f}\n"
            f"⭐ Earnings Stars: {earnings_st}\n"
            f"🪙 Earnings Crypto: ${earnings_cr:.4f}"
        )

    # Free usage this month (Item 2)
    from database import get_user_free_usage, get_free_tier_settings
    free_settings = await get_free_tier_settings()
    if not (uid in ADMINS or (user and user.get("is_premium"))):
        usage = await get_user_free_usage(uid)
        used_min  = usage["seconds_used"] // 60
        total_min = free_settings["monthly_minutes"]
        remaining = max(0, total_min - used_min)
        free_usage_txt = (
            f"\n\n⏱️ <b>Free Monthly Usage</b>\n"
            f"Used: {used_min}/{total_min} min | Remaining: {remaining} min"
        )
    else:
        free_usage_txt = ""

    txt = (
        f"👤 <b>My Profile</b>\n\n"
        f"🏷️ Tier: <b>{tier}</b>{expiry_txt}\n\n"
        f"📱 Accounts: <b>{acc_count}/{acc_limit}</b>\n"
        f"📣 Campaigns: <b>{camp_count}/{camp_limit}</b>\n\n"
        f"👥 Total Referrals: <b>{ref_count}</b>\n"
        f"🎯 Referral Points: <b>{ref_pts}</b>"
        f"{free_usage_txt}"
        f"{reseller_section}"
    )

    rows = []
    if res_doc:
        rows += [
            [
                SB_ROW("💸 Withdraw INR",   callback_data="res_withdraw_inr",   style="success"),
                SB_ROW("⭐ Withdraw Stars", callback_data="res_withdraw_stars", style="success"),
            ],
            [SB_ROW("🪙 Withdraw Crypto",   callback_data="res_withdraw_crypto", style="success")],
            [SB_ROW("◀️ Reseller Panel",    callback_data="menu_reseller",       style="success")],
        ]
    rows.append([SB_ROW("🏠 Main Menu", callback_data="menu_main", style="primary")])

    await _menu_edit_or_send(call, txt, rows)
