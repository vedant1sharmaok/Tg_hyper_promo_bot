import logging
from aiogram import Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from api.clients.telethon_client import login_with_otp
from services.accounts import save_account, get_user_accounts
from asyncio.exceptions import TimeoutError
from pyrogram import Client, filters

router = Router()

# Set up logger
logger = logging.getLogger(__name__)

class AccountStates(StatesGroup):
    waiting_for_session = State()
    waiting_for_proxy = State()
    waiting_for_verification = State()
    active = State()

class LoginState(StatesGroup):
    waiting_for_phone = State()
    waiting_for_otp = State()
    waiting_for_password = State()

user_login_data = {}

# Old function: add_account command and flow
@router.message(Command("add_account"))
async def start_login(msg: types.Message, state: FSMContext):
    await msg.answer("📱 Enter your phone number (with country code):")
    await state.set_state(LoginState.waiting_for_phone)

@router.message(LoginState.waiting_for_phone)
async def get_phone(msg: types.Message, state: FSMContext):
    phone = msg.text.strip()
    user_login_data[msg.from_user.id] = {"phone": phone}

    # Send OTP request to the user
    await msg.answer("📩 Enter the OTP sent to your Telegram:")

    # Use FSMContext to wait for OTP input
    await state.set_state(LoginState.waiting_for_otp)

# New OTP Flow: Using Pyrogram to handle OTP and 2FA password
@router.message(LoginState.waiting_for_otp)
async def get_otp(msg: types.Message, state: FSMContext):
    phone_number = user_login_data[msg.from_user.id]["phone"]
    otp = msg.text.strip()

    # Log the OTP input attempt
    logger.info(f"User {msg.from_user.id} entered OTP: {otp}")

    # Pyrogram Client setup (this will handle OTP)
    async def otp_input():
        return otp

    # Two-step password input function
    async def pass_input():
        await msg.answer("🔐 Enter your 2FA password:")
        pass_msg = await state.wait_for_message()
        return pass_msg.text.strip()

    try:
        # Attempt to login with OTP and password
        session_str, user = await login_with_otp(phone_number, otp_input, pass_input)

        # Save the account details to the database
        await save_account(msg.from_user.id, session_str, phone_number, user.username or "unknown")

        # Send success message
        await msg.answer(f"✅ Account {user.first_name} added successfully.")
    except Exception as e:
        # Handle OTP or 2FA errors
        if "incorrect OTP" in str(e).lower():
            logger.error(f"Incorrect OTP entered by user {msg.from_user.id}")
            await msg.answer("❌ Incorrect OTP. Please try again.")
        elif "incorrect password" in str(e).lower():
            logger.error(f"Incorrect 2FA password entered by user {msg.from_user.id}")
            await msg.answer("❌ Incorrect 2FA password. Please try again.")
        else:
            logger.error(f"Login failed for user {msg.from_user.id}: {str(e)}")
            await msg.answer(f"❌ Failed to login: {str(e)}")
    finally:
        # Clear the state after completion
        await state.clear()

# Function to show linked accounts
@router.message(Command("my_accounts"))
async def show_accounts(msg: types.Message):
    accounts = await get_user_accounts(msg.from_user.id)
    if not accounts:
        return await msg.answer("📭 No accounts linked yet.")
    text = "\n".join([f"📱 {a['phone']} | @{a.get('username', 'unknown')}" for a in accounts])
    await msg.answer(f"🔐 Your Accounts:\n{text}")

# Function to add account using session string
@router.message(Command("add_account_session"))
async def add_account_cmd(msg: types.Message, state: FSMContext):
    await state.set_state(AccountStates.waiting_for_session)
    await msg.answer("📱 Send your Telethon session string:")

@router.message(AccountStates.waiting_for_session)
async def session_step(msg: types.Message, state: FSMContext):
    await state.update_data(session=msg.text)
    await msg.answer("🌐 Enter proxy in format:\n`type:host:port:username:password`\n\nExample:\nsocks5:127.0.0.1:1080:user:pass\nSend `skip` to add without proxy.")
    await state.set_state(AccountStates.waiting_for_proxy)

@router.message(AccountStates.waiting_for_proxy)
async def proxy_step(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    proxy_text = msg.text.strip()
    proxy = None

    if proxy_text.lower() != "skip":
        try:
            ptype, host, port, user, pw = proxy_text.split(":")
            proxy = {
                "type": ptype,
                "addr": host,
                "port": int(port),
                "username": user,
                "password": pw
            }
        except Exception as e:
            logger.error(f"Error with proxy format: {e}")
            return await msg.answer("⚠️ Invalid proxy format. Please try again.")

    await accounts_col.insert_one({
        "session_string": data["session"],
        "owner_id": msg.from_user.id,
        "proxy": proxy,
        "phone": "unknown"
    })

    await msg.answer("✅ Account added successfully with proxy!" if proxy else "✅ Account added without proxy.")
    await state.clear()

__all__ = ["router"]
