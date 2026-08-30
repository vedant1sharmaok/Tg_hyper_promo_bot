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
        b.row(InlineKeyboardButton(text=f"Join @{ch}", url=f"https://t.me/{ch}"))
    b.row(InlineKeyboardButton(text="✅ Joined — Check Again", callback_data="check_joined"))
    return b.as_markup()

def force_join_styled_rows(not_joined: list) -> list:
    rows = [[SB_ROW(f"🔔 Join @{ch}", url=f"https://t.me/{ch}", style="success")] for ch in not_joined]
    rows.append([{"text": "✅ I Joined — Check Again", "callback_data": "check_joined", "style": "primary"}])
    return rows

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

# ── Pre-Dashboard (splash) page ───────────────────────────────────────────────

async def _send_splash(msg_or_call, uid, bot):
    splash_caption = await get_setting(
        "splash_caption",
        "👋 <b>Welcome!</b>\n\nTap <b>Dashboard</b> to get started."
    )
    # Item 7: translate splash caption to user's language preference
    try:
        user_doc = await users_col.find_one({"telegram_id": uid}, {"language": 1})
        user_lang = (user_doc or {}).get("language", "en")
        if user_lang and user_lang != "en":
            splash_caption = await auto_translate(splash_caption, user_lang)
    except Exception:
        pass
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
    rows.append([SB_ROW("🏠 Dashboard", callback_data="menu_main", style="primary")])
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
        b.row(InlineKeyboardButton(text="🏠 Dashboard", callback_data="menu_main"))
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
    user       = await users_col.find_one({"telegram_id": uid})
    is_admin   = uid in ADMINS or (user and user.get("is_admin"))
    is_premium = bool(user and user.get("is_premium"))
    media_doc  = await welcome_media_col.find_one({"type": "home"})

    default_caption = (
        f"{'💎 Premium Member — Welcome back!\n\n' if is_premium else ''}"
        "🤖 <b>TG Hyper Promo Bot</b>\n\n"
        "Automate Telegram promotions with multiple accounts.\n\n"
        "Choose an option below:"
    )
    prem_lbl = "💎 Premium (Active)" if is_premium else "⭐ Get Premium"

    from database import is_reseller as _is_reseller
    user_is_reseller = await _is_reseller(uid)

    rows = [
        [
            SB_ROW("👤 Accounts",    callback_data="menu_accounts",   style="primary"),
            SB_ROW("📣 Campaigns",   callback_data="menu_campaigns",  style="primary"),
        ],
        [
            SB_ROW(prem_lbl,         callback_data="menu_premium",    style="primary"),
            SB_ROW("👥 Referral",    callback_data="menu_referral",   style="primary"),
        ],
        [
            SB_ROW("🌐 Language",    callback_data="menu_language",   style="primary"),
            SB_ROW("🛠️ More Tools",  callback_data="menu_more_tools", style="primary"),
        ],
        [
            SB_ROW("📊 My Profile",  callback_data="menu_profile",    style="primary"),
            SB_ROW("📟 SOS",         callback_data="menu_sos",        style="primary"),
        ],
        [SB_ROW("❓ Help",           callback_data="menu_help",       style="primary")],
    ]
    if user_is_reseller:
        rows.append([SB_ROW("🤝 Reseller Panel", callback_data="menu_reseller", style="success")])
    if is_admin:
        rows.append([SB_ROW("🔐 Admin Panel", callback_data="menu_admin", style="danger")])

    tok = os.getenv("BOT_TOKEN")
    chat_id = (
        msg_or_call.chat.id
        if hasattr(msg_or_call, "chat")
        else msg_or_call.message.chat.id
    )
    fid   = media_doc.get("file_id") if media_doc else None
    mtype = media_doc.get("media_type") if media_doc else None
    cap   = (media_doc.get("caption") if media_doc else None) or default_caption

    # Determine if this is from a callback (edit) or fresh message (send)
    is_callback = hasattr(msg_or_call, "message")
    msg_obj = msg_or_call.message if is_callback else msg_or_call

    if tok:
        from utils.styled_buttons import build_styled_keyboard
        import httpx
        keyboard = build_styled_keyboard(rows)
        reply_markup = {"inline_keyboard": keyboard}
        base = f"https://api.telegram.org/bot{tok}"

        if is_callback:
            mid = msg_obj.message_id
            async with httpx.AsyncClient(timeout=15) as client:
                # 1. Try text-edit (works when current message is plain text)
                if not fid:
                    r = await client.post(f"{base}/editMessageText", json={
                        "chat_id": chat_id, "message_id": mid,
                        "text": cap, "parse_mode": "HTML",
                        "reply_markup": reply_markup, "disable_web_page_preview": True,
                    })
                    if r.json().get("ok"):
                        return
                # 2. Try caption-edit (works when current message has media)
                r2 = await client.post(f"{base}/editMessageCaption", json={
                    "chat_id": chat_id, "message_id": mid,
                    "caption": cap, "parse_mode": "HTML", "reply_markup": reply_markup,
                })
                if r2.json().get("ok"):
                    return
                # 3. Delete old + send new (last resort, keeps chat clean)
                try:
                    await client.post(f"{base}/deleteMessage",
                        json={"chat_id": chat_id, "message_id": mid})
                except Exception:
                    pass
        # Send new (first open, or after delete)
        await send_styled(
            chat_id=chat_id, text=cap, rows=rows, bot_token=tok,
            photo_file_id=fid if mtype == "photo" else None,
            video_file_id=fid if mtype == "video" else None,
        )
    else:
        b = InlineKeyboardBuilder()
        b.row(
            InlineKeyboardButton(text="👤 Accounts",   callback_data="menu_accounts"),
            InlineKeyboardButton(text="📣 Campaigns",  callback_data="menu_campaigns"),
        )
        b.row(
            InlineKeyboardButton(text=prem_lbl,        callback_data="menu_premium"),
            InlineKeyboardButton(text="👥 Referral",   callback_data="menu_referral"),
        )
        b.row(
            InlineKeyboardButton(text="🌐 Language",   callback_data="menu_language"),
            InlineKeyboardButton(text="🛠️ More Tools", callback_data="menu_more_tools"),
        )
        b.row(InlineKeyboardButton(text="❓ Help",     callback_data="menu_help"))
        if is_admin:
            b.row(InlineKeyboardButton(text="🔐 Admin Panel", callback_data="menu_admin"))
        kb = b.as_markup()
        if is_callback:
            try:
                await msg_obj.edit_text(cap, reply_markup=kb, parse_mode="HTML"); return
            except Exception:
                pass
        if fid:
            try:
                if mtype == "photo":
                    await msg_obj.answer_photo(fid, caption=cap, reply_markup=kb); return
                elif mtype == "video":
                    await msg_obj.answer_video(fid, caption=cap, reply_markup=kb); return
            except Exception as e:
                logger.warning(f"Home media failed: {e}")
        await msg_obj.answer(cap, reply_markup=kb)

def back_row(back_cb="menu_main", back_label="🏠 Main Menu"):
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text=back_label, callback_data=back_cb))
    return b.as_markup()

async def _send_sub(call_or_msg, title: str, rows: list):
    """
    Edit current message in-place. Only sends new message if edit fails
    (e.g. message has media, or it's a direct message not a callback).
    """
    tok = os.getenv("BOT_TOKEN")

    # Build aiogram keyboard for edit_text fallback path
    def _aiogram_kb():
        b = InlineKeyboardBuilder()
        for row in rows:
            btns = row if isinstance(row, list) else [row]
            b.row(*[InlineKeyboardButton(
                text=btn["text"],
                callback_data=btn.get("callback_data"),
                url=btn.get("url"),
            ) for btn in btns if btn.get("text")])
        return b.as_markup()

    is_callback = hasattr(call_or_msg, "message")
    msg = call_or_msg.message if is_callback else call_or_msg
    chat_id = msg.chat.id
    message_id = msg.message_id

    if tok:
        from utils.styled_buttons import build_styled_keyboard
        import httpx, os as _os
        keyboard = build_styled_keyboard(rows)
        reply_markup = {"inline_keyboard": keyboard}
        base = f"https://api.telegram.org/bot{tok}"

        async with httpx.AsyncClient(timeout=15) as client:
            # 1. Try text-edit
            r = await client.post(f"{base}/editMessageText", json={
                "chat_id": chat_id, "message_id": message_id,
                "text": title, "parse_mode": "HTML",
                "reply_markup": reply_markup, "disable_web_page_preview": True,
            })
            if r.json().get("ok"):
                return
            # 2. Try caption-edit (media message)
            r2 = await client.post(f"{base}/editMessageCaption", json={
                "chat_id": chat_id, "message_id": message_id,
                "caption": title, "parse_mode": "HTML", "reply_markup": reply_markup,
            })
            if r2.json().get("ok"):
                return
            # 3. Delete + send new
            try:
                await client.post(f"{base}/deleteMessage",
                    json={"chat_id": chat_id, "message_id": message_id})
            except Exception:
                pass
        await send_styled(chat_id=chat_id, text=title, rows=rows, bot_token=tok)
    else:
        try:
            await msg.edit_text(title, reply_markup=_aiogram_kb(), parse_mode="HTML")
        except Exception:
            try:
                await msg.edit_caption(caption=title, reply_markup=_aiogram_kb(), parse_mode="HTML")
            except Exception:
                await msg.answer(title, reply_markup=_aiogram_kb(), parse_mode="HTML")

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
            "language":    "en",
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
        fj_text = "🔔 <b>Join our channels</b> to use this bot:"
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

    await _send_splash(msg, uid, msg.bot)


@router.callback_query(F.data == "check_joined")
async def cb_check_joined(call: types.CallbackQuery):
    uid = call.from_user.id
    not_joined = await check_force_join(call.bot, uid)
    if not_joined:
        await call.answer("Please join all channels first!", show_alert=True)
        try:
            await call.message.edit_reply_markup(reply_markup=force_join_keyboard(not_joined))
        except Exception:
            pass
        return
    await call.answer("✅ Verified!")
    # Item 10: Trigger referral verification now that user joined all channels
    from handlers.referral import verify_referral_on_join
    await verify_referral_on_join(uid, call.bot)
    try:
        await call.message.delete()
    except Exception:
        pass
    await _send_splash(call, uid, call.bot)


@router.callback_query(F.data == "menu_main")
async def cb_menu_main(call: types.CallbackQuery):
    await call.answer()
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
    await _send_sub(call, "🛠️ <b>More Tools</b>", rows)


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
    await _send_sub(call, "👤 <b>Account Management</b>", rows)


@router.callback_query(F.data == "menu_campaigns")
async def cb_menu_campaigns(call: types.CallbackQuery):
    await call.answer()
    rows = [
        [
            SB_ROW("✉️ New Message Campaign", callback_data="camp_new_msg",   style="success"),
            SB_ROW("🔗 Forward Post",          callback_data="camp_from_link",style="success"),
        ],
        [SB_ROW("📋 My Campaigns",             callback_data="camp_list",     style="success")],
        [SB_ROW("🏠 Main Menu",                callback_data="menu_main",     style="primary")],
    ]
    await _send_sub(call, "📣 <b>Campaign Management</b>", rows)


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
    await _send_sub(call, "🔍 <b>Group Scraper</b>", rows)


@router.callback_query(F.data == "menu_logs")
async def cb_menu_logs(call: types.CallbackQuery):
    await call.answer()
    from database import logs_col
    logs = await logs_col.find({"account_owner": call.from_user.id}).sort("timestamp", -1).to_list(20)

    if not logs:
        txt = "📋 <b>My Logs</b>\n\nNo logs yet."
    else:
        txt = "📋 <b>Recent Logs</b> (last 20)\n\n"
        for l in logs:
            ts   = l["timestamp"].strftime("%m-%d %H:%M") if "timestamp" in l else "?"
            icon = "✅" if l.get("status") == "success" else "❌"
            txt += f"{icon} @{l.get('group','?')} — {ts}\n"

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
    await _send_sub(call, "🤖 <b>AI Writing Tools</b>", rows)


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
    await _send_sub(call, "📦 <b>Import / Export</b>", rows)


@router.callback_query(F.data == "menu_backup")
async def cb_menu_backup(call: types.CallbackQuery):
    await call.answer()
    rows = [
        [SB_ROW("💾 Download Session Backups", callback_data="acc_backup",      style="success")],
        [SB_ROW("◀️ More Tools",               callback_data="menu_more_tools", style="primary")],
        [SB_ROW("🏠 Main Menu",                callback_data="menu_main",       style="primary")],
    ]
    await _send_sub(call, "💾 <b>Session Backup</b>", rows)


# Fix 7: All supported languages with auto-translate via Google Translate web API
_LANGUAGES = {
    "en": "🇬🇧 English",
    "ru": "🇷🇺 Русский",
    "ar": "🇸🇦 العربية",
    "fr": "🇫🇷 Français",
    "de": "🇩🇪 Deutsch",
    "es": "🇪🇸 Español",
    "hi": "🇮🇳 हिन्दी",
    "pt": "🇧🇷 Português",
    "tr": "🇹🇷 Türkçe",
    "id": "🇮🇩 Bahasa Indonesia",
    "fa": "🇮🇷 فارسی",
    "bn": "🇧🇩 বাংলা",
    "ur": "🇵🇰 اردو",
    "vi": "🇻🇳 Tiếng Việt",
    "zh": "🇨🇳 中文",
}

@router.callback_query(F.data == "menu_language")
async def cb_menu_language(call: types.CallbackQuery):
    await call.answer()
    b = InlineKeyboardBuilder()
    for code, label in _LANGUAGES.items():
        b.row(InlineKeyboardButton(text=label, callback_data=f"lang_{code}"))
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    try:
        await call.message.edit_text(
            "🌐 <b>Choose your language</b>\n\nBot messages will be shown in your chosen language.",
            reply_markup=b.as_markup()
        )
    except Exception:
        await call.message.answer(
            "🌐 <b>Choose your language</b>\n\nBot messages will be shown in your chosen language.",
            reply_markup=b.as_markup()
        )


@router.callback_query(F.data.startswith("lang_"))
async def set_lang(call: types.CallbackQuery):
    lang = call.data.split("_", 1)[1]
    if lang not in _LANGUAGES:
        await call.answer("Unknown language.", show_alert=True); return
    await users_col.update_one(
        {"telegram_id": call.from_user.id},
        {"$set": {"language": lang}},
        upsert=True
    )
    label = _LANGUAGES[lang]
    await call.answer(f"✅ {label}", show_alert=True)


async def auto_translate(text: str, target_lang: str) -> str:
    """
    Fix 7: Translate text to target_lang via Google Translate web API.
    Premium emoji tags (<tg-emoji ...>) are extracted before sending to Google
    and re-inserted afterward — they are never altered.
    Returns original text on any error.
    """
    if not text or target_lang == "en":
        return text
    import re, httpx
    # Extract premium emoji placeholders
    _PE_RE = re.compile(r'(<tg-emoji[^>]*>.*?</tg-emoji>)', re.DOTALL | re.IGNORECASE)
    mapping: dict[str, str] = {}
    counter = [0]
    def _replace(m):
        ph = f"__PE{counter[0]}__"
        mapping[ph] = m.group(0)
        counter[0] += 1
        return ph
    clean_text = _PE_RE.sub(_replace, text)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                "https://translate.googleapis.com/translate_a/single",
                params={"client": "gtx", "sl": "auto", "tl": target_lang, "dt": "t", "q": clean_text},
            )
            resp.raise_for_status()
            data = resp.json()
        translated = "".join(p[0] for p in data[0] if p and p[0])
        # Restore premium emojis
        for ph, original in mapping.items():
            translated = translated.replace(ph, original)
        return translated
    except Exception:
        return text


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

    plans_txt = ""
    for p in plans:
        acc_lbl  = "Unlimited" if p.get("accounts",  0) == 0 else str(p["accounts"])
        camp_lbl = "Unlimited" if p.get("campaigns", 0) == 0 else str(p["campaigns"])
        desc = p.get("description", "")
        plans_txt += f"\n<b>{p['name']}</b>\n"
        if desc:
            plans_txt += f"{desc}\n"
        plans_txt += (
            f"Accounts: {acc_lbl} | Campaigns: {camp_lbl}\n"
            f"⭐ {p['stars']} Stars | ₹{p.get('inr',0)} | ${p.get('usd',0)} | {p['days']} days\n"
        )

    txt = (
        f"{'💎 You are Premium!' + expiry_txt if is_premium else '⭐ Upgrade to Premium'}\n\n"
        f"{plans_txt}\n"
        f"🪙 Crypto: <code>{crypto_addr}</code>\n"
        f"💳 UPI: <code>{upi_id}</code>"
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
            promo_txt = f"\n🏷️ Promo code active: <b>{discount_pct}% discount</b> applied!"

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

    # Convert aiogram keyboard to plain JSON-serializable dicts for raw API calls
    def _kb_to_dict(markup):
        result = []
        for row in markup.inline_keyboard:
            row_list = []
            for btn in row:
                d = {"text": btn.text}
                if btn.callback_data: d["callback_data"] = btn.callback_data
                if btn.url:           d["url"]           = btn.url
                if btn.pay:           d["pay"]           = btn.pay
                row_list.append(d)
            result.append(row_list)
        return {"inline_keyboard": result}

    import httpx
    tok = os.getenv("BOT_TOKEN")
    if tok:
        base    = f"https://api.telegram.org/bot{tok}"
        full_txt = txt + promo_txt
        plain_kb = _kb_to_dict(kb)
        async with httpx.AsyncClient(timeout=15) as client:
            # 1. Try edit text
            r = await client.post(f"{base}/editMessageText", json={
                "chat_id": call.message.chat.id,
                "message_id": call.message.message_id,
                "text": full_txt, "parse_mode": "HTML",
                "reply_markup": plain_kb, "disable_web_page_preview": True,
            })
            if r.json().get("ok"): return
            # 2. Try caption edit (if current message has media)
            r2 = await client.post(f"{base}/editMessageCaption", json={
                "chat_id": call.message.chat.id,
                "message_id": call.message.message_id,
                "caption": full_txt, "parse_mode": "HTML", "reply_markup": plain_kb,
            })
            if r2.json().get("ok"): return
            # 3. Delete old + send new
            try:
                await client.post(f"{base}/deleteMessage", json={
                    "chat_id": call.message.chat.id,
                    "message_id": call.message.message_id,
                })
            except Exception: pass
        await call.message.answer(txt + promo_txt, reply_markup=kb)
    else:
        try:
            await call.message.edit_text(txt + promo_txt, reply_markup=kb)
        except Exception:
            await call.message.answer(txt + promo_txt, reply_markup=kb)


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

@router.message(F.successful_payment)
async def successful_payment(msg: types.Message):
    import datetime
    uid     = msg.from_user.id
    payload = msg.successful_payment.invoice_payload
    days = 30; plan_name = "Premium"; plan_id = None
    acc_limit = 0; camp_limit = 0; promo_reseller = None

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
    fields = {"is_premium": True, "premium_expiry": expiry, "premium_plan": plan_name}
    if acc_limit  > 0: fields["premium_account_limit_override"]  = acc_limit
    if camp_limit > 0: fields["premium_campaign_limit_override"] = camp_limit
    await users_col.update_one({"telegram_id": uid}, {"$set": fields}, upsert=True)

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
        "❓ <b>Help Guide</b>\n\n"
        "<b>👤 Accounts</b> — Add Telegram accounts via OTP or session\n"
        "<b>📣 Campaigns</b> — Create & manage promo campaigns\n"
        "<b>🎨 Coloured Buttons</b> — Add URL buttons (blue/green/red)\n\n"
        "<b>🛠️ More Tools</b>\n"
        "  🔍 Scraper — Find public groups by keyword\n"
        "  📋 Logs — View your send logs\n"
        "  🤖 AI Tools — Generate, translate or score messages\n"
        "  📦 Import/Export — Backup/restore campaigns\n"
        "  💾 Backup — Download session files\n\n"
        "<b>👥 Referral</b> — Earn points → free premium\n"
        "<b>⭐ Premium</b> — Stars / UPI / Crypto payment\n\n"
        "Free limits set by admin — upgrade for more."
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
