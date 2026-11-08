import logging
import os
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from database import (
    users_col, get_force_join_channels, get_setting, welcome_media_col,
    get_payment_maintenance, get_premium_plans, referrals_col,
)
from config import ADMINS
from utils.styled_buttons import send_styled, SB_ROW
from utils import ui
from utils.ui import show_screen, kb_to_rows

class PromoCodeState(StatesGroup):
    waiting_code = State()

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
        b.row(InlineKeyboardButton(text=f"🔔 Join @{ch}", url=f"https://t.me/{ch}"))
    b.row(InlineKeyboardButton(text="✅ I've Joined - Verify", callback_data="check_joined"))
    return b.as_markup()

def force_join_styled_rows(not_joined: list) -> list:
    # red "Join" buttons (required step) + green verify button
    rows = [[SB_ROW(f"🔔 Join @{ch}", url=f"https://t.me/{ch}", style="danger")] for ch in not_joined]
    rows.append([SB_ROW("✅ I've Joined - Verify", callback_data="check_joined", style="success")])
    return rows

FORCE_JOIN_TEXT = ui.warn(
    "Join to continue",
    "Step 1 of 3 - join our channel(s) below, then tap <b>I've Joined - Verify</b>.\n"
    "Next you'll accept the Terms of Service &amp; Privacy Policy, and then your dashboard opens.")

# ── Bot username auto-fetch ───────────────────────────────────────────────────

async def get_bot_username_auto(bot) -> str:
    from database import get_setting, set_setting
    cached = await get_setting("bot_username", "")
    if cached:
        return cached
    try:
        me = await bot.get_me()
        uname = me.username or ""
        if uname:
            await set_setting("bot_username", uname)
        return uname
    except Exception as e:
        logger.warning(f"Could not fetch bot username: {e}")
        return ""

# ── Terms of Service & Privacy Policy page ────────────────────────────────────
# Shown AFTER the force-join page and BEFORE the splash/dashboard. The user must tap Accept.
# Links, custom text, on/off and "ask everyone again" are managed in Admin ▸ 📜 Terms & Privacy.

TOS_DEFAULT = (
    "<b>📜 Terms of Service &amp; Privacy Policy</b>\n"
    "<i>One last step before your dashboard</i>\n\n"
    "Before you use <b>{brand}</b>, please read our {terms} and {privacy}.\n\n"
    "<blockquote>By tapping <b>Accept</b> you confirm that:\n"
    "• you are responsible for the accounts you link and for the ads you send,\n"
    "• you will not use the bot for spam, scams or anything illegal,\n"
    "• your linked sessions are used only to run your campaigns and auto-replies, and you can remove them any time,\n"
    "• Telegram may limit accounts that break its rules - that risk is yours.</blockquote>\n\n"
    "<i>Tap <b>Accept &amp; Continue</b> to open your dashboard.</i>"
)


def _truthy(v, default=True) -> bool:
    if v is None or v == "":
        return default
    return str(v).strip().lower() not in ("0", "false", "no", "off")


async def tos_version() -> int:
    try:
        return max(1, int(await get_setting("tos_version", 1) or 1))
    except (TypeError, ValueError):
        return 1


async def tos_required(uid: int) -> bool:
    """True when the page is switched on and this user has not accepted the current version."""
    if not _truthy(await get_setting("tos_required", True)):
        return False
    user = await users_col.find_one({"telegram_id": uid}, {"tos_version": 1})
    try:
        accepted = int((user or {}).get("tos_version", 0) or 0)
    except (TypeError, ValueError):
        accepted = 0
    return accepted < await tos_version()


async def build_terms_page() -> tuple[str, list]:
    import html as _h
    terms_url   = (await get_setting("tos_url", "") or "").strip()
    privacy_url = (await get_setting("privacy_url", "") or "").strip()
    text = (await get_setting("tos_text", "") or "").strip() or TOS_DEFAULT

    def link(url, label):
        return f'<a href="{_h.escape(url, quote=True)}">{label}</a>' if url else f"<b>{label}</b>"

    text = (text.replace("{terms}", link(terms_url, "Terms of Service"))
                .replace("{privacy}", link(privacy_url, "Privacy Policy"))
                .replace("{brand}", ui.BRAND))
    rows = [[SB_ROW("✅ Accept & Continue", callback_data="tos_accept", style="success")]]
    links = []
    if terms_url:
        links.append(SB_ROW("📄 Terms of Service", url=terms_url, style="primary"))
    if privacy_url:
        links.append(SB_ROW("🔒 Privacy Policy", url=privacy_url, style="primary"))
    if links:
        rows.append(links)
    rows.append([SB_ROW("❌ Decline", callback_data="tos_decline", style="danger")])
    return text, rows


async def send_terms(msg_or_call, uid=None, bot=None):
    text, rows = await build_terms_page()
    chat_id = (msg_or_call.chat.id if hasattr(msg_or_call, "chat") else msg_or_call.message.chat.id)
    tok = os.getenv("BOT_TOKEN")
    if tok:
        await send_styled(chat_id=chat_id, text=text, rows=rows, bot_token=tok)
        return
    b = InlineKeyboardBuilder()
    for row in rows:
        b.row(*[InlineKeyboardButton(text=x["text"], url=x.get("url"), callback_data=x.get("callback_data"))
                for x in row])
    target = msg_or_call if hasattr(msg_or_call, "answer") else msg_or_call.message
    await target.answer(text, reply_markup=b.as_markup(), disable_web_page_preview=True)


async def continue_after_force_join(msg_or_call, uid, bot):
    """Next page after the force-join check: Terms (if not accepted yet), otherwise the splash."""
    if await tos_required(uid):
        await send_terms(msg_or_call, uid, bot)
    else:
        await _send_splash(msg_or_call, uid, bot)


# ── Pre-Dashboard (splash) page ───────────────────────────────────────────────

SPLASH_DEFAULT = (
    f"<b>👋 Welcome to {ui.BRAND}!</b> <b>The new era of Telegram advertising.</b>\n\n"
    + ui.quote(
        "Unlike ordinary ad bots, we give you <b>full automation</b> - turn multiple accounts "
        "into ad-bots, auto-join groups, run smart campaigns, auto-reply to DMs and track every "
        "send from one dashboard.",
        expandable=True,
    )
    + "\n\n<i>Tap <b>Dashboard</b> below to start your automated advertisement journey.</i>"
)

async def _send_splash(msg_or_call, uid, bot):
    splash_caption = await get_setting(
        "splash_caption",
        SPLASH_DEFAULT
    )
    # translation into the reader's language is done centrally by utils/tg_ui_layer.py
    media_doc = await welcome_media_col.find_one({"type": "splash"})

    updates_url  = await get_setting("splash_updates_url", "")
    support_url  = await get_setting("splash_support_url", "")
    howto_url    = await get_setting("splash_howto_url", "")
    owner_url    = await get_setting("splash_owner_url", "")
    owner_label  = await get_setting("splash_owner_label", "Owner")
    extra1_url   = await get_setting("splash_extra1_url", "")
    extra1_label = await get_setting("splash_extra1_label", "")
    extra2_url   = await get_setting("splash_extra2_url", "")
    extra2_label = await get_setting("splash_extra2_label", "")

    rows = []
    rows.append([SB_ROW("🚀 Dashboard", callback_data="menu_main", style="primary")])
    row2 = []
    if updates_url:
        row2.append(SB_ROW("📢 Updates", url=updates_url, style="success"))
    if support_url:
        row2.append(SB_ROW("🆘 Support", url=support_url, style="success"))
    if row2:
        rows.append(row2)
    if howto_url:
        rows.append([SB_ROW("📖 How to Use", url=howto_url, style="success")])
    if extra1_url and extra1_label:
        rows.append([SB_ROW(extra1_label, url=extra1_url, style="success")])
    if extra2_url and extra2_label:
        rows.append([SB_ROW(extra2_label, url=extra2_url, style="success")])
    if owner_url:
        rows.append([SB_ROW(f"⚡ Powered by {owner_label}", url=owner_url, style="primary")])

    tok = os.getenv("BOT_TOKEN")
    chat_id = (
        msg_or_call.chat.id
        if hasattr(msg_or_call, "chat")
        else msg_or_call.message.chat.id
    )

    fid   = media_doc.get("file_id") if media_doc else None
    mtype = media_doc.get("media_type") if media_doc else None
    cap   = (media_doc.get("caption") if media_doc else None) or splash_caption

    if tok:
        await send_styled(
            chat_id=chat_id, text=cap, rows=rows, bot_token=tok,
            photo_file_id=fid if mtype == "photo" else None,
            video_file_id=fid if mtype == "video" else None,
        )
    else:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="🚀 Dashboard", callback_data="menu_main"))
        if updates_url and support_url:
            b.row(
                InlineKeyboardButton(text="📢 Updates", url=updates_url),
                InlineKeyboardButton(text="🆘 Support", url=support_url),
            )
        elif updates_url:
            b.row(InlineKeyboardButton(text="📢 Updates", url=updates_url))
        elif support_url:
            b.row(InlineKeyboardButton(text="🆘 Support", url=support_url))
        if howto_url:
            b.row(InlineKeyboardButton(text="📖 How to Use", url=howto_url))
        if owner_url:
            b.row(InlineKeyboardButton(text=f"⚡ Powered by {owner_label}", url=owner_url))
        kb = b.as_markup()
        target = msg_or_call if hasattr(msg_or_call, "answer") else msg_or_call.message
        if fid:
            try:
                if mtype == "photo":
                    await target.answer_photo(fid, caption=cap, reply_markup=kb); return
                elif mtype == "video":
                    await target.answer_video(fid, caption=cap, reply_markup=kb); return
            except Exception as e:
                logger.warning(f"Splash media failed: {e}")
        await target.answer(cap, reply_markup=kb)

# ── Main Dashboard ─────────────────────────────────────────────────────────

async def send_main_menu(msg_or_call, uid, bot):
    import datetime
    user       = await users_col.find_one({"telegram_id": uid})
    is_admin   = uid in ADMINS or (user and user.get("is_admin"))
    is_premium = bool(user and user.get("is_premium"))
    media_doc  = await welcome_media_col.find_one({"type": "home"})

    name = ui.esc((user or {}).get("first_name") or "there")
    if is_premium:
        exp = (user or {}).get("premium_expiry")
        left = ""
        if isinstance(exp, datetime.datetime):
            left = f" · <b>{max(0, (exp - datetime.datetime.utcnow()).days)}</b> days left"
        plan_line = ui.kv("Plan", f"💎 <b>Premium</b>{left}")
    else:
        plan_line = ui.kv("Plan", "🆓 <b>Free</b> - upgrade for higher limits")

    default_caption = (
        f"<b>🚀 {ui.BRAND}</b>\n"
        f"<i>Your Telegram advertising control center</i>\n\n"
        f"👋 Welcome back, <b>{name}</b>!\n"
        f"{plan_line}\n\n"
        + ui.quote("Automate promotions across multiple accounts - campaigns, auto-join, "
                   "auto-DM and live analytics.")
        + "\n\n<b>Choose an option below</b>"
    )
    prem_lbl = "💎 Premium (Active)" if is_premium else "⭐ Get Premium"

    from database import is_reseller as _is_reseller
    user_is_reseller = await _is_reseller(uid)

    rows = [
        [SB_ROW("📣 Campaigns",        callback_data="menu_campaigns",  style="primary")],
        [
            SB_ROW("👤 Accounts",      callback_data="menu_accounts",   style="primary"),
            SB_ROW("💬 Auto DM",       callback_data="menu_autodm",     style="primary"),
        ],
        [
            SB_ROW("📊 Analytics",     callback_data="menu_profile",    style="primary"),
            SB_ROW("👥 Referral",      callback_data="menu_referral",   style="primary"),
        ],
        [
            SB_ROW(prem_lbl,           callback_data="menu_premium",    style="success"),
            SB_ROW("🛠️ More Tools",    callback_data="menu_more_tools", style="primary"),
        ],
        [
            SB_ROW("🌐 Language",      callback_data="menu_language",   style="primary"),
            SB_ROW("📟 SOS",           callback_data="menu_sos",        style="primary"),
            SB_ROW("❓ Help",          callback_data="menu_help",       style="primary"),
        ],
    ]
    if user_is_reseller:
        rows.append([SB_ROW("🤝 Reseller Panel", callback_data="menu_reseller", style="success")])
    if is_admin:
        rows.append([SB_ROW("🔐 Admin Panel", callback_data="menu_admin", style="danger")])

    fid   = media_doc.get("file_id") if media_doc else None
    mtype = media_doc.get("media_type") if media_doc else None
    cap   = (media_doc.get("caption") if media_doc else None) or default_caption
    await show_screen(msg_or_call, cap, rows, fid=fid, mtype=mtype)

def back_row(back_cb="menu_main", back_label="🏠 Main Menu"):
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text=back_label, callback_data=back_cb))
    return b.as_markup()

async def _send_sub(call_or_msg, title: str, rows: list):
    """Edit the current message in place (falls back to caption edit / re-send)."""
    await show_screen(call_or_msg, title, rows)

# ── /start ────────────────────────────────────────────────────────────────────

@router.message(Command("start"))
async def start_cmd(msg: types.Message):
    uid      = msg.from_user.id
    ref_code = None

    parts = msg.text.split() if msg.text else []
    if len(parts) > 1 and parts[1].startswith("ref_"):
        ref_code = parts[1][4:]

    user = await users_col.find_one({"telegram_id": uid})
    if not user:
        await users_col.insert_one({
            "telegram_id": uid,
            "username":    msg.from_user.username,
            "first_name":  msg.from_user.first_name,
            "language":    _i18n.lang_from_telegram(getattr(msg.from_user, "language_code", None)),
            "is_admin":    False,
            "is_premium":  False,
        })
        if ref_code:
            from handlers.referral import handle_referral_start
            await handle_referral_start(uid, ref_code, msg.bot)

    # Auto-cache bot username on every start
    await get_bot_username_auto(msg.bot)

    not_joined = await check_force_join(msg.bot, uid)
    if not_joined:
        fj_text = FORCE_JOIN_TEXT
        styled_rows = force_join_styled_rows(not_joined)
        # Issue 3: use "force_join" media type set from admin panel
        media_doc = await welcome_media_col.find_one({"type": "force_join"})
        tok = os.getenv("BOT_TOKEN")
        if tok:
            fid   = media_doc.get("file_id") if media_doc else None
            mtype = (media_doc.get("media_type") if media_doc else None)
            cap   = (media_doc.get("caption") if media_doc else None) or fj_text
            await send_styled(
                chat_id=msg.chat.id, text=cap, rows=styled_rows, bot_token=tok,
                photo_file_id=fid if mtype == "photo" else None,
                video_file_id=fid if mtype == "video" else None,
            )
        else:
            await msg.answer(fj_text, reply_markup=force_join_keyboard(not_joined))
        return

    await continue_after_force_join(msg, uid, msg.bot)


@router.callback_query(F.data == "check_joined")
async def cb_check_joined(call: types.CallbackQuery):
    uid = call.from_user.id
    not_joined = await check_force_join(call.bot, uid)
    if not_joined:
        await call.answer("⚠️ Please join all required channels first!", show_alert=True)
        try:
            await call.message.edit_reply_markup(reply_markup=force_join_keyboard(not_joined))
        except Exception:
            pass
        return
    await call.answer("✅ Verified - welcome aboard!")
    # Item 10: Trigger referral verification now that user joined all channels
    from handlers.referral import verify_referral_on_join
    await verify_referral_on_join(uid, call.bot)
    try:
        await call.message.delete()
    except Exception:
        pass
    await continue_after_force_join(call, uid, call.bot)


@router.callback_query(F.data == "tos_accept")
async def cb_tos_accept(call: types.CallbackQuery):
    import datetime
    uid = call.from_user.id
    await users_col.update_one(
        {"telegram_id": uid},
        {"$set": {"tos_version": await tos_version(), "tos_accepted_at": datetime.datetime.utcnow()}},
        upsert=True,
    )
    await call.answer("✅ Thanks - terms accepted!")
    try:
        await call.message.delete()
    except Exception:
        pass
    await _send_splash(call, uid, call.bot)          # next page: the Dashboard button


@router.callback_query(F.data == "tos_decline")
async def cb_tos_decline(call: types.CallbackQuery):
    await call.answer("You need to accept the Terms of Service and Privacy Policy to use this bot.", show_alert=True)


@router.callback_query(F.data == "menu_main")
async def cb_menu_main(call: types.CallbackQuery):
    await call.answer()
    if await tos_required(call.from_user.id):          # e.g. an old Dashboard button from before the terms existed
        try:
            await call.message.delete()
        except Exception:
            pass
        return await send_terms(call, call.from_user.id, call.bot)
    await send_main_menu(call, call.from_user.id, call.bot)


# ── More Tools sub-menu ───────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_more_tools")
async def cb_menu_more_tools(call: types.CallbackQuery):
    await call.answer()
    rows = [
        [SB_ROW("🔍 Scraper",          callback_data="menu_scraper",       style="success")],
        [SB_ROW("📋 My Logs",           callback_data="menu_logs",          style="success")],
        [SB_ROW("🤖 AI Tools",          callback_data="menu_ai",            style="success")],
        [SB_ROW("📦 Import/Export",     callback_data="menu_import_export", style="success")],
        [SB_ROW("💾 Backup",            callback_data="menu_backup",        style="success")],
        [SB_ROW("🔄 Refresh OTP",       callback_data="acc_refresh_otp",    style="success")],
        [SB_ROW("🏠 Main Menu",         callback_data="menu_main",          style="primary")],
    ]
    await _send_sub(call, ui.screen("🛠️", "More Tools", "Extra power for your campaigns",
        ui.quote("Scrape groups, read logs, write promos with AI, move campaigns between accounts and back up your sessions.")), rows)


# ── Sub-menus (GREEN) ─────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_accounts")
async def cb_menu_accounts(call: types.CallbackQuery):
    await call.answer()
    rows = [
        [
            SB_ROW("📱 Add via OTP",    callback_data="acc_add_otp",     style="success"),
            SB_ROW("🔑 Add via Session",callback_data="acc_add_session", style="success"),
        ],
        [
            SB_ROW("📋 My Accounts",    callback_data="acc_list",        style="success"),
            SB_ROW("🗑️ Remove Account", callback_data="acc_remove",      style="danger"),
        ],
        [SB_ROW("🏠 Main Menu",         callback_data="menu_main",       style="primary")],
    ]
    await _send_sub(call, ui.screen("👤", "Account Management", "Connect and control your Telegram accounts",
        ui.quote("Add accounts with an <b>OTP</b> or a <b>session string</b>. Every account can send campaigns, auto-join groups and auto-reply to DMs.")), rows)


@router.callback_query(F.data == "menu_campaigns")
async def cb_menu_campaigns(call: types.CallbackQuery):
    await call.answer()
    rows = [
        [
            SB_ROW("✉️ New Message Campaign", callback_data="camp_new_msg",   style="success"),
            SB_ROW("🔗 Forward Post",          callback_data="camp_from_link",style="success"),
        ],
        [SB_ROW("🎲 Multi-Message Campaign (up to 10)", callback_data="camp_multi", style="success")],
        [SB_ROW("📋 My Campaigns",             callback_data="camp_list",     style="success")],
        [SB_ROW("🏠 Main Menu",                callback_data="menu_main",     style="primary")],
    ]
    await _send_sub(call, ui.screen("📣", "Campaign Management", "Create, schedule and track promotions",
        ui.quote("Send one message, rotate up to <b>10 messages</b>, or forward an existing post - all to your selected groups.")), rows)


@router.callback_query(F.data == "menu_scraper")
async def cb_menu_scraper(call: types.CallbackQuery):
    await call.answer()
    rows = [
        [
            SB_ROW("🔍 Search Groups",  callback_data="scraper_search",  style="success"),
            SB_ROW("📋 Joined Groups",  callback_data="scraper_groups",  style="success"),
        ],
        [SB_ROW("🤝 Auto-Join Groups",  callback_data="scraper_autojoin",style="success")],
        [SB_ROW("◀️ More Tools",        callback_data="menu_more_tools", style="primary")],
        [SB_ROW("🏠 Main Menu",         callback_data="menu_main",       style="primary")],
    ]
    await _send_sub(call, ui.screen("🔍", "Group Scraper", "Find and join groups to promote in",
        ui.quote("Search public groups by keyword, view the groups your accounts already joined or let <b>Auto-Join</b> do the work.")), rows)


@router.callback_query(F.data == "menu_logs")
async def cb_menu_logs(call: types.CallbackQuery):
    await call.answer()
    from database import logs_col
    logs = await logs_col.find({"account_owner": call.from_user.id}).sort("timestamp", -1).to_list(20)

    if not logs:
        txt = ui.screen("📋", "My Logs", "Your recent sends", ui.quote("No logs yet - they appear here after your first campaign runs."))
    else:
        txt = ui.header("📋", "Recent Logs", "Last 20 sends") + "\n\n"
        for l in logs:
            ts   = l["timestamp"].strftime("%m-%d %H:%M") if "timestamp" in l else "?"
            icon = "✅" if l.get("status") == "success" else "❌"
            txt += f"{icon} <b>@{l.get('group','?')}</b> · <code>{ts}</code>\n"

    rows = [
        [SB_ROW("◀️ More Tools", callback_data="menu_more_tools", style="primary")],
        [SB_ROW("🏠 Main Menu",  callback_data="menu_main",       style="primary")],
    ]
    await _send_sub(call, txt, rows)


@router.callback_query(F.data == "menu_ai")
async def cb_menu_ai(call: types.CallbackQuery):
    await call.answer()
    rows = [
        [
            SB_ROW("✍️ Write Promo",  callback_data="ai_write",     style="success"),
            SB_ROW("🌍 Translate",    callback_data="ai_translate",  style="success"),
        ],
        [
            SB_ROW("♻️ Variations",   callback_data="ai_variation",  style="success"),
            SB_ROW("📊 Spam Score",   callback_data="ai_score",      style="success"),
        ],
        [SB_ROW("◀️ More Tools",      callback_data="menu_more_tools",style="primary")],
        [SB_ROW("🏠 Main Menu",       callback_data="menu_main",      style="primary")],
    ]
    await _send_sub(call, ui.screen("🤖", "AI Writing Tools", "Better messages in seconds",
        ui.quote("Write a promo from scratch, translate it, create variations or check its spam score before you send.")), rows)


@router.callback_query(F.data == "menu_import_export")
async def cb_menu_import_export(call: types.CallbackQuery):
    await call.answer()
    rows = [
        [
            SB_ROW("📤 Export Campaigns", callback_data="camp_export", style="success"),
            SB_ROW("📥 Import Campaigns", callback_data="camp_import", style="success"),
        ],
        [SB_ROW("◀️ More Tools", callback_data="menu_more_tools", style="primary")],
        [SB_ROW("🏠 Main Menu",  callback_data="menu_main",       style="primary")],
    ]
    await _send_sub(call, ui.screen("📦", "Import / Export", "Move your campaigns anywhere",
        ui.quote("Export your campaigns to a file and import them back later - imported campaigns arrive <b>stopped</b> so nothing starts by surprise.")), rows)


@router.callback_query(F.data == "menu_backup")
async def cb_menu_backup(call: types.CallbackQuery):
    await call.answer()
    rows = [
        [SB_ROW("💾 Download Session Backups", callback_data="acc_backup",      style="success")],
        [SB_ROW("◀️ More Tools",               callback_data="menu_more_tools", style="primary")],
        [SB_ROW("🏠 Main Menu",                callback_data="menu_main",       style="primary")],
    ]
    await _send_sub(call, ui.screen("💾", "Session Backup", "Keep your accounts safe",
        ui.quote("Download your account sessions. Store the file privately - it gives full access to the account.")), rows)


# Languages come from the translation engine (services/i18n.py): every text, button and menu of the
# bot is translated for the reader automatically by the outgoing UI layer (utils/tg_ui_layer.py).
from services import i18n as _i18n


@router.callback_query(F.data == "menu_language")
async def cb_menu_language(call: types.CallbackQuery):
    await call.answer()
    current = await _i18n.get_user_lang(call.from_user.id)
    rows, row = [], []
    for code, label in _i18n.LANG_LABELS.items():
        mark = "✅ " if code == current else ""
        row.append(SB_ROW(f"{mark}{label}", callback_data=f"lang_{code}", style="success" if code == current else "primary"))
        if len(row) == 2:
            rows.append(row); row = []
    if row:
        rows.append(row)
    rows.append([SB_ROW("🏠 Main Menu", callback_data="menu_main")])
    await show_screen(call, ui.screen("🌐", "Choose your language", "Pick how the bot talks to you",
        ui.quote("Every message, button and menu is shown in your language. Your choice is saved.")), rows)


@router.callback_query(F.data.startswith("lang_"))
async def set_lang(call: types.CallbackQuery):
    lang = call.data.split("_", 1)[1]
    if lang not in _i18n.LANGUAGES:
        await call.answer("Unknown language.", show_alert=True); return
    if not await _i18n.set_user_lang(call.from_user.id, lang):
        await call.answer("⚠️ Could not save the language, please try again.", show_alert=True); return
    await call.answer(f"✅ {_i18n.LANG_LABELS[lang]}")
    await send_main_menu(call, call.from_user.id, call.bot)      # re-draw the dashboard in the new language


@router.callback_query(F.data == "menu_referral")
async def cb_menu_referral(call: types.CallbackQuery):
    await call.answer()
    from handlers.referral import build_referral_page
    txt, rows = await build_referral_page(call.from_user.id, call.bot)
    await _send_sub(call, txt, rows)


# ── Premium ───────────────────────────────────────────────────────────────────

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
            expiry_txt = f"\nExpires in <b>{max(0,rem)}</b> days ({exp.strftime('%Y-%m-%d')})"

    plans       = await get_premium_plans()
    crypto_addr = await get_setting("crypto_address", "Not configured")
    upi_id      = await get_setting("upi_id", "Not configured")

    plan_blocks = []
    for p in plans:
        acc_lbl  = "Unlimited" if p.get("accounts",  0) == 0 else str(p["accounts"])
        camp_lbl = "Unlimited" if p.get("campaigns", 0) == 0 else str(p["campaigns"])
        desc = p.get("description", "")
        block = f"<b>⭐ {ui.esc(p['name'])}</b>\n"
        if desc:
            block += f"<i>{desc}</i>\n"
        block += (
            f"▸ Accounts: <b>{acc_lbl}</b> · Campaigns: <b>{camp_lbl}</b>\n"
            f"▸ <b>{p['stars']}</b> ⭐ Stars · <b>₹{p.get('inr',0)}</b> · <b>${p.get('usd',0)}</b> · <b>{p['days']}</b> days"
        )
        plan_blocks.append(ui.quote(block))
    plans_txt = "\n".join(plan_blocks) if plan_blocks else ui.subtitle("No plans configured yet.")

    if is_premium:
        head = ui.header("💎", "You are Premium!", "Thank you for supporting us") + (f"\n{expiry_txt.strip()}" if expiry_txt else "")
    else:
        head = ui.header("⭐", "Upgrade to Premium", "More accounts, more campaigns, more power")
    txt = (
        f"{head}\n\n"
        f"{plans_txt}\n\n"
        f"{ui.DIV}\n"
        f"🪙 <b>Crypto:</b> <code>{crypto_addr}</code>\n"
        f"💳 <b>UPI:</b> <code>{upi_id}</code>"
    )

    # Check for active promo code (reseller discount)
    active_promo = await get_setting(f"active_promo_{call.from_user.id}", None)
    promo_txt = ""
    discount_pct = 0
    if active_promo:
        from database import resellers_col
        res_doc = await resellers_col.find_one({"uid": int(active_promo)})
        if res_doc:
            discount_pct = res_doc.get("discount_pct", 0)
            promo_txt = f"\n\n✅ <b>Promo code active</b> - <b>{discount_pct}%</b> discount applied!"

    b = InlineKeyboardBuilder()
    # Promo code entry button
    b.row(InlineKeyboardButton(text="🏷️ Enter Promo Code", callback_data="pay_enter_promo"))
    if active_promo:
        b.row(InlineKeyboardButton(text="❌ Remove Promo Code", callback_data="pay_clear_promo"))
    for p in plans:
        stars_price = int(p["stars"] * (1 - discount_pct / 100)) if discount_pct else p["stars"]
        inr_price   = round(p.get("inr", 0) * (1 - discount_pct / 100), 2) if discount_pct else p.get("inr", 0)
        usd_price   = round(p.get("usd", 0) * (1 - discount_pct / 100), 4) if discount_pct else p.get("usd", 0)
        b.row(InlineKeyboardButton(
            text=f"⭐ {p['name']} — {stars_price} Stars",
            callback_data=f"pay_plan_{p['id']}"
        ))
        if p.get("inr") and upi_id and upi_id != "Not configured":
            b.row(InlineKeyboardButton(
                text=f"💳 {p['name']} — ₹{inr_price} UPI",
                callback_data=f"pay_upi_{p['id']}"
            ))
        if p.get("usd") and crypto_addr and crypto_addr != "Not configured":
            b.row(InlineKeyboardButton(
                text=f"🪙 {p['name']} — ${usd_price} Crypto",
                callback_data=f"pay_crypto_{p['id']}"
            ))
    b.row(
        InlineKeyboardButton(text="🪙 Crypto/Manual",  callback_data="pay_manual"),
        InlineKeyboardButton(text="📩 Contact Admin",  callback_data="pay_admin_contact"),
    )
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    kb = b.as_markup()

    await show_screen(call, txt + promo_txt, kb_to_rows(kb))


@router.callback_query(F.data.startswith("pay_plan_"))
async def cb_pay_plan(call: types.CallbackQuery):
    await call.answer()
    if await get_payment_maintenance("stars"):
        await call.message.answer("⚠️ Stars payment is under maintenance. Try later."); return
    plan_id = call.data.replace("pay_plan_", "")
    plans   = await get_premium_plans()
    plan    = next((p for p in plans if p["id"] == plan_id), None)
    if not plan:
        await call.message.answer("Plan not found."); return
    uid = call.from_user.id
    # Apply promo discount if any
    active_promo = await get_setting(f"active_promo_{uid}", None)
    discount_pct = 0
    if active_promo:
        from database import resellers_col
        res_doc = await resellers_col.find_one({"uid": int(active_promo)})
        if res_doc:
            discount_pct = res_doc.get("discount_pct", 0)
    stars_price = max(1, int(plan["stars"] * (1 - discount_pct / 100)))
    payload = f"premium_plan_{plan_id}"
    if active_promo:
        payload += f"_promo_{active_promo}"
    await call.message.answer_invoice(
        title=f"{plan['name']}",
        description=plan.get("description", f"{plan['days']} days premium."),
        payload=payload,
        provider_token="",
        currency="XTR",
        prices=[types.LabeledPrice(label=plan["name"], amount=stars_price)],
    )


@router.callback_query(F.data.startswith("pay_upi_"))
async def cb_pay_upi(call: types.CallbackQuery):
    await call.answer()
    if await get_payment_maintenance("upi"):
        await call.message.answer("⚠️ UPI payments are under maintenance. Try later."); return
    uid     = call.from_user.id
    plan_id = call.data.replace("pay_upi_", "")
    plans   = await get_premium_plans()
    plan    = next((p for p in plans if p["id"] == plan_id), None)
    if not plan:
        await call.message.answer("Plan not found."); return
    upi_id = await get_setting("upi_id", "")
    inr    = plan.get("inr", 0)
    # Apply promo discount
    active_promo = await get_setting(f"active_promo_{uid}", None)
    discount_pct = 0; promo_note = ""
    if active_promo:
        from database import resellers_col
        res_doc = await resellers_col.find_one({"uid": int(active_promo)})
        if res_doc:
            discount_pct = res_doc.get("discount_pct", 0)
            inr = round(inr * (1 - discount_pct / 100), 2)
            promo_note = f"\n🏷️ Promo discount {discount_pct}% applied!"
    tn = f"Prem_{plan_id}_{uid}" + (f"_promo_{active_promo}" if active_promo else "")
    upi_link = f"upi://pay?pa={upi_id}&pn=PromoBot&am={inr}&cu=INR&tn={tn}"
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text=f"💳 Pay ₹{inr} via UPI", url=upi_link))
    b.row(InlineKeyboardButton(text="✅ I Paid — Contact Admin", callback_data="pay_admin_contact"))
    b.row(InlineKeyboardButton(text="◀️ Back", callback_data="menu_premium"))
    await call.message.answer(
        f"<b>💳 UPI Payment</b>\n\nPlan: <b>{plan['name']}</b>\n"
        f"Amount: <b>₹{inr}</b>{promo_note}\nUPI ID: <code>{upi_id}</code>\n"
        f"Your ID: <code>{uid}</code>\n\n"
        f"Tap the button to pay or send manually.\nAfter paying tap <b>I Paid</b> and share screenshot.",
        reply_markup=b.as_markup()
    )


@router.callback_query(F.data.startswith("pay_crypto_"))
async def cb_pay_crypto(call: types.CallbackQuery):
    await call.answer()
    if await get_payment_maintenance("crypto"):
        await call.message.answer("⚠️ Crypto payments are under maintenance. Try later."); return
    uid     = call.from_user.id
    plan_id = call.data.replace("pay_crypto_", "")
    plans   = await get_premium_plans()
    plan    = next((p for p in plans if p["id"] == plan_id), None)
    if not plan:
        await call.message.answer("Plan not found."); return
    crypto = await get_setting("crypto_address", "")
    usd    = plan.get("usd", 0)
    # Apply promo discount
    active_promo = await get_setting(f"active_promo_{uid}", None)
    discount_pct = 0; promo_note = ""
    if active_promo:
        from database import resellers_col
        res_doc = await resellers_col.find_one({"uid": int(active_promo)})
        if res_doc:
            discount_pct = res_doc.get("discount_pct", 0)
            usd = round(usd * (1 - discount_pct / 100), 4)
            promo_note = f"\n🏷️ Promo discount {discount_pct}% applied!"
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="✅ I Paid — Contact Admin", callback_data="pay_admin_contact"))
    b.row(InlineKeyboardButton(text="◀️ Back", callback_data="menu_premium"))
    await call.message.answer(
        f"<b>🪙 Crypto Payment</b>\n\nPlan: <b>{plan['name']}</b>\n"
        f"Amount: <b>${usd}</b>{promo_note}\nAddress: <code>{crypto}</code>\n"
        f"Your ID: <code>{uid}</code>\n\nSend exact amount and contact admin with TxID.",
        reply_markup=b.as_markup()
    )



@router.callback_query(F.data == "pay_enter_promo")
async def cb_pay_enter_promo(call: types.CallbackQuery, state: FSMContext):
    """Item 12: Ask user for reseller promo code before payment."""
    await call.answer()
    await state.set_state(PromoCodeState.waiting_code)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⏭️ Skip", callback_data="pay_promo_skip"))
    try:
        await call.message.edit_text(
            "🏷️ <b>Enter Promo Code</b>\n\n"
            "Send a reseller promo code to get a discount.\n"
            "The promo code is the reseller's Telegram user ID.\n\n"
            "<i>Tap Skip if you don't have one.</i>",
            reply_markup=b.as_markup()
        )
    except Exception:
        await call.message.answer(
            "🏷️ <b>Enter Promo Code</b>\n\nSend the code or tap Skip:",
            reply_markup=b.as_markup()
        )

@router.callback_query(F.data == "pay_promo_skip")
async def cb_pay_promo_skip(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    await cb_menu_premium(call)

@router.callback_query(F.data == "pay_clear_promo")
async def cb_pay_clear_promo(call: types.CallbackQuery):
    await call.answer("✅ Promo code removed.")
    uid = call.from_user.id
    from database import set_setting
    await set_setting(f"active_promo_{uid}", None)
    await cb_menu_premium(call)

@router.message(PromoCodeState.waiting_code)
async def step_promo_code(msg: types.Message, state: FSMContext):
    """Validate promo code (must be a valid reseller UID)."""
    uid  = msg.from_user.id
    code = msg.text.strip()
    try:
        reseller_uid = int(code)
    except ValueError:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="⏭️ Skip", callback_data="pay_promo_skip"))
        await msg.answer("❌ Invalid code. Must be a numeric reseller ID. Try again or skip:", reply_markup=b.as_markup())
        return
    if reseller_uid == uid:
        await msg.answer("❌ You cannot use your own promo code.")
        await state.clear(); return
    from database import resellers_col
    res_doc = await resellers_col.find_one({"uid": reseller_uid})
    if not res_doc:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="⏭️ Skip", callback_data="pay_promo_skip"))
        await msg.answer("❌ Invalid promo code — reseller not found. Try again or skip:", reply_markup=b.as_markup())
        return
    # Valid — save active promo for this user
    disc = res_doc.get("discount_pct", 0)
    from database import set_setting
    await set_setting(f"active_promo_{uid}", str(reseller_uid))
    await state.clear()
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="◀️ Back to Premium", callback_data="menu_premium"))
    await msg.answer(
        f"✅ <b>Promo Code Applied!</b>\n\n"
        f"You get <b>{disc}% discount</b> on all plans.\n"
        f"Tap Back to see your discounted prices.",
        reply_markup=b.as_markup()
    )

def _plan_extras_text(plan: dict) -> str:
    """Human-readable list of the extra plan variables."""
    yn = lambda v: "✅" if v else "❌"
    z  = lambda v: "∞" if not v else str(v)
    return (
        f"\nGroups/campaign: {z(plan.get('max_groups'))} | Msgs/multi-campaign: {plan.get('max_messages', 10)}"
        f"\nAuto-joins/day: {z(plan.get('autojoin_daily'))} | Min delay: {plan.get('min_delay', 0)}s"
        f"\nAuto DM {yn(plan.get('auto_dm', True))} | Auto-reply {yn(plan.get('auto_reply', True))} | "
        f"Forward post {yn(plan.get('forward_post', True))}"
    )


@router.message(F.successful_payment)
async def successful_payment(msg: types.Message):
    import datetime
    uid     = msg.from_user.id
    payload = msg.successful_payment.invoice_payload
    days = 30; plan_name = "Premium"; plan_id = None
    acc_limit = 0; camp_limit = 0; promo_reseller = None; plan = None

    # Parse payload: "premium_plan_XXXX" or "premium_plan_XXXX_promo_YYYY"
    if payload.startswith("premium_plan_"):
        rest = payload.replace("premium_plan_", "")
        if "_promo_" in rest:
            parts = rest.split("_promo_")
            plan_id = parts[0]
            promo_reseller = int(parts[1])
        else:
            plan_id = rest
        plans = await get_premium_plans()
        plan  = next((p for p in plans if p["id"] == plan_id), None)
        if plan:
            days = int(plan.get("days", 30)); plan_name = plan.get("name", "Premium")
            acc_limit = plan.get("accounts", 0); camp_limit = plan.get("campaigns", 0)
    else:
        days = await get_setting("premium_days", 30)

    expiry = datetime.datetime.utcnow() + datetime.timedelta(days=days)
    from database import apply_plan_to_user
    await apply_plan_to_user(uid, plan or {}, expiry, plan_name)

    # Item 12: Credit reseller commission on Stars payment
    if promo_reseller:
        from database import resellers_col, add_reseller_earnings
        res_doc = await resellers_col.find_one({"uid": promo_reseller})
        if res_doc:
            comm_pct   = res_doc.get("commission_pct", 0)
            stars_paid = msg.successful_payment.total_amount
            commission = round(stars_paid * comm_pct / 100)
            await add_reseller_earnings(promo_reseller, commission, "stars")
        # Clear the promo code after use
        from database import set_setting
        await set_setting(f"active_promo_{uid}", None)

    acc_txt  = "Unlimited" if acc_limit  == 0 else str(acc_limit)
    camp_txt = "Unlimited" if camp_limit == 0 else str(camp_limit)
    await msg.answer(
        f"✅ <b>Payment Successful!</b>\n\n💎 <b>{plan_name}</b> activated for <b>{days} days</b>!\n"
        f"Expires: {expiry.strftime('%Y-%m-%d')}\n\nAccounts: {acc_txt} | Campaigns: {camp_txt}"
        + (_plan_extras_text(plan) if plan else "")
    )


@router.callback_query(F.data == "pay_manual")
async def cb_pay_manual(call: types.CallbackQuery):
    await call.answer()
    if await get_payment_maintenance("manual"):
        await call.message.answer("⚠️ Manual payments are currently unavailable. Try another method."); return
    crypto = await get_setting("crypto_address", "Not configured")
    upi    = await get_setting("upi_id", "Not configured")
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="◀️ Back", callback_data="menu_premium"))
    await call.message.answer(
        f"<b>💰 Manual Payment</b>\n\n🪙 Crypto: <code>{crypto}</code>\n💳 UPI: <code>{upi}</code>\n\n"
        f"After payment, contact admin with screenshot and your ID: <code>{call.from_user.id}</code>",
        reply_markup=b.as_markup()
    )


@router.callback_query(F.data == "pay_admin_contact")
async def cb_pay_admin_contact(call: types.CallbackQuery):
    await call.answer()
    admin_uname = await get_setting("admin_contact_username", "")
    contact = f"@{admin_uname}" if admin_uname else "the admin"
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="◀️ Back", callback_data="menu_premium"))
    await call.message.answer(
        f"📩 <b>Contact Admin</b>\n\nReach out to {contact}.\nYour ID: <code>{call.from_user.id}</code>",
        reply_markup=b.as_markup()
    )


# ── Help ──────────────────────────────────────────────────────────────────────

@router.callback_query(F.data == "menu_help")
async def cb_menu_help(call: types.CallbackQuery):
    await call.answer()
    txt = (
        ui.header("❓", "Help Guide", f"Everything {ui.BRAND} can do") + "\n\n"
        + ui.quote(
            "<b>👤 Accounts</b> - add Telegram accounts via OTP or session\n"
            "<b>📣 Campaigns</b> - create, rotate and manage promotions\n"
            "<b>💬 Auto DM</b> - auto-reply to the first message of a new chat, or to every message\n"
            "<b>📊 Analytics</b> - live stats, health check and limits\n"
            "<b>👥 Referral</b> - invite friends, earn free premium\n"
            "<b>💎 Premium</b> - Stars / UPI / Crypto, higher limits"
        ) + "\n\n"
        + ui.section("🛠️ More Tools", ui.bullets([
            "🔍 <b>Scraper</b> - find public groups by keyword",
            "📋 <b>Logs</b> - view your send history",
            "🤖 <b>AI Tools</b> - write, translate or score messages",
            "📦 <b>Import/Export</b> - back up and restore campaigns",
            "💾 <b>Backup</b> - download session files",
        ], icon="▸")) + "\n\n"
        + ui.subtitle("Free limits are set by the admin - upgrade for more.")
    )
    rows = [[SB_ROW("🏠 Main Menu", callback_data="menu_main", style="primary")]]
    await _send_sub(call, txt, rows)


@router.message(Command("help"))
async def help_cmd(msg: types.Message):
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    await msg.answer("Use /start and navigate the menu.", reply_markup=b.as_markup())


@router.callback_query(F.data == "menu_admin")
async def cb_menu_admin(call: types.CallbackQuery):
    if call.from_user.id not in ADMINS:
        await call.answer("Not authorized.", show_alert=True); return
    await call.answer()
    from handlers.admin_panel import admin_panel_keyboard
    try:
        await call.message.edit_text("🔐 <b>Admin Panel</b>", reply_markup=admin_panel_keyboard())
    except Exception:
        await call.message.answer("🔐 <b>Admin Panel</b>", reply_markup=admin_panel_keyboard())


# ── Campaign / Account shortcut callbacks ─────────────────────────────────────

@router.callback_query(F.data == "camp_new_msg")
async def cb_camp_new_msg(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    uid = call.from_user.id
    from services.accounts import get_user_accounts
    accounts = await get_user_accounts(uid)
    if not accounts:
        rows = [
            [SB_ROW("👤 Add Account", callback_data="menu_accounts", style="success")],
            [SB_ROW("🏠 Main Menu",   callback_data="menu_main",     style="primary")],
        ]
        await _send_sub(call,
            "❌ <b>No accounts linked!</b>\n\nYou need to add a Telegram account first before creating a campaign.",
            rows)
        return
    from handlers.campaign import new_campaign_cmd
    await new_campaign_cmd(call.message, state, uid_override=uid)


@router.callback_query(F.data == "camp_from_link")
async def cb_camp_from_link(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    uid = call.from_user.id
    from services.accounts import get_user_accounts
    accounts = await get_user_accounts(uid)
    if not accounts:
        rows = [
            [SB_ROW("👤 Add Account", callback_data="menu_accounts", style="success")],
            [SB_ROW("🏠 Main Menu",   callback_data="menu_main",     style="primary")],
        ]
        await _send_sub(call,
            "❌ <b>No accounts linked!</b>\n\nYou need to add a Telegram account first before creating a campaign.",
            rows)
        return
    from handlers.campaign import new_campaign_from_link
    await new_campaign_from_link(call.message, state, uid_override=uid)


@router.callback_query(F.data == "camp_list")
async def cb_camp_list(call: types.CallbackQuery):
    await call.answer()
    from handlers.campaign import my_campaigns_inline
    await my_campaigns_inline(call)


@router.callback_query(F.data == "camp_export")
async def cb_camp_export(call: types.CallbackQuery):
    await call.answer()
    from handlers.import_export import export_campaigns_cmd
    await export_campaigns_cmd(call.message, uid_override=call.from_user.id)


@router.callback_query(F.data == "camp_import")
async def cb_camp_import(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from handlers.import_export import import_campaigns_cmd
    await import_campaigns_cmd(call.message, state, uid_override=call.from_user.id)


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
