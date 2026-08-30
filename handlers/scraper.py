import logging
import asyncio
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from services.group_scraper import (
    fetch_joined_public_groups,
    join_groups_with_intervals,
    chunk_links,
)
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
    waiting_join_interval = State()   # Item 13: custom interval


@router.message(Command("scrape_groups"))
async def scrape_groups(msg: types.Message, state: FSMContext, uid_override: int = None):
    uid = uid_override or msg.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        return await msg.answer("👤 You must add an account first using /add_account")
    await state.update_data(session=accounts[0]["session_string"], _uid=uid)
    await state.set_state(ScraperStates.waiting_for_keyword)
    await msg.answer("🔍 Enter a keyword to search public groups:")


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

    text = "📋 <b>Found Groups:</b>\n\n"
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
        nums     = [int(n.strip()) for n in msg.text.split(",")]
        selected = [groups[n - 1]["username"] for n in nums]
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
    """
    Item 11: Send all joined public group links in as few messages as possible.
    Chunks at 4000 chars, not 10-per-message.
    """
    uid = uid_override or msg.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        return await msg.answer("👤 No accounts linked. Use /add_account first.")
    session = accounts[0]["session_string"]
    wait_msg = await msg.answer("⏳ Fetching all joined public groups...")
    try:
        groups = await fetch_joined_public_groups(session)
    except Exception as e:
        logger.error(f"fetch_joined_public_groups error: {e}")
        try: await wait_msg.delete()
        except Exception: pass
        return await msg.answer(f"⚠️ Error: {e}")

    try: await wait_msg.delete()
    except Exception: pass

    if not groups:
        return await msg.answer("😔 No public groups found for your account.")

    # Ensure @-prefix on every link
    links = [g if g.startswith("@") else f"@{g}" for g in groups]

    # Fix 2: comma-separated format, chunked into fewest messages
    chunks = chunk_links(links, sep=", ")
    total  = len(links)

    await msg.answer(f"📋 <b>Joined Public Groups — {total} total</b>")
    for i, chunk in enumerate(chunks, 1):
        header = f"<b>Part {i}/{len(chunks)}:</b>\n" if len(chunks) > 1 else ""
        await msg.answer(header + chunk)

    # Offer select-all button — no trailing text message
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(
        text="✅ Use all for campaign",
        callback_data="scraper_select_all"
    ))
    await msg.answer("✅ Use the usernames above for your campaign:", reply_markup=builder.as_markup())


@router.callback_query(F.data == "scraper_select_all")
async def cb_scraper_select_all(call: types.CallbackQuery):
    await call.answer("✅ Copy the usernames above and paste them when creating a campaign.")


# ── Auto-join with custom interval (Item 13) ───────────────────────────────────

@router.message(Command("autojoin"))
async def autojoin_start(msg: types.Message, state: FSMContext, uid_override: int = None):
    uid = uid_override or msg.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        return await msg.answer("👤 No accounts linked. Use /add_account first.")
    await state.update_data(session=accounts[0]["session_string"], _uid=uid)
    await state.set_state(ScraperStates.waiting_for_join_list)
    await msg.answer(
        "📋 Send group usernames to join (comma or newline separated):\n"
        "Example: <code>@group1, group2, @group3</code>"
    )


@router.message(ScraperStates.waiting_for_join_list)
async def autojoin_got_list(msg: types.Message, state: FSMContext):
    raw    = msg.text.replace("\n", ",")
    groups = [g.strip() for g in raw.split(",") if g.strip()]
    if not groups:
        await msg.answer("⚠️ No valid groups provided.")
        await state.clear()
        return
    await state.update_data(join_groups=groups)

    # Item 13: ask for custom interval or use admin default
    from database import get_setting
    default_delay = int(await get_setting("autojoin_default_delay", 45))
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(
        text=f"✅ Use default ({default_delay}s between joins)",
        callback_data="autojoin_default"
    ))
    await state.set_state(ScraperStates.waiting_join_interval)
    await msg.answer(
        f"⏱ <b>Set joining interval</b>\n\n"
        f"Send a custom delay in <b>seconds</b> between each group join,\n"
        f"or tap <b>Use default ({default_delay}s)</b>:",
        reply_markup=b.as_markup()
    )


@router.callback_query(F.data == "autojoin_default", ScraperStates.waiting_join_interval)
async def autojoin_use_default(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from database import get_setting
    delay = int(await get_setting("autojoin_default_delay", 45))
    await _run_autojoin(call.message, state, delay)


@router.message(ScraperStates.waiting_join_interval)
async def autojoin_custom_interval(msg: types.Message, state: FSMContext):
    try:
        delay = int(msg.text.strip())
        if delay < 5:
            await msg.answer("⚠️ Minimum interval is 5 seconds."); return
    except ValueError:
        await msg.answer("⚠️ Enter a number of seconds."); return
    await _run_autojoin(msg, state, delay)


async def _run_autojoin(msg, state: FSMContext, delay: int):
    data    = await state.get_data()
    session = data.get("session", "")
    groups  = data.get("join_groups", [])
    await state.clear()
    if not groups:
        await msg.answer("⚠️ No groups in queue."); return
    await msg.answer(f"⏳ Joining {len(groups)} groups ({delay}s between each)...")
    try:
        results = await join_groups_with_intervals(session, groups, delay=delay)
    except Exception as e:
        logger.error(f"join_groups error: {e}")
        await msg.answer(f"⚠️ Error: {e}")
        return

    joined = [r for r in results if not r.startswith("Failed") and not r.startswith("FloodWait")]
    failed = [r for r in results if r.startswith("Failed") or r.startswith("FloodWait")]

    text = f"✅ Joined {len(joined)}/{len(groups)} groups.\n"
    if failed:
        text += "\n⚠️ Issues:\n" + "\n".join(failed)

    await msg.answer(text)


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
                    "name":     getattr(chat, "title", username),
                    "username": username,
                    "members":  getattr(chat, "participants_count", 0),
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
