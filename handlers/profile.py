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
                    "text": txt,
                    "parse_mode": "HTML",
                    "reply_markup": {"inline_keyboard": keyboard},
                    "disable_web_page_preview": True,
                })
                if resp.json().get("ok"):
                    return
        except Exception:
            pass
        await send_styled(chat_id=msg.chat.id, text=txt, rows=rows, bot_token=tok)
    else:
        b = InlineKeyboardBuilder()
        if res_doc:
            b.row(
                InlineKeyboardButton(text="💸 Withdraw INR",    callback_data="res_withdraw_inr"),
                InlineKeyboardButton(text="⭐ Withdraw Stars",  callback_data="res_withdraw_stars"),
            )
            b.row(InlineKeyboardButton(text="🪙 Withdraw Crypto", callback_data="res_withdraw_crypto"))
            b.row(InlineKeyboardButton(text="◀️ Reseller Panel",  callback_data="menu_reseller"))
        b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
        try:
            await msg.edit_text(txt, reply_markup=b.as_markup(), parse_mode="HTML")
        except Exception:
            await msg.answer(txt, reply_markup=b.as_markup(), parse_mode="HTML")
