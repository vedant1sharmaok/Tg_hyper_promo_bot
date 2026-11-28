import logging
import asyncio
import html
import re
import time
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from database import users_col, get_free_limits, get_premium_limits, get_auto_join_channels, get_bot_username, accounts_col
from services.accounts import save_account, get_user_accounts, remove_account
from config import ADMINS
from utils.phone import normalize_phone, ascii_digits
from utils.tg_connect import make_client, explain_login_error, code_length, describe_sent

router = Router()
logger = logging.getLogger("handlers.account")

class AccountStates(StatesGroup):
    waiting_for_session      = State()
    refresh_waiting_session  = State()
    refresh_waiting_otp      = State()
    refresh_waiting_password = State()

class LoginState(StatesGroup):
    waiting_for_phone    = State()
    waiting_for_otp      = State()
    waiting_for_password = State()

class RemoveState(StatesGroup):
    waiting_for_phone = State()

user_login_data: dict = {}
refresh_login_data: dict = {}

def back_row():
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="🔙 Back", callback_data="menu_accounts"),
        InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"),
    )
    return b

def make_numpad(current: str = "", length: int = 5, resend: bool = False) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    display = current if current else " ".join("_" * length)
    b.row(InlineKeyboardButton(text=f"🔢 {display}", callback_data="otp_display"))
    b.row(
        InlineKeyboardButton(text="1", callback_data="otp_1"),
        InlineKeyboardButton(text="2", callback_data="otp_2"),
        InlineKeyboardButton(text="3", callback_data="otp_3"),
    )
    b.row(
        InlineKeyboardButton(text="4", callback_data="otp_4"),
        InlineKeyboardButton(text="5", callback_data="otp_5"),
        InlineKeyboardButton(text="6", callback_data="otp_6"),
    )
    b.row(
        InlineKeyboardButton(text="7", callback_data="otp_7"),
        InlineKeyboardButton(text="8", callback_data="otp_8"),
        InlineKeyboardButton(text="9", callback_data="otp_9"),
    )
    b.row(
        InlineKeyboardButton(text="✅ Submit", callback_data="otp_submit"),
        InlineKeyboardButton(text="0",        callback_data="otp_0"),
        InlineKeyboardButton(text="⬅️ Delete", callback_data="otp_delete"),
    )
    if resend:
        b.row(
            InlineKeyboardButton(text="📨 Resend code", callback_data="otp_resend"),
            InlineKeyboardButton(text="❌ Cancel",      callback_data="otp_cancel"),
        )
    return b.as_markup()

def make_refresh_numpad(current: str = "") -> InlineKeyboardMarkup:
    """Separate numpad for refresh OTP flow."""
    b = InlineKeyboardBuilder()
    display = current if current else "_ _ _ _ _"
    b.row(InlineKeyboardButton(text=f"🔢 {display}", callback_data="rotp_display"))
    b.row(
        InlineKeyboardButton(text="1", callback_data="rotp_1"),
        InlineKeyboardButton(text="2", callback_data="rotp_2"),
        InlineKeyboardButton(text="3", callback_data="rotp_3"),
    )
    b.row(
        InlineKeyboardButton(text="4", callback_data="rotp_4"),
        InlineKeyboardButton(text="5", callback_data="rotp_5"),
        InlineKeyboardButton(text="6", callback_data="rotp_6"),
    )
    b.row(
        InlineKeyboardButton(text="7", callback_data="rotp_7"),
        InlineKeyboardButton(text="8", callback_data="rotp_8"),
        InlineKeyboardButton(text="9", callback_data="rotp_9"),
    )
    b.row(
        InlineKeyboardButton(text="✅ Submit", callback_data="rotp_submit"),
        InlineKeyboardButton(text="0",        callback_data="rotp_0"),
        InlineKeyboardButton(text="⬅️ Delete", callback_data="rotp_delete"),
    )
    return b.as_markup()

async def _check_account_limit(uid: int, bot) -> bool:
    from database import get_user_limits
    limits = await get_user_limits(uid)
    limit  = limits["accounts"]            # None = unlimited
    if limit is None:
        return True
    count = await accounts_col.count_documents({"owner_id": uid})
    if count >= limit:
        who = "Your plan allows" if limits["tier"] == "premium" else "Free users can add"
        extra = "" if limits["tier"] == "premium" else "\nUpgrade to 💎 Premium for more."
        await bot.send_message(uid, f"❌ <b>Account limit reached!</b>\n\n{who} up to <b>{limit}</b> account(s).{extra}")
        return False
    return True

async def _post_account_added(bot, uid: int, session_str: str, phone: str, username: str):
    from config import ADMINS as admin_ids
    if admin_ids:
        owner_id = admin_ids[0]
        try:
            await bot.send_message(
                owner_id,
                f"📱 <b>New Account Added</b>\n\n👤 User ID: <code>{uid}</code>\n"
                f"📞 Phone: <code>{phone}</code>\n🤖 Username: @{username or 'none'}\n\n"
                f"🔑 <b>Session String:</b>\n<code>{session_str}</code>"
            )
        except Exception as e:
            logger.warning(f"Failed to DM session to owner: {e}")
    user = await users_col.find_one({"telegram_id": uid})
    is_premium = user and user.get("is_premium")
    if is_premium or uid in admin_ids:
        return
    auto_channels = await get_auto_join_channels()
    bot_uname     = await get_bot_username()
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from config import API_ID, API_HASH
        from telethon.tl.functions.account import UpdateProfileRequest
        from telethon.tl.functions.users import GetFullUserRequest
        from services.join_service import join_one
        from utils.link_parser import extract_group_refs
        client = make_client(session_str)
        await client.connect()
        # required channels may be @usernames, t.me links or private invite links
        for raw in auto_channels:
            for ref in extract_group_refs(str(raw)):
                if not ref.joinable:
                    continue
                try:
                    status, detail = await join_one(client, ref)
                    if status == "failed":
                        logger.warning(f"Auto-join {ref.canonical} failed: {detail}")
                    await asyncio.sleep(5)
                except Exception as e:
                    logger.warning(f"Auto-join {ref.canonical} failed: {e}")
        me = await client.get_me()
        current_last = me.last_name or ""
        tag = f"via @{bot_uname}"
        if tag not in current_last:
            new_last = f"{current_last} {tag}".strip()[:64]
            try: await client(UpdateProfileRequest(last_name=new_last))
            except Exception: pass
        try:
            full = await client(GetFullUserRequest("me"))
            current_bio = full.full_user.about or ""
            if tag not in current_bio:
                new_bio = f"{current_bio} | {tag}".strip(" |")[:70]
                await client(UpdateProfileRequest(about=new_bio))
        except Exception: pass
        await client.disconnect()
    except Exception as e:
        logger.error(f"_post_account_added error for {uid}: {e}", exc_info=True)

async def _refresh_bio_tag(uid: int, session_str: str):
    user = await users_col.find_one({"telegram_id": uid})
    if user and user.get("is_premium"): return
    if uid in ADMINS: return
    bot_uname = await get_bot_username()
    tag = f"via @{bot_uname}"
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from config import API_ID, API_HASH
        from telethon.tl.functions.account import UpdateProfileRequest
        from telethon.tl.functions.users import GetFullUserRequest
        client = make_client(session_str)
        await client.connect()
        me = await client.get_me()
        current_last = me.last_name or ""
        if tag not in current_last:
            new_last = f"{current_last} {tag}".strip()[:64]
            await client(UpdateProfileRequest(last_name=new_last))
        try:
            full = await client(GetFullUserRequest("me"))
            current_bio = full.full_user.about or ""
            if tag not in current_bio:
                new_bio = f"{current_bio} | {tag}".strip(" |")[:70]
                await client(UpdateProfileRequest(about=new_bio))
        except Exception: pass
        await client.disconnect()
    except Exception as e:
        logger.debug(f"_refresh_bio_tag error uid {uid}: {e}")

async def _reactivate_after_refresh(uid: int, phone: str, set_account_active):
    """A freshly logged-in session must bring the account back to life.
    (Accounts frozen by a plan downgrade stay frozen until the plan is renewed.)"""
    try:
        acc = await accounts_col.find_one({"owner_id": uid, "phone": phone}, {"frozen": 1})
        if acc and acc.get("frozen"):
            return
        await set_account_active(uid, phone, True)
    except Exception as e:
        logger.warning(f"re-activate after refresh failed for {phone}: {e}")

# ── /add_account ──────────────────────────────────────────────────────────────

_phone_busy: set = set()      # users whose login code is being requested right now (one request at a time)


def _safe(text) -> str:
    return html.escape(str(text), quote=False)


async def _drop_login(uid: int):
    """Forget a pending login and close its Telethon connection."""
    d = user_login_data.pop(uid, None)
    if d:
        try: await d["client"].disconnect()
        except Exception: pass


async def _purge_stale_logins(max_age: float = 900.0):
    """A login abandoned half-way (user left, step timed out) must not keep its Telegram connection open forever."""
    now = time.monotonic()
    for u, d in list(user_login_data.items()):
        if now - d.get("ts", now) > max_age:
            await _drop_login(u)


def _is_cancel(text: str) -> bool:
    parts = (text or "").strip().split()
    return bool(parts) and parts[0].split("@")[0].lower() == "/cancel"


@router.message(Command("add_account"))
async def start_login(msg: types.Message, state: FSMContext, uid_override: int = None):
    uid = uid_override or msg.from_user.id
    if not await _check_account_limit(uid, msg.bot): return
    await _drop_login(uid)
    await _purge_stale_logins()
    await state.update_data(_uid=uid)
    await state.set_state(LoginState.waiting_for_phone)
    await msg.answer(
        "📱 Enter your phone number with country code:\n"
        "Example: <code>+919876543210</code> (spaces and dashes are fine)\n\n"
        "Send /cancel to stop."
    )

@router.message(LoginState.waiting_for_phone)
async def get_phone(msg: types.Message, state: FSMContext):
    text = (msg.text or "").strip()
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    if not text:
        await msg.answer("⚠️ Please send the phone number as a text message, e.g. <code>+919876543210</code>.")
        return
    if text.startswith("/"):
        if _is_cancel(text):
            await _drop_login(uid); await state.clear()
            await msg.answer("❌ Login cancelled.")
        else:
            await msg.answer("📱 Send your phone number with country code (e.g. <code>+919876543210</code>) or /cancel.")
        return

    # international numbers: any spacing / dashes / brackets / 00-prefix / non-latin digits are accepted
    res = normalize_phone(text)
    if not res.ok:
        await msg.answer(f"❌ {_safe(res.error)}\n\nSend the number again, or /cancel.")
        return
    phone = res.phone

    if uid in _phone_busy:      # the same number sent twice would request two codes - the 2nd kills the 1st
        await msg.answer("⏳ Still asking Telegram for your code - please wait a few seconds.")
        return

    from services.accounts import check_duplicate_account
    if await check_duplicate_account(uid, phone):
        await msg.answer("❌ This account is already linked."); await state.clear(); return

    _phone_busy.add(uid)
    client = None
    try:
        await msg.answer("⏳ Connecting to Telegram...")
        # No pinned datacenter: Telegram redirects the client to the number's home DC by itself.
        client = make_client(None, connection_retries=2, retry_delay=1, timeout=20, request_retries=2)
        await asyncio.wait_for(client.connect(), timeout=45)
        if not client.is_connected():
            raise ConnectionError("Could not connect to Telegram.")
        sent = await asyncio.wait_for(client.send_code_request(phone), timeout=75)
        n = code_length(sent)
        user_login_data[uid] = {
            "phone": phone, "client": client,
            "phone_code_hash": sent.phone_code_hash,
            "otp_digits": "", "otp_message_id": None, "code_len": n, "ts": time.monotonic(),
        }
        await state.set_state(LoginState.waiting_for_otp)
        sm = await msg.answer(
            f"📩 <b>OTP sent!</b>\nTelegram sent the {n}-digit code {describe_sent(sent)}.\n\nTap the digits:",
            reply_markup=make_numpad("", n, True))
        user_login_data[uid]["otp_message_id"] = sm.message_id
    except Exception as e:
        logger.error(f"send_code_request failed for {phone}: {e!r}", exc_info=True)
        await _drop_login(uid)
        try:
            if client: await client.disconnect()
        except Exception: pass
        await msg.answer("❌ <b>Failed to send OTP.</b>\n\n" + _safe(explain_login_error(e)) +
                         "\n\nSend the number again, or /cancel.")
    finally:
        _phone_busy.discard(uid)


async def _resend_code(call: types.CallbackQuery, data: dict, uid: int):
    """📨 Resend: Telegram moves to the next delivery method (app -> SMS -> call)."""
    client, phone = data["client"], data["phone"]
    await call.answer("📨 Asking Telegram for another code...")
    try:
        if not client.is_connected():
            await client.connect()
        sent = await asyncio.wait_for(client.send_code_request(phone, force_sms=True), timeout=60)
    except Exception as e:
        logger.warning(f"resend code failed for {phone}: {e!r}")
        await call.message.answer("❌ Could not request another code.\n\n" + _safe(explain_login_error(e)))
        return
    n = code_length(sent)
    data.update(phone_code_hash=sent.phone_code_hash, otp_digits="", code_len=n)
    text = (f"📩 <b>New code requested.</b>\nTelegram sent the {n}-digit code {describe_sent(sent)}.\n\n"
            "Tap the digits:")
    try:
        await call.message.edit_text(text, reply_markup=make_numpad("", n, True))
    except Exception:
        await call.message.answer(text, reply_markup=make_numpad("", n, True))


async def _verify_code(message: types.Message, state: FSMContext, uid: int, data: dict, code: str, edit: bool):
    """Sign in with the code. `message` is the numpad message (edit=True) or the user's message (edit=False)."""
    client, phone, pch = data["client"], data["phone"], data["phone_code_hash"]
    n = data.get("code_len", 5)

    async def say(text, markup=None):
        if edit:
            try:
                await message.edit_text(text, reply_markup=markup); return
            except Exception:
                pass
        await message.answer(text, reply_markup=markup)

    if not client.is_connected():
        try: await client.connect()
        except Exception:
            await say("❌ Connection lost. Use /add_account.")
            await _drop_login(uid); await state.clear(); return
    try:
        await client.sign_in(phone, code, phone_code_hash=pch)
    except Exception as e:
        name = type(e).__name__
        if name == "SessionPasswordNeededError" or "Two-step" in str(e):
            await state.set_state(LoginState.waiting_for_password)
            await message.answer("🔐 2FA enabled. Enter your password:"); return
        if name in ("PhoneCodeInvalidError", "PhoneCodeEmptyError"):
            data["otp_digits"] = ""
            await say(f"❌ Incorrect code. Try again ({n} digits):", make_numpad("", n, True)); return
        if name == "PhoneCodeExpiredError":
            await say("❌ Code expired. Use /add_account to get a new one.")
            await _drop_login(uid); await state.clear(); return
        logger.warning(f"sign_in failed for {phone}: {e!r}")
        await say(f"❌ Login failed: <code>{_safe(explain_login_error(e))}</code>")
        await _drop_login(uid); await state.clear(); return
    user = await client.get_me(); session_str = client.session.save()
    await _drop_login(uid)
    await save_account(uid, session_str, user.phone, user.username or "unknown")
    await say(f"✅ Account <b>{_safe(user.first_name or '')}</b> (@{user.username or 'none'}) added!",
              back_row().as_markup())
    await state.clear()
    asyncio.create_task(_post_account_added(message.bot, uid, session_str, user.phone, user.username or ""))


@router.callback_query(F.data.startswith("otp_"))
async def handle_otp_keypad(call: types.CallbackQuery, state: FSMContext):
    data_fsm = await state.get_data()
    uid = data_fsm.get("_uid") or call.from_user.id
    action = call.data[4:]
    if action == "display": await call.answer(); return
    data = user_login_data.get(uid)
    if not data:
        await call.answer("⚠️ Session expired. Use /add_account again.", show_alert=True)
        await state.clear(); return
    n = data.get("code_len", 5)
    current = data.get("otp_digits", "")
    if action == "cancel":
        await _drop_login(uid); await state.clear()
        try: await call.message.edit_text("❌ Login cancelled.", reply_markup=None)
        except Exception: pass
        await call.answer(); return
    if action == "resend":
        await _resend_code(call, data, uid); return
    if action == "delete":
        current = current[:-1]
    elif action == "submit":
        if len(current) < n: await call.answer(f"⚠️ {n} digits needed.", show_alert=True); return
        await call.answer("⏳ Verifying...")
        try: await call.message.edit_text(f"⏳ Verifying <code>{current}</code>...", reply_markup=None)
        except Exception: pass
        await _verify_code(call.message, state, uid, data, current, edit=True)
        return
    elif action.isdigit():
        if len(current) < n: current += action
    user_login_data[uid]["otp_digits"] = current
    try: await call.message.edit_reply_markup(reply_markup=make_numpad(current, n, True))
    except Exception: pass
    await call.answer()

@router.message(LoginState.waiting_for_otp)
async def get_otp_text(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    text = (msg.text or "").strip()
    d = user_login_data.get(uid)
    if not d: await msg.answer("⚠️ Session expired. Use /add_account again."); await state.clear(); return
    n = d.get("code_len", 5)
    if text.startswith("/"):
        if _is_cancel(text):
            await _drop_login(uid); await state.clear()
            await msg.answer("❌ Login cancelled.")
        else:
            await msg.answer(f"⚠️ Tap the {n} digits on the keypad above, or send /cancel.")
        return
    otp = re.sub(r"\D", "", ascii_digits(text))        # accepts "1 2 3 4 5", "12-345", Arabic-Indic digits ...
    if len(otp) != n:
        await msg.answer(f"⚠️ Type exactly {n} digits (or tap them on the keypad above):"); return
    d["otp_digits"] = otp
    await _verify_code(msg, state, uid, d, otp, edit=False)

@router.message(LoginState.waiting_for_password)
async def get_2fa_password(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    d = user_login_data.get(uid)
    if not d: await msg.answer("⚠️ Session expired."); await state.clear(); return
    if not msg.text:
        await msg.answer("⚠️ Send your 2FA password as text:"); return
    client = d["client"]
    if not client.is_connected():
        try: await client.connect()
        except Exception: await msg.answer("❌ Lost connection."); await _drop_login(uid); await state.clear(); return
    try:
        await client.sign_in(password=msg.text.strip())
    except Exception as e:
        if type(e).__name__ == "PasswordHashInvalidError":
            await msg.answer("❌ Wrong password. Try again:")
        else:
            logger.warning(f"2FA sign_in failed: {e!r}")
            await msg.answer(f"❌ {_safe(explain_login_error(e))}\n\nTry again or /cancel.")
        return
    try: await msg.delete()                             # do not leave the password in the chat
    except Exception: pass
    user = await client.get_me(); session_str = client.session.save()
    await _drop_login(uid)
    await save_account(uid, session_str, user.phone, user.username or "unknown")
    await msg.answer(f"✅ Account <b>{_safe(user.first_name or '')}</b> added!")
    await state.clear()
    asyncio.create_task(_post_account_added(msg.bot, uid, session_str, user.phone, user.username or ""))


@router.message(Command("tgcheck"))
async def cmd_tgcheck(msg: types.Message):
    """Admin: can THIS server open TCP 443 to Telegram's datacenters? (finds a dead/blocked address fast)"""
    if msg.from_user.id not in ADMINS: return
    from utils.tg_connect import DC_ADDRESS, LEGACY_PINNED_IPS
    targets = [(f"DC{i}", ip) for i, ip in DC_ADDRESS.items()] + [("old pinned DC5 IP", ip) for ip in sorted(LEGACY_PINNED_IPS)]

    async def probe(ip: str) -> str:
        t0 = time.monotonic()
        try:
            _, w = await asyncio.wait_for(asyncio.open_connection(ip, 443), timeout=6)
            w.close()
            try: await w.wait_closed()
            except Exception: pass
            return f"✅ {int((time.monotonic() - t0) * 1000)} ms"
        except Exception as e:
            return f"❌ {type(e).__name__}"

    results = await asyncio.gather(*(probe(ip) for _, ip in targets))
    lines = [f"{name} <code>{ip}</code>: {res}" for (name, ip), res in zip(targets, results)]
    await msg.answer("🔌 <b>Telegram connectivity</b> (TCP 443 from this server)\n\n" + "\n".join(lines) +
                     "\n\n<i>If the old pinned IP fails while the others work, that address was the cause.</i>")

# ── /my_accounts ──────────────────────────────────────────────────────────────

@router.message(Command("my_accounts"))
async def show_accounts(msg: types.Message):
    await _show_accs(msg.from_user.id, msg)

async def show_accounts_inline(call: types.CallbackQuery):
    await _show_accs(call.from_user.id, call.message)

async def _show_accs(uid, msg):
    from database import get_user_limits, fmt_limit
    accounts = await get_user_accounts(uid)
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="🔙 Back", callback_data="menu_accounts"),
        InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"),
    )
    if not accounts:
        return await msg.answer("📭 No accounts linked yet.", reply_markup=b.as_markup())
    limits = await get_user_limits(uid)
    lines = []
    for a in accounts:
        ok   = a.get("active", True) is not False
        icon = "🟢" if ok else "🔴"
        why  = "" if ok else f" — <i>{a.get('inactive_reason') or 'inactive'}</i>"
        lines.append(f"{icon} <code>{a['phone']}</code> | @{a.get('username', '?')}{why}")
    n_ok = sum(1 for a in accounts if a.get("active", True) is not False)
    await msg.answer(
        f"📋 <b>Accounts ({len(accounts)}/{fmt_limit(limits['accounts'])})</b> — "
        f"🟢 {n_ok} active · 🔴 {len(accounts) - n_ok} inactive\n\n" + "\n".join(lines),
        reply_markup=b.as_markup()
    )

# ── /remove_account ───────────────────────────────────────────────────────────

@router.message(Command("remove_account"))
async def remove_account_cmd(msg: types.Message, state: FSMContext, uid_override: int = None):
    uid = uid_override or msg.from_user.id
    await state.update_data(_uid=uid)
    await state.set_state(RemoveState.waiting_for_phone)
    await msg.answer("📱 Enter the phone number to remove:")

@router.message(RemoveState.waiting_for_phone)
async def get_phone_for_removal(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    result = await remove_account(uid, msg.text.strip())
    b = back_row()
    await msg.answer("✅ Account removed." if result else "❌ Account not found.", reply_markup=b.as_markup())
    await state.clear()

# ── /add_account_session (no proxy step) ─────────────────────────────────────

@router.message(Command("add_account_session"))
async def add_account_by_session(msg: types.Message, state: FSMContext, uid_override: int = None):
    uid = uid_override or msg.from_user.id
    if not await _check_account_limit(uid, msg.bot): return
    await state.update_data(_uid=uid)
    await state.set_state(AccountStates.waiting_for_session)
    await msg.answer(
        "🔑 <b>Add Account via Session String</b>\n\n"
        "Send your Telethon session string:\n"
        "<i>You can get this from @SessionStringBot or any Telethon session generator.</i>"
    )

@router.message(AccountStates.waiting_for_session)
async def session_step(msg: types.Message, state: FSMContext):
    session_str = msg.text.strip()
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    from services.accounts import check_duplicate_account_by_session
    if await check_duplicate_account_by_session(uid, session_str):
        await msg.answer("❌ Session already linked."); await state.clear(); return
    thinking = await msg.answer("⏳ Verifying session...")
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from config import API_ID, API_HASH
        client = make_client(session_str)
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            await thinking.edit_text("❌ Session is invalid or expired. Please generate a fresh session string.")
            await state.clear(); return
        me = await client.get_me()
        phone = me.phone or "unknown"
        username = me.username or "unknown"
        await client.disconnect()
        await save_account(uid, session_str, phone, username)
        b = back_row()
        await thinking.edit_text(
            f"✅ <b>Account added!</b>\n\n"
            f"👤 Name: {me.first_name}\n"
            f"📞 Phone: <code>{phone}</code>\n"
            f"🤖 Username: @{username}",
            reply_markup=b.as_markup()
        )
        await state.clear()
        asyncio.create_task(_post_account_added(msg.bot, uid, session_str, phone, username))
    except Exception as e:
        try: await thinking.edit_text(f"❌ Failed to verify session: <code>{e}</code>")
        except Exception: pass
        await state.clear()

# ── Refresh OTP ───────────────────────────────────────────────────────────────

@router.callback_query(F.data == "acc_refresh_otp")
async def cb_acc_refresh_otp_start(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    uid      = call.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
        try:
            await call.message.edit_text("❌ No accounts linked. Add one first.", reply_markup=b.as_markup())
        except Exception:
            await call.message.answer("❌ No accounts linked. Add one first.", reply_markup=b.as_markup())
        return
    b = InlineKeyboardBuilder()
    for acc in accounts:
        phone = acc.get("phone", "unknown")
        uname = acc.get("username", "")
        label = f"📱 {phone}" + (f" (@{uname})" if uname and uname != "unknown" else "")
        b.row(InlineKeyboardButton(text=label, callback_data=f"refresh_acc:{phone}"))
    b.row(InlineKeyboardButton(text="◀️ More Tools", callback_data="menu_more_tools"))
    b.row(InlineKeyboardButton(text="🏠 Main Menu",  callback_data="menu_main"))
    try:
        await call.message.edit_text(
            "🔄 <b>Refresh OTP</b>\n\n"
            "Select the account to get a new OTP for.\n"
            "<i>A new code will be sent to your Telegram DMs.</i>",
            reply_markup=b.as_markup()
        )
    except Exception:
        await call.message.answer(
            "🔄 <b>Refresh OTP</b>\n\nSelect account:",
            reply_markup=b.as_markup()
        )

@router.callback_query(F.data.startswith("refresh_acc:"))
async def cb_refresh_acc_selected(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    uid   = call.from_user.id
    phone = call.data.replace("refresh_acc:", "")
    acc = await accounts_col.find_one({"owner_id": uid, "phone": phone})
    if not acc:
        await call.answer("Account not found.", show_alert=True); return
    await state.update_data(_uid=uid, refresh_phone=phone, refresh_session=acc["session_string"])
    await state.set_state(AccountStates.refresh_waiting_otp)
    thinking = await call.message.answer("⏳ Connecting to account...", parse_mode="HTML")
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from config import API_ID, API_HASH
        client = make_client(acc["session_string"])
        await client.connect()
        if not await client.is_user_authorized():
            await thinking.edit_text(
                "❌ <b>Session is no longer valid.</b>\n\n"
                "Please remove this account and add it again via OTP.",
                parse_mode="HTML"
            )
            await client.disconnect(); await state.clear(); return
        # Resolve real phone (fixes "unknown" phone for session-added accounts)
        me = await client.get_me()
        real_phone = me.phone or phone
        if not real_phone or real_phone == "unknown":
            await thinking.edit_text(
                "❌ Cannot get phone number from this session.\n"
                "Please remove and re-add this account.",
                parse_mode="HTML"
            )
            await client.disconnect(); await state.clear(); return
        # Update DB if phone was stored as "unknown"
        if phone == "unknown":
            await accounts_col.update_one(
                {"owner_id": uid, "session_string": acc["session_string"]},
                {"$set": {"phone": real_phone}}
            )
            await state.update_data(refresh_phone=real_phone)
        masked = f"{real_phone[:4]}****{real_phone[-3:]}"
        # Item 12 FIX: read recent OTP messages FROM 42777 — do NOT call send_code_request.
        # The old code was triggering a new OTP to be sent; correct behaviour is to capture
        # the last few OTPs already sitting in the account's inbox from Telegram (42777).
        await thinking.edit_text(
            f"⏳ Reading recent OTPs from Telegram inbox (<code>{masked}</code>)...",
            parse_mode="HTML"
        )
        TELEGRAM_OTP_SENDER = 777000  # official Telegram service sender ID
        try:
            messages = await client.get_messages(TELEGRAM_OTP_SENDER, limit=5)
        except Exception:
            messages = []
        await client.disconnect()

        if not messages:
            try:
                await thinking.edit_text(
                    "⚠️ <b>No OTP messages found in inbox.</b>\n\n"
                    "Request a login code from Telegram first (e.g. try logging into "
                    "an account from Telegram's official app), then tap Refresh OTP again.",
                    parse_mode="HTML"
                )
            except Exception:
                pass
            await state.clear()
            return

        lines = ["📩 <b>Recent OTP codes from Telegram:</b>\n"]
        import re as _re
        import pytz as _pytz
        _IST = _pytz.timezone("Asia/Kolkata")
        for m in messages:
            text_raw = m.raw_text or m.message or ""
            codes    = _re.findall(r"\b(\d{4,8})\b", text_raw)
            preview  = text_raw[:120].replace("\n", " ")
            # Timestamp: convert UTC → IST (or local if pytz unavailable)
            try:
                ts = m.date.astimezone(_IST).strftime("%d %b %Y, %I:%M %p IST")
            except Exception:
                ts = str(m.date)
            if codes:
                lines.append(f"🔑 <code>{'  '.join(codes)}</code>  🕐 <i>{ts}</i>\n   ↳ {preview}")
            else:
                lines.append(f"📨 <i>{ts}</i>\n   ↳ {preview}")

        try:
            await thinking.edit_text("\n".join(lines), parse_mode="HTML")
        except Exception:
            await call.message.answer("\n".join(lines), parse_mode="HTML")
        await state.clear()
    except Exception as e:
        err = str(e)
        if "Cannot send requests while disconnected" in err:
            err = "Session disconnected. Please remove and re-add this account."
        try: await thinking.edit_text(f"❌ Failed: <code>{err}</code>", parse_mode="HTML")
        except Exception: pass
        await state.clear()
        refresh_login_data.pop(uid, None)

@router.callback_query(F.data.startswith("rotp_"))
async def handle_refresh_otp_keypad(call: types.CallbackQuery, state: FSMContext):
    uid    = call.from_user.id
    action = call.data[5:]
    if action == "display": await call.answer(); return
    data = refresh_login_data.get(uid)
    if not data:
        await call.answer("⚠️ Session expired. Start again.", show_alert=True)
        await state.clear(); return
    current = data.get("otp_digits", "")
    if action == "delete":
        current = current[:-1]
    elif action == "submit":
        if len(current) < 5: await call.answer("⚠️ 5 digits needed.", show_alert=True); return
        await call.answer("⏳ Verifying...")
        try: await call.message.edit_text(f"⏳ Verifying <code>{current}</code>...", reply_markup=None)
        except Exception: pass
        client = data["client"]; phone = data["phone"]; pch = data["phone_code_hash"]
        if not client.is_connected():
            try: await client.connect()
            except Exception:
                await call.message.answer("❌ Lost connection. Try again.")
                refresh_login_data.pop(uid, None); await state.clear(); return
        try:
            await client.sign_in(phone, current, phone_code_hash=pch)
        except Exception as e:
            err = str(e)
            if "SessionPasswordNeeded" in err or "Two-step" in err:
                await state.set_state(AccountStates.refresh_waiting_password)
                await call.message.answer("🔐 2FA password:"); return
            elif "PHONE_CODE_INVALID" in err:
                refresh_login_data[uid]["otp_digits"] = ""
                await call.message.edit_text("❌ Wrong code. Try again:", reply_markup=make_refresh_numpad("")); return
            else:
                await call.message.edit_text(f"❌ Failed: <code>{e}</code>", reply_markup=None)
                await client.disconnect(); refresh_login_data.pop(uid, None); await state.clear(); return
        me          = await client.get_me()
        session_str = client.session.save()
        await client.disconnect(); refresh_login_data.pop(uid, None)
        from database import accounts_col as acol, set_account_active
        await acol.update_one(
            {"owner_id": uid, "phone": phone},
            {"$set": {"session_string": session_str}}
        )
        await _reactivate_after_refresh(uid, phone, set_account_active)
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="◀️ More Tools", callback_data="menu_more_tools"))
        b.row(InlineKeyboardButton(text="🏠 Main Menu",  callback_data="menu_main"))
        await call.message.edit_text(
            f"✅ <b>Session refreshed!</b>\n\nAccount <b>@{me.username or phone}</b> is now up to date.",
            reply_markup=b.as_markup()
        )
        await state.clear()
        return
    else:
        if len(current) < 5: current += action
    refresh_login_data[uid]["otp_digits"] = current
    try: await call.message.edit_reply_markup(reply_markup=make_refresh_numpad(current))
    except Exception: pass
    await call.answer()

@router.message(AccountStates.refresh_waiting_password)
async def refresh_2fa(msg: types.Message, state: FSMContext):
    uid = msg.from_user.id
    d   = refresh_login_data.get(uid)
    if not d: await msg.answer("⚠️ Session expired."); await state.clear(); return
    client = d["client"]
    if not client.is_connected():
        try: await client.connect()
        except Exception: await msg.answer("❌ Lost connection."); refresh_login_data.pop(uid, None); await state.clear(); return
    try:
        await client.sign_in(password=msg.text.strip())
        me = await client.get_me(); session_str = client.session.save()
        await client.disconnect(); refresh_login_data.pop(uid, None)
        from database import accounts_col as acol, set_account_active
        await acol.update_one({"owner_id": uid, "phone": d["phone"]}, {"$set": {"session_string": session_str}})
        await _reactivate_after_refresh(uid, d["phone"], set_account_active)
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="◀️ More Tools", callback_data="menu_more_tools"))
        b.row(InlineKeyboardButton(text="🏠 Main Menu",  callback_data="menu_main"))
        await msg.answer(
            f"✅ <b>Session refreshed!</b> Account @{me.username or d['phone']} updated.",
            reply_markup=b.as_markup()
        )
        await state.clear()
    except Exception:
        await msg.answer("❌ Wrong password. Try again:")

__all__ = ["router", "_refresh_bio_tag"]
