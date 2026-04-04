import logging
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.utils.keyboard import InlineKeyboardBuilder
from database import users_col

router = Router()
logger = logging.getLogger("handlers.user")

@router.message(Command("start"))
async def start_cmd(msg: types.Message):
    logger.info(f"User {msg.from_user.id} (@{msg.from_user.username}) sent /start")
    user = await users_col.find_one({"telegram_id": msg.from_user.id})
    if not user:
        await users_col.insert_one({
            "telegram_id": msg.from_user.id,
            "username":    msg.from_user.username,
            "language":    "en",
            "is_admin":    False,
        })
        logger.info(f"New user registered: {msg.from_user.id}")

    await msg.answer(
        "👋 <b>Welcome to TG Hyper Promo Bot!</b>\n\n"
        "Use /help to see all available commands."
    )

    # Automatically show language selector on /start
    kb = InlineKeyboardBuilder()
    kb.button(text="🇬🇧 English", callback_data="lang_en")
    kb.button(text="🇮🇳 हिन्दी",   callback_data="lang_hi")
    await msg.answer("🌐 Choose your language:", reply_markup=kb.as_markup())

@router.message(Command("help"))
async def help_cmd(msg: types.Message):
    logger.info(f"User {msg.from_user.id} requested /help")
    await msg.answer(
        "📋 <b>Available Commands</b>\n\n"
        "<b>Accounts:</b>\n"
        "/add_account — Add account via OTP\n"
        "/add_account_session — Add via session string\n"
        "/my_accounts — List linked accounts\n"
        "/remove_account — Remove an account\n\n"
        "<b>Campaigns:</b>\n"
        "/new_campaign — Create a new campaign\n"
        "/my_logs — View campaign logs\n\n"
        "<b>Tools:</b>\n"
        "/groups — View joined groups\n"
        "/autojoin — Auto-join groups\n"
        "/backup_sessions — Backup sessions\n"
        "/export_campaigns — Export campaigns\n"
    )

@router.message(Command("language"))
async def language_cmd(msg: types.Message):
    logger.info(f"User {msg.from_user.id} opened language selector")
    kb = InlineKeyboardBuilder()
    kb.button(text="🇬🇧 English", callback_data="lang_en")
    kb.button(text="🇮🇳 हिन्दी",   callback_data="lang_hi")
    await msg.answer("🌐 Choose your language:", reply_markup=kb.as_markup())

@router.callback_query(F.data.startswith("lang_"))
async def set_lang(call: types.CallbackQuery):
    lang_code = call.data.split("_")[1]
    logger.info(f"User {call.from_user.id} set language to {lang_code}")
    await users_col.update_one(
        {"telegram_id": call.from_user.id},
        {"$set": {"language": lang_code}},
        upsert=True
    )
    await call.message.edit_text("✅ Language updated.")
    await call.answer()

def register_user_handlers(dp):
    dp.include_router(router)
