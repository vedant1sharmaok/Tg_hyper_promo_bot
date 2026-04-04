import logging
import asyncio
from aiogram import Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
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

# Persists across retries — keyed by user_id
user_login_data: dict = {}


# ── /add_account ──────────────────────────────────────────────────────────────

@router.message(Command("add_account"))
async def start_login(msg: types.Message, state: FSMContext):
    uid = msg.from_user.id

    # FIX: if user already has an active client session, clean it up first
    if uid in user_login_data:
        try:
            await user_login_data[uid]["client"].disconnect()
        except Exception:
            pass
        user_login_data.pop(uid, None)
        logger.info(f"Cleared existing session for user {uid}")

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

    await msg.answer("⏳ Connecting to Telegram and sending OTP, please wait...")

    client = None
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from telethon.network import ConnectionTcpFull
        from config import API_ID, API_HASH

        client = TelegramClient(
            StringSession(),
            API_ID,
            API_HASH,
            connection=ConnectionTcpFull,
            connection_retries=3,
            retry_delay=2,
            timeout=30,
            request_retries=3,
        )

        logger.info(f"Connecting Telethon for {phone}...")
        await client.connect()

        if not client.is_connected():
            raise Exception("Could not connect to Telegram servers.")

        logger.info(f"Connected. Sending code to {phone}...")

        sent = await asyncio.wait_for(
            client.send_code_request(phone),
            timeout=30
        )

        # FIX: store client immediately after successful send — before any await that could fail
        user_login_data[uid] = {
            "phone":           phone,
            "client":          client,
            "phone_code_hash": sent.phone_code_hash,
        }

        logger.info(f"OTP sent successfully to {phone}")
        await state.set_state(LoginState.waiting_for_otp)
        await msg.answer(
            "📩 <b>OTP sent to your Telegram!</b>\n\n"
            "⚠️ <b>Important:</b> Enter the code <b>within 2 minutes</b> or it will expire.\n\n"
            "If the code looks like <code>1 2 3 4 5</code> enter it as <code>12345</code>:"
        )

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
            "Please try again with /add_account."
        )
        await state.clear()


@router.message(LoginState.waiting_for_otp)
async def get_otp(msg: types.Message, state: FSMContext):
    otp = msg.text.strip().replace(" ", "")
    uid = msg.from_user.id
    logger.info(f"User {uid} entered OTP: {otp}")

    data = user_login_data.get(uid)
    if not data:
        await msg.answer("⚠️ Session expired. Please use /add_account again.")
        await state.clear()
        return

    client          = data["client"]
    phone           = data["phone"]
    phone_code_hash = data["phone_code_hash"]

    # FIX: reconnect if client dropped during the wait
    if not client.is_connected():
        logger.warning(f"Client disconnected for {uid}, reconnecting...")
        try:
            await client.connect()
        except Exception as e:
            logger.error(f"Reconnect failed for {uid}: {e}")
            await msg.answer("❌ Connection lost. Please use /add_account to try again.")
            user_login_data.pop(uid, None)
            await state.clear()
            return

    try:
        await client.sign_in(phone, otp, phone_code_hash=phone_code_hash)

    except Exception as e:
        err = str(e)
        if "SessionPasswordNeeded" in err or "Two-step" in err:
            await state.set_state(LoginState.waiting_for_password)
            await msg.answer("🔐 2FA is enabled. Enter your 2FA password:")
            return
        elif "PHONE_CODE_INVALID" in err:
            await msg.answer("❌ Incorrect OTP. Please try again:")
            return
        elif "PHONE_CODE_EXPIRED" in err:
            # FIX: offer to resend instead of just failing
            await msg.answer(
                "❌ OTP expired.\n\n"
                "Use /add_account to request a fresh code.\n"
                "⚠️ Make sure to enter the code quickly after receiving it."
            )
            await client.disconnect()
            user_login_data.pop(uid, None)
            await state.clear()
            return
        elif "PHONE_CODE_EMPTY" in err:
            await msg.answer("❌ Please enter the OTP code:")
            return
        else:
            logger.error(f"sign_in failed for {uid}: {e}", exc_info=True)
            await msg.answer(f"❌ Login failed: <code>{e}</code>")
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
    logger.info(f"Account {user.phone} added successfully for user {uid}")
    await msg.answer(
        f"✅ Account <b>{user.first_name}</b> "
        f"(@{user.username or 'no username'}) added successfully!"
    )
    await state.clear()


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
        except Exception as e:
            await msg.answer("❌ Connection lost. Please use /add_account to try again.")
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
