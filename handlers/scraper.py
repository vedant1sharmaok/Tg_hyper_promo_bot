import logging
import asyncio
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from services.group_scraper import fetch_joined_public_groups, join_groups_with_intervals
from services.accounts import get_user_accounts
from telethon import TelegramClient
from telethon.sessions import StringSession
from config import API_ID, API_HASH

router = Router()
logger = logging.getLogger("handlers.scraper")


class ScraperStates(StatesGroup):
    waiting_for_keyword   = State()
    waiting_for_selection = State()
    waiting_for_join_list = State()


@router.message(Command("scrape_groups"))
async def scrape_groups(msg: types.Message, state: FSMContext, uid_override: int = None):
    uid = uid_override or msg.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        return await msg.answer("🔐 You must add an account first using /add_account")
    await state.update_data(session=accounts[0]["session_string"], _uid=uid)
    await state.set_state(ScraperStates.waiting_for_keyword)
    await msg.answer("🔎 Enter a keyword to search public groups:")


@router.message(ScraperStates.waiting_for_keyword)
async def keyword_response(msg: types.Message, state: FSMContext):
    keyword = msg.text.strip()
    data    = await state.get_data()
    session = data["session"]
    await msg.answer(f"🔍 Searching for public groups matching '<b>{keyword}</b>'...")
    try:
        groups = await _search_public_groups(session, keyword)
    except Exception as e:
        logger.error(f"search error: {e}")
        await msg.answer(f"⚠️ Error while searching: {e}")
        await state.clear()
        return
    if not groups:
        await msg.answer("❌ No public groups found for that keyword.")
        await state.clear()
        return

    text = "🔎 <b>Found Groups:</b>\n\n"
    for i, g in enumerate(groups, 1):
        text += f"{i}. <b>{g['name']}</b> — @{g['username']} — 👥 {g['members']}\n"
    text += "\nReply with group numbers (comma-separated) to save, e.g. <code>1, 3, 4</code>"

    await state.update_data(groups=groups)
    await state.set_state(ScraperStates.waiting_for_selection)
    await msg.answer(text)


@router.message(ScraperStates.waiting_for_selection)
async def select_groups(msg: types.Message, state: FSMContext):
    data   = await state.get_data()
    groups = data.get("groups", [])
    try:
        nums      = [int(n.strip()) for n in msg.text.split(",")]
        selected  = [groups[n - 1]["username"] for n in nums]
        formatted = ", ".join(f"@{u}" for u in selected)
        await msg.answer(
            f"✅ <b>Selected Groups:</b>\n\n{formatted}\n\n"
            "You can paste these directly into a campaign's group list."
        )
    except Exception:
        await msg.answer("⚠️ Invalid input. Use numbers separated by commas, e.g. <code>1, 3, 4</code>")
    finally:
        await state.clear()


@router.message(Command("groups"))
async def list_joined_groups(msg: types.Message, uid_override: int = None):
    uid = uid_override or msg.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        return await msg.answer("🔐 No accounts linked. Use /add_account first.")
    session = accounts[0]["session_string"]
    await msg.answer("⏳ Fetching joined groups...")
    try:
        groups = await fetch_joined_public_groups(session)
    except Exception as e:
        logger.error(f"fetch_joined_public_groups error: {e}")
        return await msg.answer(f"⚠️ Error: {e}")
    if not groups:
        return await msg.answer("📭 No public groups found for your account.")

    # Build all formatted group tags
    all_formatted = [g if g.startswith("@") else f"@{g}" for g in groups[:100]]

    # Send in one message if short enough, otherwise split only on Telegram's 4096 char limit
    full_text = ", ".join(all_formatted)
    header = f"👥 <b>Joined Public Groups ({len(all_formatted)}):</b>\n\n"
    combined = header + full_text

    # Telegram max message length is 4096 chars
    if len(combined) <= 4000:
        await msg.answer(combined)
    else:
        # Only split if absolutely necessary (very large list)
        await msg.answer(header)
        chunk_text = ""
        for tag in all_formatted:
            if len(chunk_text) + len(tag) + 2 > 3800:
                await msg.answer(chunk_text.rstrip(", "))
                chunk_text = tag + ", "
            else:
                chunk_text += tag + ", "
        if chunk_text:
            await msg.answer(chunk_text.rstrip(", "))

    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text="✅ Select All for Campaign",
        callback_data="scraper_select_all"
    ))
    await msg.answer("📋 Copy the @usernames above and paste them when creating a campaign:", reply_markup=builder.as_markup())


@router.callback_query(F.data == "scraper_select_all")
async def cb_scraper_select_all(call: types.CallbackQuery):
    await call.answer("✅ Copy the usernames above and paste them when creating a campaign.")


@router.message(Command("autojoin"))
async def autojoin_start(msg: types.Message, state: FSMContext, uid_override: int = None):
    uid = uid_override or msg.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        return await msg.answer("🔐 No accounts linked. Use /add_account first.")
    await state.update_data(session=accounts[0]["session_string"], _uid=uid)
    await state.set_state(ScraperStates.waiting_for_join_list)
    await msg.answer(
        "📋 Send group usernames to join (comma or newline separated):\n"
        "Example: <code>@group1, group2, @group3</code>"
    )


@router.message(ScraperStates.waiting_for_join_list)
async def autojoin_execute(msg: types.Message, state: FSMContext):
    data    = await state.get_data()
    session = data["session"]
    raw     = msg.text.replace("\n", ",")
    groups  = [g.strip() for g in raw.split(",") if g.strip()]
    if not groups:
        await msg.answer("⚠️ No valid groups provided.")
        await state.clear(); return

    await msg.answer(f"⏳ Attempting to join {len(groups)} groups (45s delay between each)...")
    try:
        results = await join_groups_with_intervals(session, groups, delay=45)
    except Exception as e:
        logger.error(f"join_groups error: {e}")
        await msg.answer(f"⚠️ Error: {e}")
        await state.clear(); return

    joined = [r for r in results if not r.startswith("Failed") and not r.startswith("FloodWait")]
    failed = [r for r in results if r.startswith("Failed") or r.startswith("FloodWait")]

    text = f"✅ Joined {len(joined)}/{len(groups)} groups.\n"
    if failed:
        text += "\n⚠️ Issues:\n" + "\n".join(failed)

    await msg.answer(text)
    await state.clear()


async def _search_public_groups(session_str: str, keyword: str) -> list:
    from telethon.tl.functions.contacts import SearchRequest
    client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    await client.connect()
    results = []
    try:
        search_result = await client(SearchRequest(q=keyword, limit=20))
        for chat in search_result.chats:
            username = getattr(chat, "username", None)
            if username:
                results.append({
                    "name":    getattr(chat, "title", username),
                    "username": username,
                    "members": getattr(chat, "participants_count", 0),
                })
    finally:
        await client.disconnect()
    return results


async def validate_group_reach(session_str: str, group_username: str) -> bool:
    client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    await client.connect()
    try:
        await client.get_entity(group_username)
        return True
    except Exception:
        return False
    finally:
        await client.disconnect()
