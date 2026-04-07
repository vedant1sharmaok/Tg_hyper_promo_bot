import logging
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from database import (
    users_col, get_force_join_channels, get_setting, welcome_media_col,
    get_payment_maintenance, get_premium_plans,
)
from config import ADMINS

router = Router()
logger = logging.getLogger("handlers.user")

# ── Force join ────────────────────────────────────────────────────────────────

async def check_force_join(bot, uid):
    channels = await get_force_join_channels()
    not_joined = []
    for ch in channels:
        try:
            m = await bot.get_chat_member(f"@{ch}", uid)
            if m.status in ("left", "kicked", "banned"):
                not_joined.append(ch)
        except Exception:
            not_joined.append(ch)
    return not_joined

def force_join_keyboard(not_joined):
    b = InlineKeyboardBuilder()
    for ch in not_joined:
        b.row(InlineKeyboardButton(text=f"➕ Join @{ch}", url=f"https://t.me/{ch}"))
    b.row(InlineKeyboardButton(text="✅ I Joined - Check Again", callback_data="check_joined"))
    return b.as_markup()

# ── Main menu keyboard ────────────────────────────────────────────────────────

def main_menu_keyboard(is_admin=False, is_premium=False) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="📱 Accounts",     callback_data="menu_accounts"),
        InlineKeyboardButton(text="📣 Campaigns",    callback_data="menu_campaigns"),
    )
    b.row(
        InlineKeyboardButton(text="🔍 Scraper",      callback_data="menu_scraper"),
        InlineKeyboardButton(text="📋 My Logs",      callback_data="menu_logs"),
    )
    b.row(
        InlineKeyboardButton(text="🤖 AI Tools",     callback_data="menu_ai"),
        InlineKeyboardButton(text="📤 Import/Export", callback_data="menu_import_export"),
    )
    b.row(
        InlineKeyboardButton(text="💾 Backup",       callback_data="menu_backup"),
        InlineKeyboardButton(text="🌐 Language",     callback_data="menu_language"),
    )
    prem_lbl = "💎 Premium ✅" if is_premium else "💎 Get Premium"
    b.row(
        InlineKeyboardButton(text=prem_lbl,          callback_data="menu_premium"),
        InlineKeyboardButton(text="❓ Help",          callback_data="menu_help"),
    )
    if is_admin:
        b.row(InlineKeyboardButton(text="🛠️ Admin Panel", callback_data="menu_admin"))
    return b.as_markup()

def back_row(back_cb="menu_main", back_label="🏠 Main Menu"):
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text=back_label, callback_data=back_cb))
    return b.as_markup()

# ── /start ────────────────────────────────────────────────────────────────────

@router.message(Command("start"))
async def start_cmd(msg: types.Message):
    uid = msg.from_user.id
    user = await users_col.find_one({"telegram_id": uid})
    if not user:
        await users_col.insert_one({
            "telegram_id": uid,
            "username":    msg.from_user.username,
            "first_name":  msg.from_user.first_name,
            "language":    "en",
            "is_admin":    False,
            "is_premium":  False,
        })
    not_joined = await check_force_join(msg.bot, uid)
    if not_joined:
        media_doc = await welcome_media_col.find_one({"type": "start"})
        fj_text = "🔒 <b>Join our channels first to use this bot:</b>"
        fj_kb = force_join_keyboard(not_joined)
        if media_doc:
            mtype = media_doc.get("media_type")
            fid   = media_doc.get("file_id")
            cap   = media_doc.get("caption") or fj_text
            try:
                if mtype == "photo":
                    return await msg.answer_photo(fid, caption=cap, reply_markup=fj_kb, parse_mode="HTML")
                elif mtype == "video":
                    return await msg.answer_video(fid, caption=cap, reply_markup=fj_kb, parse_mode="HTML")
                elif mtype == "sticker":
                    await msg.answer_sticker(fid)
                    return await msg.answer(cap, reply_markup=fj_kb)
            except Exception as e:
                logger.warning(f"Force join media send failed: {e}")
        return await msg.answer(fj_text, reply_markup=fj_kb)
    await _send_welcome(msg, uid)

@router.callback_query(F.data == "check_joined")
async def cb_check_joined(call: types.CallbackQuery):
    not_joined = await check_force_join(call.bot, call.from_user.id)
    if not_joined:
        await call.answer("❌ Please join all channels first!", show_alert=True)
        try: await call.message.edit_reply_markup(reply_markup=force_join_keyboard(not_joined))
        except Exception: pass
        return
    await call.answer("✅ Verified!")
    try: await call.message.delete()
    except Exception: pass
    await _send_welcome(call.message, call.from_user.id)

async def _send_welcome(msg, uid):
    user       = await users_col.find_one({"telegram_id": uid})
    is_admin   = uid in ADMINS or (user and user.get("is_admin"))
    is_premium = bool(user and user.get("is_premium"))
    media_doc  = await welcome_media_col.find_one({"type": "start"})

    default_caption = (
        f"{'💎 <b>Premium Member</b> - Welcome back!\n\n' if is_premium else ''}"
        "👋 <b>Welcome to TG Hyper Promo Bot!</b>\n\n"
        "Automate Telegram promotions with multiple accounts.\n\n"
        "Choose an option below:"
    )
    kb = main_menu_keyboard(is_admin, is_premium)

    if media_doc:
        mtype = media_doc.get("media_type")
        fid   = media_doc.get("file_id")
        cap   = media_doc.get("caption") or default_caption
        try:
            if mtype == "photo":
                await msg.answer_photo(fid, caption=cap, reply_markup=kb, parse_mode="HTML"); return
            elif mtype == "video":
                await msg.answer_video(fid, caption=cap, reply_markup=kb, parse_mode="HTML"); return
            elif mtype == "sticker":
                await msg.answer_sticker(fid)
                await msg.answer(cap, reply_markup=kb); return
            elif mtype == "document":
                await msg.answer_document(fid, caption=cap, reply_markup=kb, parse_mode="HTML"); return
        except Exception as e:
            logger.warning(f"Welcome media send failed: {e}")

    await msg.answer(default_caption, reply_markup=kb)

async def _send_home(msg, uid):
    """Send main menu - uses home media if set, else plain text."""
    user       = await users_col.find_one({"telegram_id": uid})
    is_admin   = uid in ADMINS or (user and user.get("is_admin"))
    is_premium = bool(user and user.get("is_premium"))
    media_doc  = await welcome_media_col.find_one({"type": "home"})
    kb         = main_menu_keyboard(is_admin, is_premium)
    default_text = "🏠 <b>Main Menu</b>"

    if media_doc:
        mtype = media_doc.get("media_type")
        fid   = media_doc.get("file_id")
        cap   = media_doc.get("caption") or default_text
        try:
            if mtype == "photo":
                await msg.answer_photo(fid, caption=cap, reply_markup=kb, parse_mode="HTML"); return
            elif mtype == "video":
                await msg.answer_video(fid, caption=cap, reply_markup=kb, parse_mode="HTML"); return
            elif mtype == "sticker":
                await msg.answer_sticker(fid)
                await msg.answer(cap, reply_markup=kb); return
            elif mtype == "document":
                await msg.answer_document(fid, caption=cap, reply_markup=kb, parse_mode="HTML"); return
        except Exception as e:
            logger.warning(f"Home media send failed: {e}")

    await msg.answer(default_text, reply_markup=kb)

# ── Main Menu return ──────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_main")
async def cb_menu_main(call: types.CallbackQuery):
    await call.answer()
    uid        = call.from_user.id
    user       = await users_col.find_one({"telegram_id": uid})
    is_admin   = uid in ADMINS or (user and user.get("is_admin"))
    is_premium = bool(user and user.get("is_premium"))
    media_doc  = await welcome_media_col.find_one({"type": "home"})
    kb         = main_menu_keyboard(is_admin, is_premium)
    default_text = "🏠 <b>Main Menu</b>"

    if media_doc:
        mtype = media_doc.get("media_type")
        fid   = media_doc.get("file_id")
        cap   = media_doc.get("caption") or default_text
        try:
            if mtype == "photo":
                await call.message.answer_photo(fid, caption=cap, reply_markup=kb, parse_mode="HTML"); return
            elif mtype == "video":
                await call.message.answer_video(fid, caption=cap, reply_markup=kb, parse_mode="HTML"); return
            elif mtype == "sticker":
                await call.message.answer_sticker(fid)
                await call.message.answer(cap, reply_markup=kb); return
            elif mtype == "document":
                await call.message.answer_document(fid, caption=cap, reply_markup=kb, parse_mode="HTML"); return
        except Exception as e:
            logger.warning(f"Home media send failed: {e}")

    try:
        await call.message.edit_text(default_text, reply_markup=kb)
    except Exception:
        await call.message.answer(default_text, reply_markup=kb)

# ── Accounts sub-menu ─────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_accounts")
async def cb_menu_accounts(call: types.CallbackQuery):
    await call.answer()
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="➕ Add via OTP",     callback_data="acc_add_otp"),
        InlineKeyboardButton(text="📋 Add via Session", callback_data="acc_add_session"),
    )
    b.row(
        InlineKeyboardButton(text="📱 My Accounts",     callback_data="acc_list"),
        InlineKeyboardButton(text="❌ Remove Account",  callback_data="acc_remove"),
    )
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    try: await call.message.edit_text("📱 <b>Account Management</b>", reply_markup=b.as_markup())
    except Exception: await call.message.answer("📱 <b>Account Management</b>", reply_markup=b.as_markup())

# ── Campaigns sub-menu ────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_campaigns")
async def cb_menu_campaigns(call: types.CallbackQuery):
    await call.answer()
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="➕ New Message Campaign", callback_data="camp_new_msg"),
        InlineKeyboardButton(text="🔗 Forward Post Link",    callback_data="camp_from_link"),
    )
    b.row(InlineKeyboardButton(text="📋 My Campaigns", callback_data="camp_list"))
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    try: await call.message.edit_text("📣 <b>Campaign Management</b>", reply_markup=b.as_markup())
    except Exception: await call.message.answer("📣 <b>Campaign Management</b>", reply_markup=b.as_markup())

# ── Scraper sub-menu ──────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_scraper")
async def cb_menu_scraper(call: types.CallbackQuery):
    await call.answer()
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="🔍 Scrape by Keyword", callback_data="scraper_search"),
        InlineKeyboardButton(text="👥 My Joined Groups",  callback_data="scraper_groups"),
    )
    b.row(InlineKeyboardButton(text="🚀 Auto-Join Groups", callback_data="scraper_autojoin"))
    b.row(InlineKeyboardButton(text="🏠 Main Menu",        callback_data="menu_main"))
    try: await call.message.edit_text("🔍 <b>Group Scraper</b>", reply_markup=b.as_markup())
    except Exception: await call.message.answer("🔍 <b>Group Scraper</b>", reply_markup=b.as_markup())

# ── Logs sub-menu ─────────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_logs")
async def cb_menu_logs(call: types.CallbackQuery):
    await call.answer()
    from database import logs_col
    logs = await logs_col.find({"account_owner": call.from_user.id}).sort("timestamp", -1).to_list(20)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    if not logs:
        return await call.message.answer("📋 <b>My Logs</b>\n\nNo logs yet.", reply_markup=b.as_markup())
    txt = "📋 <b>Recent Logs (last 20)</b>\n\n"
    for l in logs:
        ts   = l["timestamp"].strftime("%m-%d %H:%M") if "timestamp" in l else "?"
        icon = "✅" if l.get("status") == "success" else "❌"
        txt += f"{icon} <code>{l.get('group', '?')}</code> - {ts}\n"
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

# ── AI Tools sub-menu ─────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_ai")
async def cb_menu_ai(call: types.CallbackQuery):
    await call.answer()
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="✍️ Write Promo", callback_data="ai_write"),
        InlineKeyboardButton(text="🌐 Translate",   callback_data="ai_translate"),
    )
    b.row(
        InlineKeyboardButton(text="🔀 Variations",  callback_data="ai_variation"),
        InlineKeyboardButton(text="📊 Spam Score",  callback_data="ai_score"),
    )
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    try: await call.message.edit_text("🤖 <b>AI Writing Tools</b>", reply_markup=b.as_markup())
    except Exception: await call.message.answer("🤖 <b>AI Writing Tools</b>", reply_markup=b.as_markup())

# ── Import/Export sub-menu ────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_import_export")
async def cb_menu_import_export(call: types.CallbackQuery):
    await call.answer()
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="📤 Export Campaigns", callback_data="camp_export"),
        InlineKeyboardButton(text="📥 Import Campaigns", callback_data="camp_import"),
    )
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    try: await call.message.edit_text("📤 <b>Import / Export</b>", reply_markup=b.as_markup())
    except Exception: await call.message.answer("📤 <b>Import / Export</b>", reply_markup=b.as_markup())

# ── Backup sub-menu ───────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_backup")
async def cb_menu_backup(call: types.CallbackQuery):
    await call.answer()
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="💾 Download Session Backups", callback_data="acc_backup"))
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    try: await call.message.edit_text("💾 <b>Session Backup</b>", reply_markup=b.as_markup())
    except Exception: await call.message.answer("💾 <b>Session Backup</b>", reply_markup=b.as_markup())

# ── Language sub-menu ─────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_language")
async def cb_menu_language(call: types.CallbackQuery):
    await call.answer()
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="🇬🇧 English", callback_data="lang_en"),
        InlineKeyboardButton(text="🇮🇳 हिन्दी",  callback_data="lang_hi"),
    )
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    try: await call.message.edit_text("🌐 <b>Choose Language</b>", reply_markup=b.as_markup())
    except Exception: await call.message.answer("🌐 <b>Choose Language</b>", reply_markup=b.as_markup())

@router.callback_query(F.data.startswith("lang_"))
async def set_lang(call: types.CallbackQuery):
    lang = call.data.split("_")[1]
    await users_col.update_one({"telegram_id": call.from_user.id}, {"$set": {"language": lang}}, upsert=True)
    lbl = "English" if lang == "en" else "हिन्दी"
    await call.answer(f"✅ Language set to {lbl}")

# ── Premium sub-menu ──────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_premium")
async def cb_menu_premium(call: types.CallbackQuery):
    await call.answer()
    import datetime
    user = await users_col.find_one({"telegram_id": call.from_user.id})
    is_premium = user and user.get("is_premium")
    expiry_txt = ""
    if is_premium and user.get("premium_expiry"):
        exp = user["premium_expiry"]
        if isinstance(exp, datetime.datetime):
            rem = (exp - datetime.datetime.utcnow()).days
            expiry_txt = f"\n⏳ Expires in <b>{max(0, rem)}</b> days ({exp.strftime('%Y-%m-%d')})"

    plans       = await get_premium_plans()
    crypto_addr = await get_setting("crypto_address", "Not configured")
    upi_id      = await get_setting("upi_id", "Not configured")

    plans_txt = ""
    for p in plans:
        acc_lbl  = "∞" if p.get("accounts", 0) == 0 else str(p["accounts"])
        camp_lbl = "∞" if p.get("campaigns", 0) == 0 else str(p["campaigns"])
        plans_txt += (
            f"\n💎 <b>{p['name']}</b>\n"
            f"   ⭐ {p['stars']} Stars - {p['days']} days\n"
            f"   📱 {acc_lbl} accounts | 📣 {camp_lbl} campaigns\n"
        )

    txt = (
        f"{'💎 <b>You are Premium!</b>' + expiry_txt if is_premium else '⭐ <b>Upgrade to Premium</b>'}\n\n"
        f"✅ More accounts & campaigns\n"
        f"✅ Coloured buttons on messages\n"
        f"✅ Account name/bio untouched\n"
        f"✅ Priority support\n\n"
        f"<b>Available Plans:</b>{plans_txt}\n"
        f"<b>💳 Other Payment Methods:</b>\n"
        f"• 🪙 Crypto: <code>{crypto_addr}</code>\n"
        f"• 📱 UPI: <code>{upi_id}</code>"
    )
    b = InlineKeyboardBuilder()
    for p in plans:
        b.row(InlineKeyboardButton(
            text=f"⭐ {p['name']} - {p['stars']} Stars ({p['days']}d)",
            callback_data=f"pay_plan_{p['id']}"
        ))
    b.row(
        InlineKeyboardButton(text="💰 Crypto/UPI",    callback_data="pay_manual"),
        InlineKeyboardButton(text="📞 Contact Admin", callback_data="pay_admin_contact"),
    )
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data.startswith("pay_plan_"))
async def cb_pay_plan(call: types.CallbackQuery):
    await call.answer()
    if await get_payment_maintenance():
        await call.message.answer("🚧 <b>Payment system is under maintenance.</b>\n\nPlease try again later.")
        return
    plan_id = call.data.replace("pay_plan_", "")
    plans   = await get_premium_plans()
    plan    = next((p for p in plans if p["id"] == plan_id), None)
    if not plan:
        await call.message.answer("❌ Plan not found."); return
    stars = int(plan["stars"])
    await call.message.answer_invoice(
        title=f"💎 {plan['name']}",
        description=f"{plan['days']} days premium - {plan.get('accounts', 0) or '∞'} accounts, {plan.get('campaigns', 0) or '∞'} campaigns.",
        payload=f"premium_plan_{plan_id}",
        provider_token="",
        currency="XTR",
        prices=[types.LabeledPrice(label=plan["name"], amount=stars)],
    )

@router.message(F.successful_payment)
async def successful_payment(msg: types.Message):
    import datetime
    uid     = msg.from_user.id
    payload = msg.successful_payment.invoice_payload

    days = 30; plan_name = "Premium"
    acc_limit = 0; camp_limit = 0
    if payload.startswith("premium_plan_"):
        plan_id = payload.replace("premium_plan_", "")
        plans   = await get_premium_plans()
        plan    = next((p for p in plans if p["id"] == plan_id), None)
        if plan:
            days       = int(plan.get("days", 30))
            plan_name  = plan.get("name", "Premium")
            acc_limit  = plan.get("accounts", 0)
            camp_limit = plan.get("campaigns", 0)
    else:
        days = await get_setting("premium_days", 30)

    expiry = datetime.datetime.utcnow() + datetime.timedelta(days=days)
    update_fields = {
        "is_premium":     True,
        "premium_expiry": expiry,
        "premium_plan":   plan_name,
    }
    if acc_limit > 0:
        update_fields["premium_account_limit_override"] = acc_limit
    if camp_limit > 0:
        update_fields["premium_campaign_limit_override"] = camp_limit

    await users_col.update_one({"telegram_id": uid}, {"$set": update_fields}, upsert=True)

    acc_txt  = "∞ Unlimited" if acc_limit == 0 else str(acc_limit)
    camp_txt = "∞ Unlimited" if camp_limit == 0 else str(camp_limit)
    await msg.answer(
        f"🎉 <b>Payment successful!</b>\n\n"
        f"💎 <b>{plan_name}</b> activated for <b>{days} days</b>!\n"
        f"⏳ Expires: {expiry.strftime('%Y-%m-%d')}\n\n"
        f"📱 Accounts: {acc_txt}\n"
        f"📣 Campaigns: {camp_txt}\n\n"
        "Your account names & bio are now <b>untouched</b>."
    )

@router.callback_query(F.data == "pay_manual")
async def cb_pay_manual(call: types.CallbackQuery):
    await call.answer()
    if await get_payment_maintenance():
        await call.message.answer(
            "🚧 <b>Payment system is under maintenance.</b>\n\nPlease try again later or contact the admin."
        ); return
    crypto = await get_setting("crypto_address", "Not configured")
    upi    = await get_setting("upi_id", "Not configured")
    stars  = await get_setting("stars_price", 500)
    days   = await get_setting("premium_days", 30)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🔙 Back", callback_data="menu_premium"))
    await call.message.answer(
        f"💰 <b>Manual Payment</b>\n\n"
        f"🪙 <b>Crypto:</b> <code>{crypto}</code>\n"
        f"📱 <b>UPI:</b> <code>{upi}</code>\n\n"
        f"Amount ≈ {stars} Stars ({days} days premium)\n\n"
        "After payment, send screenshot to admin via 📞 Contact Admin.",
        reply_markup=b.as_markup()
    )

@router.callback_query(F.data == "pay_admin_contact")
async def cb_pay_admin_contact(call: types.CallbackQuery):
    await call.answer()
    admin_uname = await get_setting("admin_contact_username", "")
    contact = f"@{admin_uname}" if admin_uname else "the admin"
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🔙 Back", callback_data="menu_premium"))
    await call.message.answer(
        f"📞 <b>Contact Admin for Premium</b>\n\n"
        f"Reach out to {contact}.\n"
        f"Share your ID: <code>{call.from_user.id}</code>",
        reply_markup=b.as_markup()
    )

# ── Help ──────────────────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_help")
async def cb_menu_help(call: types.CallbackQuery):
    await call.answer()
    txt = (
        "❓ <b>Help Guide</b>\n\n"
        "📱 <b>Accounts</b> - Add Telegram accounts via OTP or session string\n"
        "📣 <b>Campaigns</b> - Create promo campaigns (custom message or forward from post link)\n"
        "🎨 <b>Coloured Buttons</b> - Add clickable URL buttons (blue/green/red/orange) to campaigns\n"
        "🔍 <b>Scraper</b> - Find public groups by keyword, auto-join groups\n"
        "🤖 <b>AI Tools</b> - Generate, translate, or score promo messages\n"
        "📤 <b>Import/Export</b> - Backup or restore your campaigns\n"
        "💾 <b>Backup</b> - Download your session files\n"
        "💎 <b>Premium</b> - More slots, pay with Stars/Crypto/UPI\n\n"
        "📌 <b>Free limits</b> set by admin - upgrade Premium for more"
    )
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.message(Command("help"))
async def help_cmd(msg: types.Message):
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    await msg.answer(
        "❓ Use /start and navigate the inline menu.\nAll features are accessible from the main menu.",
        reply_markup=b.as_markup()
    )

# ── Admin panel redirect ──────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_admin")
async def cb_menu_admin(call: types.CallbackQuery):
    if call.from_user.id not in ADMINS:
        await call.answer("🚫 Not authorized.", show_alert=True); return
    await call.answer()
    from handlers.admin_panel import admin_panel_keyboard
    try: await call.message.edit_text("🛠️ <b>Admin Panel</b>", reply_markup=admin_panel_keyboard())
    except Exception: await call.message.answer("🛠️ <b>Admin Panel</b>", reply_markup=admin_panel_keyboard())

# ── Campaign shortcut callbacks ───────────────────────────────────────────────

@router.callback_query(F.data == "camp_new_msg")
async def cb_camp_new_msg(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from handlers.campaign import new_campaign_cmd
    await new_campaign_cmd(call.message, state, uid_override=call.from_user.id)

@router.callback_query(F.data == "camp_from_link")
async def cb_camp_from_link(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from handlers.campaign import new_campaign_from_link
    await new_campaign_from_link(call.message, state, uid_override=call.from_user.id)

@router.callback_query(F.data == "camp_list")
async def cb_camp_list(call: types.CallbackQuery):
    await call.answer()
    from handlers.campaign import my_campaigns_inline
    await my_campaigns_inline(call)

@router.callback_query(F.data == "camp_export")
async def cb_camp_export(call: types.CallbackQuery):
    await call.answer()
    from handlers.import_export import export_campaigns_cmd
    await export_campaigns_cmd(call.message)

@router.callback_query(F.data == "camp_import")
async def cb_camp_import(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from handlers.import_export import import_campaigns_cmd
    await import_campaigns_cmd(call.message, state)

@router.callback_query(F.data == "acc_add_otp")
async def cb_acc_otp(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from handlers.account import start_login
    await start_login(call.message, state, uid_override=call.from_user.id)

@router.callback_query(F.data == "acc_add_session")
async def cb_acc_session(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from handlers.account import add_account_by_session
    await add_account_by_session(call.message, state, uid_override=call.from_user.id)

@router.callback_query(F.data == "acc_list")
async def cb_acc_list(call: types.CallbackQuery):
    await call.answer()
    from handlers.account import show_accounts_inline
    await show_accounts_inline(call)

@router.callback_query(F.data == "acc_remove")
async def cb_acc_remove(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from handlers.account import remove_account_cmd
    await remove_account_cmd(call.message, state, uid_override=call.from_user.id)

@router.callback_query(F.data == "acc_backup")
async def cb_acc_backup(call: types.CallbackQuery):
    await call.answer()
    from handlers.session_backup import backup_sessions_cmd
    await backup_sessions_cmd(call.message, uid_override=call.from_user.id)

@router.callback_query(F.data == "scraper_search")
async def cb_scraper_search(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from handlers.scraper import scrape_groups
    await scrape_groups(call.message, state, uid_override=call.from_user.id)

@router.callback_query(F.data == "scraper_groups")
async def cb_scraper_groups(call: types.CallbackQuery):
    await call.answer()
    from handlers.scraper import list_joined_groups
    await list_joined_groups(call.message, uid_override=call.from_user.id)

@router.callback_query(F.data == "scraper_autojoin")
async def cb_scraper_autojoin(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from handlers.scraper import autojoin_start
    await autojoin_start(call.message, state, uid_override=call.from_user.id)

@router.callback_query(F.data.startswith("ai_"))
async def cb_ai(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from handlers.ai import handle_ai_inline
    await handle_ai_inline(call, state)

def register_user_handlers(dp):
    dp.include_router(router)
