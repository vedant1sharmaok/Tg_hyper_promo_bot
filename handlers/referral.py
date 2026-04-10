"""
Referral system — earn points by inviting users, redeem for free premium.
"""
import logging
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from database import (
    users_col, referrals_col, get_referral_settings,
    get_user_referral, add_referral_points, get_setting, set_setting,
)
import datetime

router = Router()
logger = logging.getLogger("handlers.referral")


async def handle_referral_start(uid: int, ref_code: str, bot):
    """Called when a new user starts with ?start=ref_XXXX"""
    settings = await get_referral_settings()
    if not settings["enabled"]:
        return

    try:
        referrer_uid = int(ref_code)
    except (ValueError, TypeError):
        return

    if referrer_uid == uid:
        return  # Can't refer yourself

    ref_doc = await get_user_referral(uid)
    if ref_doc.get("referred_by"):
        return  # Already referred

    # Mark this user as referred
    await referrals_col.update_one(
        {"uid": uid},
        {"$set": {"referred_by": referrer_uid}},
        upsert=True,
    )
    # Give referrer points
    pts = settings["points_per_ref"]
    await referrals_col.update_one(
        {"uid": referrer_uid},
        {"$inc": {"points": pts}, "$push": {"referrals": uid}},
        upsert=True,
    )
    logger.info(f"Referral: {uid} referred by {referrer_uid}, +{pts} pts")
    try:
        await bot.send_message(
            referrer_uid,
            f"🎉 <b>New referral!</b> Someone joined using your link.\n"
            f"You earned <b>+{pts} points</b>!"
        )
    except Exception:
        pass


@router.message(Command("referral"))
@router.message(Command("refer"))
async def referral_cmd(msg: types.Message, bot=None):
    uid      = msg.from_user.id
    settings = await get_referral_settings()
    if not settings["enabled"]:
        return await msg.answer("❌ Referral system is currently disabled.")

    # Auto-fetch bot username from Telegram if not cached
    bot_uname = await get_setting("bot_username", "")
    if not bot_uname:
        try:
            _bot = bot or msg.bot
            me = await _bot.get_me()
            bot_uname = me.username or "mypromobot"
            from database import set_setting
            await set_setting("bot_username", bot_uname)
        except Exception:
            bot_uname = "mypromobot"
    ref_doc   = await get_user_referral(uid)
    points    = ref_doc.get("points", 0)
    ref_count = len(ref_doc.get("referrals", []))

    link = f"https://t.me/{bot_uname}?start=ref_{uid}"

    txt = (
        f"👥 <b>Your Referral</b>\n\n"
        f"🔗 Your link:\n<code>{link}</code>\n\n"
        f"📊 Points: <b>{points}</b>\n"
        f"👤 Total referrals: <b>{ref_count}</b>\n"
        f"Points per referral: <b>{settings['points_per_ref']}</b>\n\n"
    )

    b = InlineKeyboardBuilder()
    if settings["redeem_enabled"]:
        cost = settings["redeem_points"]
        days = settings["redeem_days"]
        txt += f"🎁 Redeem <b>{cost} points</b> for <b>{days} days</b> Premium\n"
        b.row(InlineKeyboardButton(
            text=f"🎁 Redeem {cost} pts → {days}d Premium",
            callback_data="referral_redeem"
        ))
    else:
        txt += "🎁 <i>Redemption window is currently closed.</i>\n"

    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    await msg.answer(txt, reply_markup=b.as_markup())


@router.callback_query(F.data == "referral_redeem")
async def cb_referral_redeem(call: types.CallbackQuery):
    uid      = call.from_user.id
    settings = await get_referral_settings()

    if not settings["redeem_enabled"]:
        await call.answer("❌ Redemption is currently closed.", show_alert=True); return

    ref_doc = await get_user_referral(uid)
    points  = ref_doc.get("points", 0)
    cost    = settings["redeem_points"]
    days    = settings["redeem_days"]

    if points < cost:
        await call.answer(f"❌ Not enough points ({points}/{cost}).", show_alert=True); return

    # Deduct points
    await referrals_col.update_one({"uid": uid}, {"$inc": {"points": -cost}})

    # Add premium days
    now    = datetime.datetime.utcnow()
    user   = await users_col.find_one({"telegram_id": uid})
    curr   = user.get("premium_expiry") if user else None
    base   = curr if isinstance(curr, datetime.datetime) and curr > now else now
    expiry = base + datetime.timedelta(days=days)

    await users_col.update_one(
        {"telegram_id": uid},
        {"$set": {"is_premium": True, "premium_expiry": expiry, "premium_plan": "Referral Reward"}},
        upsert=True,
    )

    await call.answer("🎉 Redeemed!", show_alert=True)
    await call.message.answer(
        f"🎉 <b>Premium Activated!</b>\n\n"
        f"💎 <b>{days} days</b> added via referral redemption.\n"
        f"⏳ Expires: {expiry.strftime('%Y-%m-%d')}"
    )
