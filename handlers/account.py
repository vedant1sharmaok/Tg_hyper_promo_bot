import logging
from aiogram import Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from api.clients.telethon_client import login_with_otp, login_with_string_session
from services.accounts import save_account, get_user_accounts, remove_account

router = Router()
logger = logging.getLogger(__name__)

# ── State definitions ────────────────────────────────────────────────────────

class AccountStates(StatesGroup):
    waiting_for_session = State()
    waiting_for_proxy   = State()

class LoginState(StatesGroup):
    waiting_for_phone    = State()
    waiting_for_otp      = State()
    waiting_for_password = State()

# FIX: separate state class for removal so it doesn't collide with LoginState
class RemoveState(StatesGroup):
    waiting_for_phone = State()

# In-memory: {user_id: {"phone": ..., "client": ..., "phone_code_hash": ...}}
user_login_data: dict = {}


# ── /add_account  (OTP flow) ─────────────────────────────────────────────────

@router.message(Command("add_account"))
async def start_login(msg: types.Message, state: FSMContext):
    await msg.answer("📱 Enter your phone number (with country code):")
    await state.set_state(LoginState.waiting_for_phone)


@router.message(LoginState.waiting_for_phone)
async def get_phone(msg: types.Message, state: FSMContext):
    phone = msg.text.strip()

    from services.accounts import check_duplicate_account
    if await check_duplicate_account(msg.from_user.id, phone):
        await msg.answer("❌ This account is already linked.")
        await state.clear()
        return

    # FIX: actually connect and call send_code_request so Telegram sends the OTP
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
        from config import API_ID, API_HASH

        client = TelegramClient(StringSession(), API_ID, API_HASH)
        await client.connect()
        sent = await client.send_code_request(phone)

        user_login_data[msg.from_user.id] = {
            "phone": phone,
            "client": client,
            "phone_code_hash": sent.phone_code_hash,
        }

        await state.set_state(LoginState.waiting_for_otp)
        await msg.answer("📩 OTP sent! Enter the code you received on Telegram:")
    except Exception as e:
        logger.error(f"send_code_request failed for {phone}: {e}")
        await msg.answer(f"❌ Failed to send OTP: {e}")
        await state.clear()


@router.message(LoginState.waiting_for_otp)
async def get_otp(msg: types.Message, state: FSMContext):
    otp = msg.text.strip()
    uid = msg.from_user.id
    data = user_login_data.get(uid)

    if not data:
        await msg.answer("⚠️ Session expired. Please use /add_account again.")
        await state.clear()
        return

    client          = data["client"]
    phone           = data["phone"]
    phone_code_hash = data["phone_code_hash"]

    try:
        await client.sign_in(phone, otp, phone_code_hash=phone_code_hash)
    except Exception as e:
        err = str(e)
        if "SessionPasswordNeeded" in err or "two-step" in err.lower():
            # FIX: don't clear state — move to password step
            await state.set_state(LoginState.waiting_for_password)
            await msg.answer("🔐 2FA is enabled. Enter your password:")
            return
        elif "PHONE_CODE_INVALID" in err:
            # FIX: keep state so user can retry
            await msg.answer("❌ Incorrect OTP. Please try again:")
            return
        else:
            logger.error(f"sign_in failed for {uid}: {e}")
            await msg.answer(f"❌ Login failed: {e}")
            await client.disconnect()
            user_login_data.pop(uid, None)
            await state.clear()
            return

    user       = await client.get_me()
    session_str = client.session.save()
    await client.disconnect()
    user_login_data.pop(uid, None)

    await save_account(uid, session_str, user.phone, user.username or "unknown")
    await msg.answer(f"✅ Account {user.first_name} added successfully!")
    # FIX: only clear state AFTER success, not in finally
    await state.clear()


@router.message(LoginState.waiting_for_password)
async def get_2fa_password(msg: types.Message, state: FSMContext):
    password = msg.text.strip()
    uid = msg.from_user.id
    data = user_login_data.get(uid)

    if not data:
        await msg.answer("⚠️ Session expired. Please use /add_account again.")
        await state.clear()
        return

    client = data["client"]
    try:
        await client.sign_in(password=password)
        user        = await client.get_me()
        session_str = client.session.save()
        await client.disconnect()
        user_login_data.pop(uid, None)
        await save_account(uid, session_str, user.phone, user.username or "unknown")
        await msg.answer(f"✅ Account {user.first_name} added successfully!")
    except Exception as e:
        logger.error(f"2FA failed for {uid}: {e}")
        await msg.answer(f"❌ Wrong password. Try again:")
        return   # keep state so user can retry password
    await state.clear()


# ── /my_accounts ─────────────────────────────────────────────────────────────

@router.message(Command("my_accounts"))
async def show_accounts(msg: types.Message):
    accounts = await get_user_accounts(msg.from_user.id)
    if not accounts:
        return await msg.answer("📭 No accounts linked yet.")
    text = "\n".join([f"📱 {a['phone']} | @{a.get('username','unknown')}" for a in accounts])
    await msg.answer(f"🔐 Your Accounts:\n{text}")


# ── /remove_account ───────────────────────────────────────────────────────────

@router.message(Command("remove_account"))
async def remove_account_cmd(msg: types.Message, state: FSMContext):
    await msg.answer("📱 Enter the phone number of the account you want to remove:")
    await state.set_state(RemoveState.waiting_for_phone)   # FIX: own state, no collision


@router.message(RemoveState.waiting_for_phone)
async def get_phone_for_removal(msg: types.Message, state: FSMContext):
    phone = msg.text.strip()
    result = await remove_account(msg.from_user.id, phone)
    await msg.answer("✅ Account removed successfully." if result else "❌ Account not found.")
    await state.clear()


# ── /add_account_session ─────────────────────────────────────────────────────

@router.message(Command("add_account_session"))
async def add_account_by_session(msg: types.Message, state: FSMContext):
    await msg.answer("📱 Send your Telethon session string:")
    await state.set_state(AccountStates.waiting_for_session)


@router.message(AccountStates.waiting_for_session)
async def session_step(msg: types.Message, state: FSMContext):
    session_str = msg.text.strip()

    from services.accounts import check_duplicate_account_by_session
    if await check_duplicate_account_by_session(msg.from_user.id, session_str):
        await msg.answer("❌ This session is already linked.")
        await state.clear()
        return

    await state.update_data(session=session_str)
    await msg.answer(
        "🌐 Enter proxy in format:\n`type:host:port:username:password`\n\n"
        "Example:\nsocks5:127.0.0.1:1080:user:pass\n\nSend `skip` to add without proxy."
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
            proxy = {"type": ptype, "addr": host, "port": int(port), "username": user, "password": pw}
        except ValueError:
            await msg.answer("⚠️ Invalid proxy format. Please try again or send `skip`.")
            return

    await save_account(msg.from_user.id, data["session"], "unknown", "unknown", proxy=proxy)
    await msg.answer("✅ Account added with proxy!" if proxy else "✅ Account added without proxy.")
    await state.clear()


__all__ = ["router"]
