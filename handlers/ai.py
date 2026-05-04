import logging
from aiogram import Router, types
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from services.ai_tools import generate_promo, translate_text, generate_variations, basic_spam_score

router = Router()
logger = logging.getLogger("handlers.ai")

# FIX: original had nested @router.message() INSIDE command handlers
# This registered a global catch-all that intercepted ALL messages bot-wide
# and is THE ROOT CAUSE the bot was not responding to any command.
# Fixed by using proper FSM states instead.

class AIStates(StatesGroup):
    waiting_for_topic       = State()
    waiting_for_translation = State()
    waiting_for_variation   = State()
    waiting_for_spam_check  = State()

@router.message(Command("ai_write"))
async def ai_writer(msg: types.Message, state: FSMContext):
    logger.info(f"User {msg.from_user.id} started ai_write")
    await state.set_state(AIStates.waiting_for_topic)
    await msg.answer("🧠 What's your promo topic?")

@router.message(AIStates.waiting_for_topic)
async def receive_topic(msg: types.Message, state: FSMContext):
    topic = msg.text.strip()
    logger.info(f"User {msg.from_user.id} generating promo for: {topic[:50]}")
    await msg.answer("⚙️ Generating...")
    try:
        text = await generate_promo(topic)
        await msg.answer(f"✅ Here's a promo:\n\n{text}")
    except Exception as e:
        logger.error(f"generate_promo failed: {e}")
        await msg.answer(f"❌ AI error: {e}")
    await state.clear()

@router.message(Command("ai_translate"))
async def ai_translate(msg: types.Message, state: FSMContext):
    logger.info(f"User {msg.from_user.id} started ai_translate")
    await state.set_state(AIStates.waiting_for_translation)
    await msg.answer("🌐 Send message in format:\n<code>TargetLanguage\nYour text here</code>")

@router.message(AIStates.waiting_for_translation)
async def receive_translation(msg: types.Message, state: FSMContext):
    parts = msg.text.strip().split("\n", 1)
    if len(parts) < 2:
        await msg.answer("⚠️ Format: first line = language, second line = text")
        return
    lang, text = parts[0].strip(), parts[1].strip()
    logger.info(f"User {msg.from_user.id} translating to {lang}")
    try:
        translated = await translate_text(text, lang)
        await msg.answer(f"🈶 Translated:\n\n{translated}")
    except Exception as e:
        logger.error(f"translate_text failed: {e}")
        await msg.answer(f"❌ Translation error: {e}")
    await state.clear()

@router.message(Command("ai_variation"))
async def ai_variation(msg: types.Message, state: FSMContext):
    logger.info(f"User {msg.from_user.id} started ai_variation")
    await state.set_state(AIStates.waiting_for_variation)
    await msg.answer("🔁 Send a message to generate 3 variations:")

@router.message(AIStates.waiting_for_variation)
async def receive_var(msg: types.Message, state: FSMContext):
    base = msg.text.strip()
    logger.info(f"User {msg.from_user.id} generating variations")
    try:
        variations = await generate_variations(base)
        await msg.answer(f"🔁 Variations:\n\n{variations}")
    except Exception as e:
        logger.error(f"generate_variations failed: {e}")
        await msg.answer(f"❌ AI error: {e}")
    await state.clear()

@router.message(Command("ai_score"))
async def ai_score(msg: types.Message, state: FSMContext):
    logger.info(f"User {msg.from_user.id} started ai_score")
    await state.set_state(AIStates.waiting_for_spam_check)
    await msg.answer("🧪 Send a promo message to check spam score:")

@router.message(AIStates.waiting_for_spam_check)
async def spam_check(msg: types.Message, state: FSMContext):
    text = msg.text.strip()
    score, words = basic_spam_score(text)
    logger.info(f"User {msg.from_user.id} spam score: {score}/7")
    await msg.answer(f"📊 Spam Score: {score}/7\nTrigger words: {', '.join(words) or 'none'}")
    await state.clear()


async def handle_ai_inline(call: types.CallbackQuery, state: FSMContext):
    """Handle AI tool buttons from the inline menu."""
    action = call.data  # ai_write, ai_translate, ai_variation, ai_score
    prompts = {
        "ai_write":     ("waiting_for_topic",       AIStates.waiting_for_topic,       "🧠 What's your promo topic?"),
        "ai_translate": ("waiting_for_translation", AIStates.waiting_for_translation, "🌐 Send: first line = target language, rest = your text."),
        "ai_variation": ("waiting_for_variation",   AIStates.waiting_for_variation,   "🔁 Send a message to generate 3 variations:"),
        "ai_score":     ("waiting_for_spam_check",  AIStates.waiting_for_spam_check,  "🧪 Send a promo message to check its spam score:"),
    }
    if action not in prompts:
        await call.answer("Unknown AI action.", show_alert=True)
        return
    _, new_state, prompt = prompts[action]
    await state.set_state(new_state)
    await call.message.answer(prompt)
