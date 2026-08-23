"""
Item 10: Language selector + admin-driven auto-translation of campaign messages.
Exposed to users as a main-menu option. Admin sends original text → bot translates
to all supported languages → shows each translation one-by-one → user confirms or
edits each → confirmed translations saved to DB.
"""
import logging
from aiogram import Router, types, F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from services.translation_service import (
    translate_to_all_languages,
    translate_text,
    SUPPORTED_LANGUAGES,
)
from database import db, users_col

router  = Router()
logger  = logging.getLogger("handlers.language")


# ── FSM ───────────────────────────────────────────────────────────────────────

class TranslationStates(StatesGroup):
    waiting_for_source_text    = State()
    reviewing_translations     = State()   # one translation at a time
    editing_single_translation = State()


# ── User language preference ──────────────────────────────────────────────────

@router.callback_query(F.data == "menu_language")
async def cb_menu_language(call: types.CallbackQuery):
    await call.answer()
    b = InlineKeyboardBuilder()
    for code, label in SUPPORTED_LANGUAGES.items():
        b.row(InlineKeyboardButton(text=label, callback_data=f"set_lang:{code}"))
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    await call.message.answer(
        "🌐 <b>Choose your language</b>\n\nThis sets the language for bot messages.\n"
        "Your preference is saved and applied across sessions.",
        reply_markup=b.as_markup()
    )


@router.callback_query(F.data.startswith("set_lang:"))
async def cb_set_language(call: types.CallbackQuery):
    lang = call.data.split(":")[1]
    if lang not in SUPPORTED_LANGUAGES:
        await call.answer("Unknown language.", show_alert=True); return
    await users_col.update_one(
        {"uid": call.from_user.id},
        {"$set": {"language": lang}},
        upsert=True
    )
    label = SUPPORTED_LANGUAGES[lang]
    await call.answer(f"✅ Language set to {label}", show_alert=True)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    try:
        await call.message.edit_text(
            f"✅ Language set to <b>{label}</b>.", reply_markup=b.as_markup()
        )
    except Exception:
        await call.message.answer(
            f"✅ Language set to <b>{label}</b>.", reply_markup=b.as_markup()
        )


# ── Admin: translate campaign message ─────────────────────────────────────────

@router.callback_query(F.data == "adm_translate_message")
async def cb_translate_start(call: types.CallbackQuery, state: FSMContext):
    from config import ADMINS
    if call.from_user.id not in ADMINS:
        await call.answer("Admins only.", show_alert=True); return
    await call.answer()
    await state.set_state(TranslationStates.waiting_for_source_text)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="❌ Cancel", callback_data="adm_back"))
    await call.message.answer(
        "🌐 <b>Auto-Translation</b>\n\n"
        "Send the campaign text you want to translate.\n"
        "Premium emojis will be preserved in all translations — paste them directly.\n\n"
        "The bot will show each translation one by one for your confirmation.",
        reply_markup=b.as_markup()
    )


@router.message(TranslationStates.waiting_for_source_text)
async def step_got_source_text(msg: types.Message, state: FSMContext):
    source_text = msg.text or msg.caption or ""
    if not source_text:
        await msg.answer("⚠️ Please send text (not media without caption)."); return

    wait_msg = await msg.answer("⏳ <b>Translating to all languages...</b>")
    try:
        translations = await translate_to_all_languages(source_text)
    except Exception as e:
        await wait_msg.edit_text(f"❌ Translation failed: {e}")
        await state.clear(); return

    try: await wait_msg.delete()
    except Exception: pass

    # Store all translations + original in state for the review loop
    review_queue = [
        {"lang": code, "label": SUPPORTED_LANGUAGES[code], "text": text}
        for code, text in translations.items()
    ]
    await state.update_data(
        source_text=source_text,
        review_queue=review_queue,
        review_index=0,
        confirmed={},
    )
    await state.set_state(TranslationStates.reviewing_translations)
    await _show_next_translation(msg, state)


async def _show_next_translation(msg_or_call, state: FSMContext):
    data  = await state.get_data()
    queue = data.get("review_queue", [])
    idx   = data.get("review_index", 0)

    if idx >= len(queue):
        await _finish_review(msg_or_call, state)
        return

    entry = queue[idx]
    lang  = entry["lang"]
    label = entry["label"]
    text  = entry["text"]
    total = len(queue)

    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="✅ Confirm",    callback_data="tr_confirm"),
        InlineKeyboardButton(text="✏️ Edit",       callback_data="tr_edit"),
    )
    b.row(
        InlineKeyboardButton(text="⏭ Skip",        callback_data="tr_skip"),
        InlineKeyboardButton(text="⏹ Stop Review", callback_data="tr_stop"),
    )

    send = msg_or_call.answer if hasattr(msg_or_call, "answer") else msg_or_call.message.answer
    await send(
        f"<b>[{idx+1}/{total}] {label} (<code>{lang}</code>)</b>\n\n"
        f"{text}\n\n"
        f"<i>Tap Confirm to save, Edit to modify, or Skip to discard this language.</i>",
        reply_markup=b.as_markup()
    )


@router.callback_query(F.data == "tr_confirm", TranslationStates.reviewing_translations)
async def cb_tr_confirm(call: types.CallbackQuery, state: FSMContext):
    await call.answer("✅ Saved")
    data      = await state.get_data()
    idx       = data["review_index"]
    entry     = data["review_queue"][idx]
    confirmed = data.get("confirmed", {})
    confirmed[entry["lang"]] = entry["text"]
    await state.update_data(confirmed=confirmed, review_index=idx + 1)
    await _show_next_translation(call, state)


@router.callback_query(F.data == "tr_skip", TranslationStates.reviewing_translations)
async def cb_tr_skip(call: types.CallbackQuery, state: FSMContext):
    await call.answer("⏭ Skipped")
    data = await state.get_data()
    await state.update_data(review_index=data["review_index"] + 1)
    await _show_next_translation(call, state)


@router.callback_query(F.data == "tr_edit", TranslationStates.reviewing_translations)
async def cb_tr_edit(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    data  = await state.get_data()
    entry = data["review_queue"][data["review_index"]]
    await state.set_state(TranslationStates.editing_single_translation)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="❌ Cancel Edit", callback_data="tr_cancel_edit"))
    await call.message.answer(
        f"✏️ <b>Edit {entry['label']} translation</b>\n\n"
        f"Current:\n{entry['text']}\n\n"
        f"Send your corrected version:",
        reply_markup=b.as_markup()
    )


@router.message(TranslationStates.editing_single_translation)
async def step_edit_translation(msg: types.Message, state: FSMContext):
    new_text  = msg.text or msg.caption or ""
    if not new_text:
        await msg.answer("⚠️ Send text."); return
    data      = await state.get_data()
    idx       = data["review_index"]
    queue     = data["review_queue"]
    queue[idx]["text"] = new_text
    await state.update_data(review_queue=queue)
    await state.set_state(TranslationStates.reviewing_translations)
    await msg.answer(f"✅ Translation updated.")
    await _show_next_translation(msg, state)


@router.callback_query(F.data == "tr_cancel_edit", TranslationStates.editing_single_translation)
async def cb_cancel_edit(call: types.CallbackQuery, state: FSMContext):
    await call.answer("Cancelled")
    await state.set_state(TranslationStates.reviewing_translations)
    await _show_next_translation(call, state)


@router.callback_query(F.data == "tr_stop", TranslationStates.reviewing_translations)
async def cb_tr_stop(call: types.CallbackQuery, state: FSMContext):
    await call.answer("Stopped.")
    await _finish_review(call, state)


async def _finish_review(msg_or_call, state: FSMContext):
    data      = await state.get_data()
    confirmed = data.get("confirmed", {})
    source    = data.get("source_text", "")

    if confirmed:
        # Save all confirmed translations to DB (translations collection)
        import datetime
        await db.campaign_translations.update_one(
            {"source_hash": hash(source)},
            {"$set": {
                "source":       source,
                "translations": confirmed,
                "updated_at":   datetime.datetime.utcnow(),
            }},
            upsert=True
        )

    await state.clear()

    langs_saved = ", ".join(SUPPORTED_LANGUAGES.get(c, c) for c in confirmed)
    send = (
        msg_or_call.answer if hasattr(msg_or_call, "answer")
        else msg_or_call.message.answer
    )
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    await send(
        f"✅ <b>Translation review complete!</b>\n\n"
        f"Saved {len(confirmed)} language(s):\n{langs_saved or '(none confirmed)'}",
        reply_markup=b.as_markup()
    )
