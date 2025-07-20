import logging
from aiogram import Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.types import InlineKeyboardMarkup, InlineKeyboardButton
from api.clients.telethon_client import login_with_otp
from services.accounts import save_account, get_user_accounts

# Set up logger
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

router = Router()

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

# Command to start the login process
@router.message(Command("add_account"))
async def start_login(msg: types.Message, state: FSMContext):
    logger.info(f"User {msg.from_user.id} initiated the login process.")
    await msg.answer("📱 Enter your phone number (with country code):")
    await state.set_state(LoginState.waiting_for_phone)

# Handle phone number input
@router.message(LoginState.waiting_for_phone)
async def get_phone(msg: types.Message, state: FSMContext):
    phone = msg.text.strip()
    user_login_data[msg.from_user.id] = {"phone": phone}
    logger.info(f"User {msg.from_user.id} entered phone number: {phone}")

    # Send OTP request to the user
    await msg.answer("📩 Enter the OTP sent to your Telegram:")
    await state.set_state(LoginState.waiting_for_otp)

# Handle OTP input
@router.message(LoginState.waiting_for_otp)
async def get_otp(msg: types.Message, state: FSMContext):
    otp = msg.text.strip()
    phone_number = user_login_data[msg.from_user.id]["phone"]

    logger.info(f"User {msg.from_user.id} entered OTP: {otp}")

    async def otp_input():
        return otp

    async def pass_input():
        await msg.answer("🔐 Enter your 2FA password:")
        pass_msg = await state.wait_for_message()
        return pass_msg.text.strip()

    try:
        # Attempt login with OTP and password
        session_str, user = await login_with_otp(phone_number, otp_input, pass_input)

        # Save the account details to the database
        await save_account(msg.from_user.id, session_str, phone_number, user.username or "unknown")

        # Send success message
        await msg.answer(f"✅ Account {user.first_name} added successfully.")
        logger.info(f"User {msg.from_user.id} successfully added account with phone: {phone_number}.")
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

# Command to show the accounts linked to the user
@router.message(Command("my_accounts"))
async def show_accounts(msg: types.Message):
    accounts = await get_user_accounts(msg.from_user.id)
    if not accounts:
        return await msg.answer("📭 No accounts linked yet.")
    text = "\n".join([f"📱 {a['phone']} | @{a.get('username', 'unknown')}" for a in accounts])
    await msg.answer(f"🔐 Your Accounts:\n{text}")

# Command to add Telethon session string
@router.message(Command("add_account_session"))
async def add_account_session(msg: types.Message, state: FSMContext):
    logger.info(f"User {msg.from_user.id} started adding account via session string.")
    await state.set_state(AccountStates.waiting_for_session)
    await msg.answer("📱 Send your Telethon session string:")

# Handle session string input
@router.message(AccountStates.waiting_for_session)
async def session_step(msg: types.Message, state: FSMContext):
    logger.info(f"User {msg.from_user.id} entered session string.")
    await state.update_data(session=msg.text)
    
    # Add the 'Skip' button for proxy configuration
    keyboard = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="Skip Proxy", callback_data="skip_proxy")],
        [InlineKeyboardButton(text="Add Proxy", callback_data="add_proxy")]
    ])
    
    await msg.answer(
        "🌐 Enter proxy in format:\n`type:host:port:username:password`\n\nExample:\nsocks5:127.0.0.1:1080:user:pass\nSend `skip` to add without proxy.",
        reply_markup=keyboard
    )
    await state.set_state(AccountStates.waiting_for_proxy)

# Handle the proxy input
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

    await save_account(msg.from_user.id, data["session"], "unknown", "unknown")

    await msg.answer("✅ Account added successfully with proxy!" if proxy else "✅ Account added without proxy.")
    await state.clear()

# Callback for "skip_proxy"
@router.callback_query(lambda c: c.data == "skip_proxy")
async def skip_proxy(c: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await save_account(c.from_user.id, data["session"], "unknown", "unknown")
    await c.message.answer("✅ Account added without proxy.")
    await state.clear()

# Callback for "add_proxy"
@router.callback_query(lambda c: c.data == "add_proxy")
async def add_proxy(c: types.CallbackQuery, state: FSMContext):
    await c.message.answer("Please enter the proxy in the format `type:host:port:username:password`.")
    await state.set_state(AccountStates.waiting_for_proxy)

__all__ = ["router"]
    
