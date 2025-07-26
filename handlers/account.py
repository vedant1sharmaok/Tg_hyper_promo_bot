import logging
from aiogram import Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from api.clients.telethon_client import login_with_otp, login_with_string_session
from services.accounts import save_account, get_user_accounts, remove_account

router = Router()

# Set up logger
logger = logging.getLogger(__name__)

# State definitions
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

# Duplicate check function
async def check_duplicate_account(user_id: int, phone: str):
    accounts = await get_user_accounts(user_id)
    for account in accounts:
        if account['phone'] == phone:
            return True  # Account is a duplicate
    return False  # No duplicate found

# Function to remove user account
async def remove_user_account(user_id: int, phone: str):
    result = await remove_account(user_id, phone)
    if result:
        return "✅ Account removed successfully."
    else:
        return "❌ Account not found."

# Command to add account
@router.message(Command("add_account"))
async def start_login(msg: types.Message, state: FSMContext):
    await msg.answer("📱 Enter your phone number (with country code):")
    await state.set_state(LoginState.waiting_for_phone)

@router.message(LoginState.waiting_for_phone)
async def get_phone(msg: types.Message, state: FSMContext):
    phone = msg.text.strip()
    user_login_data[msg.from_user.id] = {"phone": phone}

    # Check for duplicate account
    is_duplicate = await check_duplicate_account(msg.from_user.id, phone)
    if is_duplicate:
        await msg.answer("❌ This account is already linked.")
        return

    # Send OTP request to the user
    try:
        await msg.answer("📩 Enter the OTP sent to your Telegram:")
        await state.set_state(LoginState.waiting_for_otp)
        # Triggering OTP sending (this will initiate the OTP process)
    except Exception as e:
        logger.error(f"Error sending OTP: {str(e)}")
        await msg.answer(f"❌ Failed to send OTP. Please try again later. Error: {str(e)}")

@router.message(LoginState.waiting_for_otp)
async def get_otp(msg: types.Message, state: FSMContext):
    otp = msg.text.strip()

    # Logging OTP input attempt
    logger.info(f"User {msg.from_user.id} entered OTP: {otp}")

    async def otp_input():
        return otp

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
        await msg.answer(f"✅ Account {user.first_name} added successfully.")
    except Exception as e:
        # Retry mechanism for incorrect OTP or 2FA password
        if "incorrect OTP" in str(e).lower():
            logger.error(f"Incorrect OTP entered by user {msg.from_user.id}")
            await msg.answer("❌ Incorrect OTP. Please try again.")
        elif "incorrect password" in str(e).lower():
            logger.error(f"Incorrect 2FA password entered by user {msg.from_user.id}")
            await msg.answer("❌ Incorrect 2FA password. Please try again.")
        else:
            logger.error(f"Login failed for user {msg.from_user.id}: {str(e)}")
            await msg.answer(f"❌ Failed to login: {str(e)}")
        # Allow retry for OTP if failed
        await msg.answer("📩 Enter the OTP sent to your Telegram again:")
        await state.set_state(LoginState.waiting_for_otp)
    finally:
        # Clear the state to reset the FSM
        await state.clear()

# Command to list user accounts
@router.message(Command("my_accounts"))
async def show_accounts(msg: types.Message):
    accounts = await get_user_accounts(msg.from_user.id)
    if not accounts:
        return await msg.answer("📭 No accounts linked yet.")
    text = "\n".join([f"📱 {a['phone']} | @{a.get('username', 'unknown')}" for a in accounts])
    await msg.answer(f"🔐 Your Accounts:\n{text}")

# Command to remove an account
@router.message(Command("remove_account"))
async def remove_account_cmd(msg: types.Message, state: FSMContext):
    await msg.answer("📱 Enter the phone number of the account you want to remove:")
    await state.set_state(LoginState.waiting_for_phone)

@router.message(LoginState.waiting_for_phone)
async def get_phone_for_removal(msg: types.Message, state: FSMContext):
    phone = msg.text.strip()

    # Remove the account by phone number
    result_message = await remove_user_account(msg.from_user.id, phone)
    await msg.answer(result_message)

    await state.clear()

# Command to add account by session string
@router.message(Command("add_account_session"))
async def add_account_by_session(msg: types.Message, state: FSMContext):
    await msg.answer("📱 Send your Telethon session string:")
    await state.set_state(AccountStates.waiting_for_session)

@router.message(AccountStates.waiting_for_session)
async def session_step(msg: types.Message, state: FSMContext):
    session_str = msg.text.strip()
    await state.update_data(session=session_str)
    
    # Check for duplicates before adding
    if await check_duplicate_account(msg.from_user.id, session_str):
        await msg.answer("❌ This account is already linked.")
        return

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
        except:
            return await msg.answer("⚠️ Invalid proxy format. Please try again.")

    await save_account(msg.from_user.id, data["session"], "unknown", proxy=proxy)
    await msg.answer("✅ Account added successfully with proxy!" if proxy else "✅ Account added without proxy.")
    await state.clear()

# Exporting router for inclusion in the main app
__all__ = ["router"]
        
