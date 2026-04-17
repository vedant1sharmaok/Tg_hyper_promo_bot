"""
Item 10: Referral system with force-join verification.
- Referral only completes when user joins ALL force-join channels.
- Referrer gets "pending" notification when someone uses their code.
- When referree joins all channels + clicks Verify → points awarded.
- Admin panel manages redeem on/off, points, days.
"""
import logging
import datetime
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from database import (
    users_col, referrals_col, get_referral_settings,
    get_user_referral, add_referral_points, get_setting, set_setting,
    get_force_join_channels,
)

router = Router()
logger = logging.getLogger("handlers.referral")


async def handle_referral_start(uid: int, ref_code: str, bot):
    """
    Called when a new user starts with ?start=ref_XXXX.
    Item 10: Don't award points yet — set pending_referral and notify referrer.
    Points only awarded after force-join verification.
    """
    settings = await get_referral_settings()
    if not settings["enabled"]:
        return

    try:
        referrer_uid = int(ref_code)
    except (ValueError, TypeError):
        return

    if referrer_uid == uid:
        return

    ref_doc = await get_user_referral(uid)
    if ref_doc.get("referred_by") or ref_doc.get("pending_referral"):
        return  # Already referred or pending

    # Mark as pending — not yet verified via force-join
    await referrals_col.update_one(
        {"uid": uid},
        {"$set": {"pending_referral": referrer_uid}},
        upsert=True,
    )
    logger.info(f"Pending referral: {uid} via {referrer_uid}")

    # Notify referrer: someone used their link (pending verification)
    try:
        await bot.send_message(
            referrer_uid,
            f"🔔 <b>New Referral Pending!</b>\n\n"
            f"Someone used your referral link.\n"
            f"Points will be awarded once they verify by joining all required channels.\n\n"
            f"<i>Stay tuned for confirmation!</i>"
        )
    except Exception:
        pass


async def verify_referral_on_join(uid: int, bot) -> bool:
    """
    Called after a user passes force-join check.
    If they have a pending_referral, verify it now and award points.
    Returns True if a referral was completed.
    """
    ref_doc = await get_user_referral(uid)
    referrer_uid = ref_doc.get("pending_referral")
    if not referrer_uid:
        return False

    # Check all force-join channels are joined
    channels = await get_force_join_channels()
    for ch in channels:
        try:
            m = await bot.get_chat_member(f"@{ch}", uid)
            if m.status in ("left", "kicked", "banned"):
                return False  # Not yet joined all channels
        except Exception:
            return False

    # All channels joined — award points
    settings = await get_referral_settings()
    pts = settings["points_per_ref"]

    await referrals_col.update_one(
        {"uid": uid},
        {"$set": {"referred_by": referrer_uid}, "$unset": {"pending_referral": ""}},
        upsert=True,
    )
    await referrals_col.update_one(
        {"uid": referrer_uid},
        {"$inc": {"points": pts}, "$push": {"referrals": uid}},
        upsert=True,
    )
    logger.info(f"Referral verified: {uid} referred by {referrer_uid}, +{pts} pts")

    # Notify referrer: confirmed
    try:
        await bot.send_message(
            referrer_uid,
            f"🎉 <b>Referral Confirmed!</b>\n\n"
            f"Your referral has verified by joining all channels.\n"
            f"You earned <b>+{pts} points</b>!"
        )
    except Exception:
        pass

    return True


@router.message(Command("referral"))
@router.message(Command("refer"))
async def referral_cmd(msg: types.Message, bot=None):
    uid      = msg.from_user.id
    settings = await get_referral_settings()
    if not settings["enabled"]:
        return await msg.answer("❌ Referral system is currently disabled.")

    bot_uname = await get_setting("bot_username", "")
    if not bot_uname:
        try:
            _bot = bot or msg.bot
            me = await _bot.get_me()
            bot_uname = me.username or "mypromobot"
            await set_setting("bot_username", bot_uname)
        except Exception:
            bot_uname = "mypromobot"

    ref_doc   = await get_user_referral(uid)
    points    = ref_doc.get("points", 0)
    ref_count = len(ref_doc.get("referrals", []))
    pending   = ref_doc.get("pending_referral")
    link      = f"https://t.me/{bot_uname}?start=ref_{uid}"

    pending_txt = ""
    if pending:
        pending_txt = "\n⏳ <i>You have a pending referral waiting for channel verification.</i>"

    txt = (
        f"👥 <b>Your Referral</b>\n\n"
        f"🔗 Your link:\n<code>{link}</code>\n\n"
        f"📊 Points: <b>{points}</b>\n"
        f"👤 Verified referrals: <b>{ref_count}</b>\n"
        f"Per referral: <b>{settings['points_per_ref']} pts</b>"
        f"{pending_txt}\n\n"
    )

    b = InlineKeyboardBuilder()
    if settings["redeem_enabled"]:
        cost = settings["redeem_points"]
        days = settings["redeem_days"]
        txt += f"🎁 Redeem <b>{cost} points</b> → <b>{days} days</b> Premium\n"
        if points >= cost:
            b.row(InlineKeyboardButton(
                text=f"🎁 Redeem {cost} pts → {days}d Premium",
                callback_data="referral_redeem"
            ))
        else:
            txt += f"<i>Need {cost - points} more points to redeem.</i>\n"
    else:
        txt += "🎁 <i>Redemption is currently closed.</i>\n"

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

    await referrals_col.update_one({"uid": uid}, {"$inc": {"points": -cost}})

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
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    await call.message.answer(
        f"🎉 <b>Premium Activated!</b>\n\n"
        f"💎 <b>{days} days</b> added via referral points.\n"
        f"⏳ Expires: {expiry.strftime('%Y-%m-%d')}",
        reply_markup=b.as_markup()
    )
