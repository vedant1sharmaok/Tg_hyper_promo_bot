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
        "Automate your Telegram group promotions with multiple accounts.\n\n"
        "Use /help to see all available commands."
    )

    kb = InlineKeyboardBuilder()
    kb.button(text="🇬🇧 English", callback_data="lang_en")
    kb.button(text="🇮🇳 हिन्दी",   callback_data="lang_hi")
    await msg.answer("🌐 Choose your language:", reply_markup=kb.as_markup())


@router.message(Command("help"))
async def help_cmd(msg: types.Message):
    logger.info(f"User {msg.from_user.id} requested /help")
    await msg.answer(
        "📋 <b>All Available Commands</b>\n\n"

        "━━━━━━━━━━━━━━━━━━━━\n"
        "👤 <b>Account Management</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "/add_account — Add a Telegram account via OTP\n"
        "/add_account_session — Add account via session string\n"
        "/my_accounts — List all linked accounts\n"
        "/remove_account — Remove a linked account\n"
        "/backup_sessions — Download session file backups\n\n"

        "━━━━━━━━━━━━━━━━━━━━\n"
        "📣 <b>Campaign Management</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "/new_campaign — Create and start a new promo campaign\n"
        "/my_logs — View your campaign send logs and stats\n"
        "/export_campaigns — Export your campaigns as JSON\n"
        "/import_campaigns — Import campaigns from a JSON file\n\n"

        "━━━━━━━━━━━━━━━━━━━━\n"
        "👥 <b>Group Tools</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "/groups — List public groups your account has joined\n"
        "/autojoin — Auto-join a list of groups\n\n"

        "━━━━━━━━━━━━━━━━━━━━\n"
        "🤖 <b>AI Writing Tools</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "/ai_write — Generate a promo message with AI\n"
        "/ai_translate — Translate a message to another language\n"
        "/ai_variation — Generate 3 variations of a message\n"
        "/ai_score — Check spam score of a promo message\n\n"

        "━━━━━━━━━━━━━━━━━━━━\n"
        "⚙️ <b>Settings</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "/language — Change your language\n\n"

        "━━━━━━━━━━━━━━━━━━━━\n"
        "🛠️ <b>Admin Only</b>\n"
        "━━━━━━━━━━━━━━━━━━━━\n"
        "/panel — Open admin panel\n"
        "/stats — View system statistics\n"
        "/all_logs — View latest 20 system log entries\n"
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
