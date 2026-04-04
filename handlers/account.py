import logging
import asyncio
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from services.accounts import save_account, get_user_accounts, remove_account

router = Router()
logger = logging.getLogger("handlers.account")

class AccountStates(StatesGroup):
    waiting_for_session = State()
    waiting_for_proxy   = State()

class LoginState(StatesGroup):
    waiting_for_phone    = State()
    waiting_for_otp      = State()
    waiting_for_password = State()

class RemoveState(StatesGroup):
    waiting_for_phone = State()

user_login_data: dict = {}

DC5_ADDRESS = "91.108.56.122"
DC5_PORT    = 443
DC5_ID      = 5


# ── OTP Numpad keyboard ───────────────────────────────────────────────────────

def make_numpad(current: str = "") -> InlineKeyboardMarkup:
    """Build a numeric keypad inline keyboard showing current entered digits."""
    builder = InlineKeyboardBuilder()

    # Display current digits entered (or placeholder)
    display = current if current else "_ _ _ _ _"
    builder.row(InlineKeyboardButton(
        text=f"🔢 {display}",
        callback_data="otp_display"   # non-functional, just display
    ))

    # Digit rows
    builder.row(
        InlineKeyboardButton(text="1", callback_data="otp_1"),
        InlineKeyboardButton(text="2", callback_data="otp_2"),
        InlineKeyboardButton(text="3", callback_data="otp_3"),
    )
    builder.row(
        InlineKeyboardButton(text="4", callback_data="otp_4"),
        InlineKeyboardButton(text="5", callback_data="otp_5"),
        InlineKeyboardButton(text="6", callback_data="otp_6"),
    )
    builder.row(
        InlineKeyboardButton(text="7", callback_data="otp_7"),
        InlineKeyboardButton(text="8", callback_data="otp_8"),
        InlineKeyboardButton(text="9", callback_data="otp_9"),
    )
    builder.row(
        InlineKeyboardButton(text="✅ Submit", callback_data="otp_submit"),
        InlineKeyboardButton(text="0",         callback_data="otp_0"),
        InlineKeyboardButton(text="⌫ Delete",  callback_data="otp_delete"),
    )

    return builder.as_markup()


# ── /add_account ──────────────────────────────────────────────────────────────

@router.message(Command("add_account"))
async def start_login(msg: types.Message, state: FSMContext):
    uid = msg.from_user.id
    if uid in user_login_data:
        try:
            await user_login_data[uid]["client"].disconnect()
        except Exception:
            pass
        user_login_data.pop(uid, None)

    await state.set_state(LoginState.waiting_for_phone)
    await msg.answer("📱 Enter your phone number with country code:\nExample: <code>+919876543210</code>")


@router.message(LoginState.waiting_for_phone)
async def get_phone(msg: types.Message, state: FSMContext):
    phone = msg.text.strip()
    uid   = msg.from_user.id
    logger.info(f"User {uid} entered phone: {phone}")

    from services.accounts import check_duplicate_account
    if await check_duplicate_account(uid, phone):
        await msg.answer("❌ This account is already linked.")
        await state.clear()
        return

    await msg.answer("⏳ Connecting to Telegram DC5, please wait...")

    client = None
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from telethon.network import ConnectionTcpFull
        from config import API_ID, API_HASH

        session = StringSession()
        session.set_dc(DC5_ID, DC5_ADDRESS, DC5_PORT)

        client = TelegramClient(
            session,
            API_ID,
            API_HASH,
            connection=ConnectionTcpFull,
            connection_retries=3,
            retry_delay=2,
            timeout=30,
            request_retries=3,
        )

        logger.info(f"Connecting directly to DC5 for {phone}...")
        await client.connect()

        if not client.is_connected():
            raise Exception("Could not connect to Telegram DC5.")

        logger.info(f"Connected to DC5. Sending OTP to {phone}...")

        sent = await asyncio.wait_for(
            client.send_code_request(phone),
            timeout=30
        )

        user_login_data[uid] = {
            "phone":           phone,
            "client":          client,
            "phone_code_hash": sent.phone_code_hash,
            "otp_digits":      "",        # accumulates tapped digits
            "otp_message_id":  None,      # message id of the numpad
        }

        logger.info(f"OTP sent successfully to {phone} via DC5")
        await state.set_state(LoginState.waiting_for_otp)

        # Send numpad immediately
        sent_msg = await msg.answer(
            "📩 <b>OTP sent!</b> Tap the digits below to enter your code:",
            reply_markup=make_numpad("")
        )
        user_login_data[uid]["otp_message_id"] = sent_msg.message_id

    except Exception as e:
        logger.error(f"send_code_request failed for {phone}: {e}", exc_info=True)
        try:
            if client:
                await client.disconnect()
        except Exception:
            pass
        user_login_data.pop(uid, None)
        await msg.answer(
            f"❌ Failed to send OTP.\n\nError: <code>{e}</code>\n\n"
            "Please try /add_account again."
        )
        await state.clear()


# ── OTP numpad callback handler ───────────────────────────────────────────────

@router.callback_query(F.data.startswith("otp_"))
async def handle_otp_keypad(call: types.CallbackQuery, state: FSMContext):
    uid    = call.from_user.id
    action = call.data[4:]   # strip "otp_"

    # Ignore taps on the display row
    if action == "display":
        await call.answer()
        return

    data = user_login_data.get(uid)
    if not data:
        await call.answer("⚠️ Session expired. Use /add_account again.", show_alert=True)
        await state.clear()
        return

    current = data.get("otp_digits", "")

    if action == "delete":
        current = current[:-1]

    elif action == "submit":
        if len(current) < 5:
            await call.answer("⚠️ Code must be 5 digits.", show_alert=True)
            return

        await call.answer("⏳ Verifying...")

        # Edit keyboard away so user can't double-submit
        try:
            await call.message.edit_text(
                f"⏳ Verifying code <code>{current}</code>...",
                reply_markup=None
            )
        except Exception:
            pass

        # Attempt sign in
        client          = data["client"]
        phone           = data["phone"]
        phone_code_hash = data["phone_code_hash"]

        if not client.is_connected():
            try:
                await client.connect()
            except Exception as e:
                await call.message.answer("❌ Connection lost. Use /add_account to try again.")
                user_login_data.pop(uid, None)
                await state.clear()
                return

        try:
            await client.sign_in(phone, current, phone_code_hash=phone_code_hash)

        except Exception as e:
            err = str(e)
            logger.error(f"sign_in failed for {uid}: {err}")

            if "SessionPasswordNeeded" in err or "Two-step" in err:
                await state.set_state(LoginState.waiting_for_password)
                await call.message.answer("🔐 2FA enabled. Enter your 2FA password:")
                return

            elif "PHONE_CODE_INVALID" in err:
                # Reset digits and show keyboard again
                user_login_data[uid]["otp_digits"] = ""
                await call.message.edit_text(
                    "❌ Incorrect code. Tap the correct digits:",
                    reply_markup=make_numpad("")
                )
                return

            elif "PHONE_CODE_EXPIRED" in err:
                await call.message.edit_text(
                    "⛔ Code expired. Use /add_account to get a fresh one.",
                    reply_markup=None
                )
                await client.disconnect()
                user_login_data.pop(uid, None)
                await state.clear()
                return

            else:
                await call.message.edit_text(
                    f"❌ Login failed: <code>{e}</code>\n\nUse /add_account to try again.",
                    reply_markup=None
                )
                await client.disconnect()
                user_login_data.pop(uid, None)
                await state.clear()
                return

        # Success
        user        = await client.get_me()
        session_str = client.session.save()
        await client.disconnect()
        user_login_data.pop(uid, None)

        await save_account(uid, session_str, user.phone, user.username or "unknown")
        logger.info(f"Account {user.phone} added for user {uid}")
        await call.message.edit_text(
            f"✅ Account <b>{user.first_name}</b> "
            f"(@{user.username or 'no username'}) added successfully!",
            reply_markup=None
        )
        await state.clear()
        return

    else:
        # It's a digit 0-9
        if len(current) < 5:
            current += action

    # Update stored digits
    user_login_data[uid]["otp_digits"] = current

    # Update the keyboard display
    try:
        await call.message.edit_reply_markup(reply_markup=make_numpad(current))
    except Exception:
        pass

    await call.answer()


# ── Fallback: user types OTP as text instead of using keypad ─────────────────

@router.message(LoginState.waiting_for_otp)
async def get_otp_text(msg: types.Message, state: FSMContext):
    """Allow typed OTP as fallback in case inline keyboard fails."""
    otp = msg.text.strip().replace(" ", "")
    uid = msg.from_user.id

    if not otp.isdigit() or len(otp) != 5:
        await msg.answer("⚠️ Please use the keypad above, or type exactly 5 digits:")
        return

    data = user_login_data.get(uid)
    if not data:
        await msg.answer("⚠️ Session expired. Please use /add_account again.")
        await state.clear()
        return

    # Pre-fill digits and trigger submit logic
    user_login_data[uid]["otp_digits"] = otp
    logger.info(f"User {uid} typed OTP as text: {otp}")

    client          = data["client"]
    phone           = data["phone"]
    phone_code_hash = data["phone_code_hash"]

    if not client.is_connected():
        try:
            await client.connect()
        except Exception:
            await msg.answer("❌ Connection lost. Use /add_account to try again.")
            user_login_data.pop(uid, None)
            await state.clear()
            return

    try:
        await client.sign_in(phone, otp, phone_code_hash=phone_code_hash)
    except Exception as e:
        err = str(e)
        logger.error(f"sign_in (text) failed for {uid}: {err}")
        if "SessionPasswordNeeded" in err or "Two-step" in err:
            await state.set_state(LoginState.waiting_for_password)
            await msg.answer("🔐 2FA enabled. Enter your 2FA password:")
        elif "PHONE_CODE_INVALID" in err:
            user_login_data[uid]["otp_digits"] = ""
            await msg.answer("❌ Incorrect OTP. Use the keypad or type again:")
        elif "PHONE_CODE_EXPIRED" in err:
            await msg.answer("⛔ Code expired. Use /add_account to get a fresh one.")
            await client.disconnect()
            user_login_data.pop(uid, None)
            await state.clear()
        else:
            await msg.answer(f"❌ Login failed: <code>{e}</code>")
            await client.disconnect()
            user_login_data.pop(uid, None)
            await state.clear()
        return

    user        = await client.get_me()
    session_str = client.session.save()
    await client.disconnect()
    user_login_data.pop(uid, None)

    await save_account(uid, session_str, user.phone, user.username or "unknown")
    logger.info(f"Account {user.phone} added for user {uid}")
    await msg.answer(
        f"✅ Account <b>{user.first_name}</b> "
        f"(@{user.username or 'no username'}) added successfully!"
    )
    await state.clear()


# ── 2FA password ──────────────────────────────────────────────────────────────

@router.message(LoginState.waiting_for_password)
async def get_2fa_password(msg: types.Message, state: FSMContext):
    password = msg.text.strip()
    uid      = msg.from_user.id
    logger.info(f"User {uid} entered 2FA password")

    data = user_login_data.get(uid)
    if not data:
        await msg.answer("⚠️ Session expired. Please use /add_account again.")
        await state.clear()
        return

    client = data["client"]
    if not client.is_connected():
        try:
            await client.connect()
        except Exception:
            await msg.answer("❌ Connection lost. Use /add_account to try again.")
            user_login_data.pop(uid, None)
            await state.clear()
            return

    try:
        await client.sign_in(password=password)
        user        = await client.get_me()
        session_str = client.session.save()
        await client.disconnect()
        user_login_data.pop(uid, None)

        await save_account(uid, session_str, user.phone, user.username or "unknown")
        logger.info(f"Account {user.phone} added via 2FA for user {uid}")
        await msg.answer(f"✅ Account <b>{user.first_name}</b> added successfully!")
        await state.clear()

    except Exception as e:
        logger.error(f"2FA login failed for {uid}: {e}")
        await msg.answer("❌ Wrong password. Try again:")


# ── /my_accounts ──────────────────────────────────────────────────────────────

@router.message(Command("my_accounts"))
async def show_accounts(msg: types.Message):
    logger.info(f"User {msg.from_user.id} listing accounts")
    accounts = await get_user_accounts(msg.from_user.id)
    if not accounts:
        return await msg.answer("📭 No accounts linked yet. Use /add_account to add one.")
    lines = [
        f"📱 <code>{a['phone']}</code> | @{a.get('username', 'unknown')}"
        for a in accounts
    ]
    await msg.answer(f"🔐 <b>Your Accounts ({len(accounts)}):</b>\n\n" + "\n".join(lines))


# ── /remove_account ───────────────────────────────────────────────────────────

@router.message(Command("remove_account"))
async def remove_account_cmd(msg: types.Message, state: FSMContext):
    await state.set_state(RemoveState.waiting_for_phone)
    await msg.answer("📱 Enter the phone number of the account to remove:")


@router.message(RemoveState.waiting_for_phone)
async def get_phone_for_removal(msg: types.Message, state: FSMContext):
    phone  = msg.text.strip()
    result = await remove_account(msg.from_user.id, phone)
    logger.info(f"User {msg.from_user.id} removed account {phone}: {result}")
    await msg.answer("✅ Account removed successfully." if result else "❌ Account not found.")
    await state.clear()


# ── /add_account_session ──────────────────────────────────────────────────────

@router.message(Command("add_account_session"))
async def add_account_by_session(msg: types.Message, state: FSMContext):
    await state.set_state(AccountStates.waiting_for_session)
    await msg.answer("📋 Send your Telethon session string:")


@router.message(AccountStates.waiting_for_session)
async def session_step(msg: types.Message, state: FSMContext):
    session_str = msg.text.strip()
    uid         = msg.from_user.id

    from services.accounts import check_duplicate_account_by_session
    if await check_duplicate_account_by_session(uid, session_str):
        await msg.answer("❌ This session is already linked.")
        await state.clear()
        return

    await state.update_data(session=session_str)
    await msg.answer(
        "🌐 Enter proxy (optional):\n"
        "<code>type:host:port:username:password</code>\n\n"
        "Example: <code>socks5:127.0.0.1:1080:user:pass</code>\n\n"
        "Send <b>skip</b> to continue without proxy."
    )
    await state.set_state(AccountStates.waiting_for_proxy)


@router.message(AccountStates.waiting_for_proxy)
async def proxy_step(msg: types.Message, state: FSMContext):
    data       = await state.get_data()
    proxy_text = msg.text.strip()
    proxy      = None

    if proxy_text.lower() != "skip":
        try:
            ptype, host, port, user, pw = proxy_text.split(":")
            proxy = {
                "type":     ptype,
                "addr":     host,
                "port":     int(port),
                "username": user,
                "password": pw
            }
        except ValueError:
            await msg.answer("⚠️ Invalid proxy format. Try again or send <b>skip</b>:")
            return

    await save_account(msg.from_user.id, data["session"], "unknown", "unknown", proxy=proxy)
    logger.info(f"User {msg.from_user.id} added account via session string")
    await msg.answer("✅ Account added with proxy!" if proxy else "✅ Account added without proxy.")
    await state.clear()


__all__ = ["router"]
