import logging
from aiogram import Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from api.clients.telethon_client import login_with_otp, test_session
from services.accounts import save_account, get_user_accounts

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
    waiting_for_string_session = State()  # New state for string session input

user_login_data = {}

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

@router.message(LoginState.waiting_for_otp)
async def get_otp(msg: types.Message, state: FSMContext):
    otp = msg.text.strip()

    # Logging OTP input attempt
    logger.info(f"User {msg.from_user.id} entered OTP: {otp}")

    # Define the OTP input function
    async def otp_input():
        return otp

    # Define the 2FA password input function
    async def pass_input():
        await msg.answer("🔐 Enter your 2FA password:")
        pass_msg = await state.wait_for_message()
        return pass_msg.text.strip()

    try:
        # Attempt login with OTP and password
        session_str, user = await login_with_otp(user_login_data[msg.from_user.id]["phone"], otp_input, pass_input)

        # Save the account details
        await save_account(msg.from_user.id, session_str, user.phone, user.username or "unknown")

        # Send success message
        await msg.answer(f"✅ Account {user.first_name} added successfully. Username: @{user.username or 'unknown'}")
    except Exception as e:
        # Specific error handling for OTP or 2FA password issues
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
        # Clear the state
        await state.clear()

@router.message(Command("my_accounts"))
async def show_accounts(msg: types.Message):
    accounts = await get_user_accounts(msg.from_user.id)
    if not accounts:
        return await msg.answer("📭 No accounts linked yet.")
    text = "\n".join([f"📱 {a['phone']} | @{a.get('username', 'unknown')}" for a in accounts])
    await msg.answer(f"🔐 Your Accounts:\n{text}")

@router.message(Command("add_account_session"))
async def add_account_session(msg: types.Message, state: FSMContext):
    await state.set_state(LoginState.waiting_for_string_session)
    await msg.answer("📱 Send your Telethon session string:")

@router.message(LoginState.waiting_for_string_session)
async def session_step(msg: types.Message, state: FSMContext):
    """ Handle session string input """
    string_session = msg.text.strip()
    user_login_data[msg.from_user.id] = {"session_string": string_session}
    logger.info(f"User {msg.from_user.id} entered session string.")

    try:
        # Use the string session to connect and get user information
        user = await test_session(string_session)
        
        # Save account details
        await save_account(msg.from_user.id, string_session, user.phone, user.username or "unknown")
        
        # Send success message
        await msg.answer(f"✅ Account {user.first_name} added successfully. Username: @{user.username or 'unknown'}")
        logger.info(f"User {msg.from_user.id} added account: {user.phone} | @{user.username or 'unknown'}")

    except Exception as e:
        logger.error(f"Error logging in with session for user {msg.from_user.id}: {str(e)}")
        await msg.answer(f"❌ Failed to login with provided session: {str(e)}")
    
    finally:
        await state.clear()

@router.message(Command("add_account"))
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
    
