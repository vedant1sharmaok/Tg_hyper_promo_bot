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
    chunk_links,
)
from services.join_service import join_groups, format_summary, split_round_robin
from utils.link_parser import extract_group_refs
from services.accounts import get_user_accounts
from database import pick_usable_accounts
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
    waiting_join_accounts = State()   # pick which account(s) join


@router.message(Command("scrape_groups"))
async def scrape_groups(msg: types.Message, state: FSMContext, uid_override: int = None):
    uid = uid_override or msg.from_user.id
    accounts = pick_usable_accounts(await get_user_accounts(uid))   # healthy account first
    if not accounts:
        return await msg.answer("👤 You must add an account first using /add_account")
    await state.update_data(session=accounts[0]["session_string"], _uid=uid)
    await state.set_state(ScraperStates.waiting_for_keyword)
    await msg.answer("🔍 Enter a keyword to search public groups:")


@router.message(ScraperStates.waiting_for_keyword)
async def keyword_response(msg: types.Message, state: FSMContext):
    keyword = (msg.text or "").strip()
    if not keyword:
        await msg.answer("⚠️ Send the keyword as text, or /cancel.")
        return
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
    accounts = pick_usable_accounts(await get_user_accounts(uid))   # healthy account first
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


# ── Auto-join (multi-format, multi-account) ────────────────────────────────────

AUTOJOIN_HELP = (
    "🤝 <b>Auto-Join Groups</b>\n\n"
    "Send the groups to join — any mix of these formats, separated by commas, "
    "spaces or new lines:\n\n"
    "• <code>@groupname</code> or <code>groupname</code>\n"
    "• <code>https://t.me/groupname</code> / <code>t.me/groupname</code>\n"
    "• <code>https://t.me/+AbCdEfGh...</code> (private invite)\n"
    "• <code>https://t.me/joinchat/AbCdEfGh...</code>\n"
    "• <code>tg://join?invite=AbCdEfGh...</code>\n"
    "• post links like <code>https://t.me/groupname/123</code>\n\n"
    "<i>Groups that need admin approval get a join request automatically.</i>"
)

# running jobs: uid -> (task, stop_event)
_JOBS: dict[int, tuple[asyncio.Task, asyncio.Event]] = {}


def _aj_account_kb(accounts, selected):
    b = InlineKeyboardBuilder()
    for acc in accounts:
        phone = acc.get("phone", "?")
        uname = acc.get("username", "")
        tick  = "✅" if phone in selected else "☑️"
        dead  = " ⚠️inactive" if acc.get("active") is False else ""
        label = f"{tick} {phone}" + (f" (@{uname})" if uname and uname != "unknown" else "") + dead
        b.row(InlineKeyboardButton(text=label, callback_data=f"ajacc_toggle:{phone}"))
    b.row(
        InlineKeyboardButton(text="✅ Use ALL", callback_data="ajacc_all"),
        InlineKeyboardButton(text="✔️ Confirm", callback_data="ajacc_confirm"),
    )
    b.row(InlineKeyboardButton(text="❌ Cancel", callback_data="ajcancel"))
    return b.as_markup()


@router.message(Command("autojoin"))
async def autojoin_start(msg: types.Message, state: FSMContext, uid_override: int = None):
    uid = uid_override or msg.from_user.id
    all_accounts = await get_user_accounts(uid)
    if not all_accounts:
        return await msg.answer("👤 No accounts linked. Use /add_account first.")
    accounts = pick_usable_accounts(all_accounts)        # drops accounts frozen by a plan downgrade
    if not accounts:
        return await msg.answer("🔒 All your accounts are frozen because your premium plan expired.\n"
                                "Renew your plan to use them again.")
    if uid in _JOBS and not _JOBS[uid][0].done():
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="⏹ Stop running job", callback_data="ajstop"))
        return await msg.answer("⏳ An auto-join job is already running for you.", reply_markup=b.as_markup())
    await state.clear()
    await state.update_data(_uid=uid, all_accounts=accounts, selected_phones=[])
    await state.set_state(ScraperStates.waiting_for_join_list)
    await msg.answer(AUTOJOIN_HELP)


@router.callback_query(F.data == "ajcancel")
async def autojoin_cancel(call: types.CallbackQuery, state: FSMContext):
    await call.answer("Cancelled")
    await state.clear()
    try: await call.message.edit_text("❌ Auto-join cancelled.")
    except Exception: pass


@router.callback_query(F.data == "ajstop")
async def autojoin_stop(call: types.CallbackQuery):
    job = _JOBS.get(call.from_user.id)
    if job and not job[0].done():
        job[1].set()
        await call.answer("⏹ Stopping after the current join…", show_alert=True)
    else:
        await call.answer("No job running.")


@router.message(ScraperStates.waiting_for_join_list)
async def autojoin_got_list(msg: types.Message, state: FSMContext):
    text = msg.text or msg.caption or ""
    refs = extract_group_refs(text)
    if not refs:
        await msg.answer("⚠️ I couldn't find any group in that message. Send usernames or links, "
                         "or /cancel to stop.")
        return
    joinable = [r for r in refs if r.joinable]
    skipped  = [r for r in refs if not r.joinable]
    if not joinable:
        bad = "\n".join(f"• <code>{r.raw[:60]}</code>" for r in skipped[:10])
        await msg.answer("⚠️ None of those can be joined (need a @username or an invite link):\n" + bad)
        return

    await state.update_data(join_refs=[(r.kind, r.value, r.raw) for r in refs])
    note = f"✅ Found <b>{len(joinable)}</b> group(s) to join."
    if skipped:
        note += f"\n⚠️ Ignoring {len(skipped)} unusable entr{'y' if len(skipped)==1 else 'ies'}: " + \
                ", ".join(f"<code>{r.raw[:30]}</code>" for r in skipped[:5])
    await msg.answer(note)

    data = await state.get_data()
    accounts = data.get("all_accounts", [])
    if len(accounts) == 1:
        await state.update_data(selected_phones=[accounts[0]["phone"]], join_mode="split")
        await _ask_join_interval(msg, state)
    else:
        await state.set_state(ScraperStates.waiting_join_accounts)
        await msg.answer("📱 <b>Which account(s) should join?</b>",
                         reply_markup=_aj_account_kb(accounts, []))


@router.callback_query(F.data.startswith("ajacc_toggle:"), ScraperStates.waiting_join_accounts)
async def aj_acc_toggle(call: types.CallbackQuery, state: FSMContext):
    phone = call.data.split(":", 1)[1]
    data  = await state.get_data()
    sel   = data.get("selected_phones", [])
    if phone in sel: sel.remove(phone)
    else: sel.append(phone)
    await state.update_data(selected_phones=sel)
    try: await call.message.edit_reply_markup(reply_markup=_aj_account_kb(data.get("all_accounts", []), sel))
    except Exception: pass
    await call.answer()


async def _aj_after_accounts(call: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if len(data.get("selected_phones", [])) > 1:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="🔀 Split groups across accounts", callback_data="ajmode_split"))
        b.row(InlineKeyboardButton(text="👥 Every account joins every group", callback_data="ajmode_all"))
        await call.message.answer(
            "How should the groups be shared?\n\n"
            "• <b>Split</b> — each group is joined by one account (fastest, fewer flood limits)\n"
            "• <b>Every account</b> — all selected accounts join all groups (needed if each "
            "account must post in every group)", reply_markup=b.as_markup())
    else:
        await state.update_data(join_mode="split")
        await _ask_join_interval(call.message, state)


@router.callback_query(F.data == "ajacc_all", ScraperStates.waiting_join_accounts)
async def aj_acc_all(call: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    await state.update_data(selected_phones=[a["phone"] for a in data.get("all_accounts", [])])
    await call.answer("✅ All accounts selected")
    await _aj_after_accounts(call, state)


@router.callback_query(F.data == "ajacc_confirm", ScraperStates.waiting_join_accounts)
async def aj_acc_confirm(call: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if not data.get("selected_phones"):
        await call.answer("⚠️ Select at least one account.", show_alert=True); return
    await call.answer()
    await _aj_after_accounts(call, state)


@router.callback_query(F.data.in_({"ajmode_split", "ajmode_all"}), ScraperStates.waiting_join_accounts)
async def aj_mode(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await state.update_data(join_mode="all" if call.data == "ajmode_all" else "split")
    await _ask_join_interval(call.message, state)


async def _ask_join_interval(msg, state: FSMContext):
    from database import get_setting
    default_delay = int(await get_setting("autojoin_default_delay", 45))
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text=f"✅ Use default ({default_delay}s between joins)",
                               callback_data="autojoin_default"))
    await state.set_state(ScraperStates.waiting_join_interval)
    await msg.answer(
        f"⏱ <b>Set joining interval</b>\n\n"
        f"Send a custom delay in <b>seconds</b> between each group join (min 5),\n"
        f"or tap <b>Use default ({default_delay}s)</b>.\n"
        f"<i>Longer gaps = lower risk of Telegram flood limits.</i>",
        reply_markup=b.as_markup()
    )


@router.callback_query(F.data == "autojoin_default", ScraperStates.waiting_join_interval)
async def autojoin_use_default(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    from database import get_setting
    delay = int(await get_setting("autojoin_default_delay", 45))
    await _run_autojoin(call.message, state, delay, call.from_user.id)


@router.message(ScraperStates.waiting_join_interval)
async def autojoin_custom_interval(msg: types.Message, state: FSMContext):
    try:
        delay = int((msg.text or "").strip())
        if delay < 5:
            await msg.answer("⚠️ Minimum interval is 5 seconds."); return
    except ValueError:
        await msg.answer("⚠️ Enter a number of seconds."); return
    await _run_autojoin(msg, state, delay, msg.from_user.id)


async def _run_autojoin(msg, state: FSMContext, delay: int, requester_id: int):
    from utils.link_parser import GroupRef
    from database import get_user_limits, consume_autojoin_quota
    data  = await state.get_data()
    uid   = data.get("_uid") or requester_id
    mode  = data.get("join_mode", "split")
    refs  = [GroupRef(k, v, raw) for (k, v, raw) in data.get("join_refs", [])]
    phones = set(data.get("selected_phones", []))
    accounts = [a for a in data.get("all_accounts", []) if a.get("phone") in phones]
    await state.clear()
    if not refs or not accounts:
        await msg.answer("⚠️ Nothing to do."); return

    # daily quota (plan variable "autojoin_daily")
    limits   = await get_user_limits(uid)
    joinable = [r for r in refs if r.joinable]
    wanted   = len(joinable) * (len(accounts) if mode == "all" else 1)
    granted, used = await consume_autojoin_quota(uid, wanted, limits["autojoin_daily"])
    if granted < wanted:
        if granted == 0:
            await msg.answer(
                f"🚫 <b>Daily auto-join limit reached</b> ({used}/{limits['autojoin_daily']}).\n"
                "Try again tomorrow or upgrade your plan.")
            return
        keep = granted // len(accounts) if mode == "all" else granted
        keep = max(1, keep)
        joinable = joinable[:keep]
        refs = joinable + [r for r in refs if not r.joinable]
        await msg.answer(f"⚠️ Daily limit: only the first <b>{len(joinable)}</b> group(s) will be joined today.")

    stop = asyncio.Event()
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⏹ Stop", callback_data="ajstop"))
    progress_msg = await msg.answer(
        f"⏳ Joining <b>{len(joinable)}</b> group(s) with <b>{len(accounts)}</b> account(s) "
        f"({delay}s between joins)…", reply_markup=b.as_markup())

    async def _job():
        last_edit = 0.0
        loop = asyncio.get_event_loop()

        async def progress(done, total, res):
            nonlocal last_edit
            now = loop.time()
            if now - last_edit < 6 and done != total:
                return
            last_edit = now
            icon = {"joined": "✅", "already": "♻️", "requested": "📨"}.get(res.status, "❌")
            try:
                await progress_msg.edit_text(
                    f"⏳ Joining… <b>{done}/{total}</b>\nLast: {icon} <code>{res.ref[:40]}</code>",
                    reply_markup=b.as_markup())
            except Exception:
                pass

        try:
            results, outcomes = await join_groups(accounts, refs, delay=delay, mode=mode,
                                                  progress=progress, stop=stop)
        except Exception as e:
            logger.error(f"autojoin job error: {e}", exc_info=True)
            await msg.answer(f"⚠️ Auto-join failed: {e}")
            return
        finally:
            _JOBS.pop(uid, None)
        try: await progress_msg.delete()
        except Exception: pass
        for chunk in format_summary(results, outcomes):
            await msg.answer(chunk)

    task = asyncio.create_task(_job())
    _JOBS[uid] = (task, stop)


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
