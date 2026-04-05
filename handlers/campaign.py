import asyncio
import logging
import os
from aiogram import Router, types, F
from aiogram.fsm.context import FSMContext
from aiogram.filters import Command
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from bson import ObjectId

from services.campaigns import (
    save_campaign,
    get_user_campaigns,
    delete_campaign,
    count_user_campaigns,
)
from services.accounts import get_user_accounts
from handlers.message import schedule_campaign
from campaign_tasks import task_registry

logger = logging.getLogger("handlers.campaign")

router = Router()

CAMPAIGN_LIMIT = 5
MEDIA_DIR      = "media_cache"
os.makedirs(MEDIA_DIR, exist_ok=True)


# ── FSM States ────────────────────────────────────────────────────────────────

class CampaignWizard(StatesGroup):
    name           = State()
    text           = State()
    media          = State()
    groups         = State()
    accounts       = State()
    delay_groups   = State()
    delay_messages = State()


# ── UI helpers ────────────────────────────────────────────────────────────────

def status_icon(status: str) -> str:
    return {"active": "▶️", "paused": "⏸", "stopped": "⏹"}.get(status, "❓")


def campaign_keyboard(campaign_id: str, status: str) -> types.InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    cid = str(campaign_id)
    if status == "active":
        builder.row(
            InlineKeyboardButton(text="⏸ Pause",   callback_data=f"camp_pause:{cid}"),
            InlineKeyboardButton(text="⏹ Stop",    callback_data=f"camp_stop:{cid}"),
        )
    elif status == "paused":
        builder.row(
            InlineKeyboardButton(text="▶️ Resume",  callback_data=f"camp_resume:{cid}"),
            InlineKeyboardButton(text="⏹ Stop",    callback_data=f"camp_stop:{cid}"),
        )
    elif status == "stopped":
        builder.row(
            InlineKeyboardButton(text="🔁 Restart", callback_data=f"camp_restart:{cid}"),
        )
    builder.row(
        InlineKeyboardButton(text="🗑 Delete",     callback_data=f"camp_delete:{cid}"),
        InlineKeyboardButton(text="📊 Logs",       callback_data=f"camp_logs:{cid}"),
    )
    return builder.as_markup()


def account_picker_keyboard(accounts: list, selected_phones: list) -> types.InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for acc in accounts:
        phone    = acc.get("phone", "unknown")
        username = acc.get("username", "")
        checked  = "✅" if phone in selected_phones else "☑️"
        label    = f"{checked} {phone}"
        if username and username != "unknown":
            label += f" (@{username})"
        builder.row(InlineKeyboardButton(
            text=label,
            callback_data=f"acc_toggle:{phone}",
        ))
    builder.row(
        InlineKeyboardButton(text="🌐 Use ALL accounts", callback_data="acc_all"),
        InlineKeyboardButton(text="✅ Confirm",          callback_data="acc_confirm"),
    )
    return builder.as_markup()


# ── /new_campaign ─────────────────────────────────────────────────────────────

@router.message(Command("new_campaign"))
async def cmd_new_campaign(msg: types.Message, state: FSMContext):
    uid   = msg.from_user.id
    count = await count_user_campaigns(uid)

    if count >= CAMPAIGN_LIMIT:
        campaigns = await get_user_campaigns(uid)
        text = (
            f"🚫 <b>Campaign limit reached ({count}/{CAMPAIGN_LIMIT})</b>\n\n"
            "You must delete an existing campaign before creating a new one.\n\n"
            "<b>Your campaigns:</b>\n"
        )
        for i, c in enumerate(campaigns, 1):
            icon = status_icon(c.get("status", "stopped"))
            text += f"{i}. {icon} {c['name']} — <code>{c.get('status', '?')}</code>\n"
        text += "\nUse /my_campaigns to manage and delete them."
        return await msg.answer(text)

    await state.set_state(CampaignWizard.name)
    await msg.answer(
        f"📛 <b>New Campaign</b> ({count}/{CAMPAIGN_LIMIT} slots used)\n\n"
        "Enter a name for this campaign:"
    )


# ── Wizard: name / text ───────────────────────────────────────────────────────

@router.message(CampaignWizard.name)
async def step_name(msg: types.Message, state: FSMContext):
    await state.update_data(name=msg.text.strip())
    await state.set_state(CampaignWizard.text)
    await msg.answer("📝 Enter the message text to send:")


@router.message(CampaignWizard.text)
async def step_text(msg: types.Message, state: FSMContext):
    await state.update_data(text=msg.text)
    await state.set_state(CampaignWizard.media)
    await msg.answer("📎 Send an image/video/document as media, or type /skip:")


# ── Wizard: media ─────────────────────────────────────────────────────────────
# FIX: Aiogram file_id (Bot API) is NOT usable by Telethon's send_file.
# We download the file via bot and store the local path instead.

@router.message(CampaignWizard.media, F.text == "/skip")
async def step_media_skip(msg: types.Message, state: FSMContext):
    await state.update_data(media=None)
    await state.set_state(CampaignWizard.groups)
    await msg.answer(
        "📮 Enter target group usernames (comma-separated):\n"
        "Example: <code>@group1, group2, @group3</code>"
    )


@router.message(CampaignWizard.media)
async def step_media(msg: types.Message, state: FSMContext):
    # Acknowledge immediately so Telegram doesn't time out
    wait_msg = await msg.answer("⏳ Downloading media, please wait...")

    file_obj  = None
    extension = "bin"

    if msg.photo:
        file_obj  = msg.photo[-1]
        extension = "jpg"
    elif msg.document:
        file_obj  = msg.document
        extension = msg.document.file_name.rsplit(".", 1)[-1] if msg.document.file_name else "bin"
    elif msg.video:
        file_obj  = msg.video
        extension = "mp4"

    local_path = None
    if file_obj:
        try:
            local_path = os.path.join(MEDIA_DIR, f"{file_obj.file_id}.{extension}")
            if not os.path.exists(local_path):
                await msg.bot.download(file_obj, destination=local_path)
            await wait_msg.edit_text(f"✅ Media saved. ({extension.upper()})")
        except Exception as e:
            logger.error(f"Media download failed: {e}")
            await wait_msg.edit_text(f"⚠️ Could not download media: {e}\nContinuing without media.")
            local_path = None
    else:
        await wait_msg.edit_text("⚠️ Unrecognised media type. Continuing without media.")

    await state.update_data(media=local_path)
    await state.set_state(CampaignWizard.groups)
    await msg.answer(
        "📮 Enter target group usernames (comma-separated):\n"
        "Example: <code>@group1, group2, @group3</code>"
    )


# ── Wizard: groups → account picker ──────────────────────────────────────────
# FIX: answer Telegram immediately via create_task so the 60s window
# is not eaten by DB work before the first msg.answer() fires.

@router.message(CampaignWizard.groups)
async def step_groups(msg: types.Message, state: FSMContext):
    groups = [g.strip().lstrip("@") for g in msg.text.replace(",", " ").split() if g.strip()]
    if not groups:
        await msg.answer("⚠️ Please enter at least one group username.")
        return

    await state.update_data(groups=groups, selected_phones=[])
    await state.set_state(CampaignWizard.accounts)

    # Fire the slow work in background — Telegram gets its ack from the
    # state.set_state call path immediately, no 60s timeout risk.
    asyncio.create_task(_send_account_picker(msg, state))


async def _send_account_picker(msg: types.Message, state: FSMContext):
    """Background task: fetch accounts then send the picker message."""
    try:
        accounts = await get_user_accounts(msg.from_user.id)
        if not accounts:
            await msg.answer(
                "⚠️ No accounts linked yet. Use /add_account first.\n\n"
                "⏱️ Defaulting to all accounts. Enter delay between groups (seconds):"
            )
            await state.update_data(accounts_used="/all")
            await state.set_state(CampaignWizard.delay_groups)
            return

        await msg.answer(
            f"👤 <b>Select accounts to use</b> ({len(accounts)} linked):\n\n"
            "Tap each account to toggle, then tap ✅ Confirm.",
            reply_markup=account_picker_keyboard(accounts, []),
        )
    except Exception as e:
        logger.error(f"_send_account_picker error: {e}")
        await msg.answer(f"⚠️ Error loading accounts: {e}")


# ── Account picker callbacks ──────────────────────────────────────────────────

@router.callback_query(F.data.startswith("acc_toggle:"), CampaignWizard.accounts)
async def acc_toggle(call: types.CallbackQuery, state: FSMContext):
    # FIX: answer() first — always — before any await that touches DB or network
    await call.answer()

    phone    = call.data.split(":", 1)[1]
    data     = await state.get_data()
    selected = list(data.get("selected_phones", []))

    if phone in selected:
        selected.remove(phone)
    else:
        selected.append(phone)

    await state.update_data(selected_phones=selected)
    accounts = await get_user_accounts(call.from_user.id)

    try:
        await call.message.edit_reply_markup(
            reply_markup=account_picker_keyboard(accounts, selected)
        )
    except Exception:
        pass  # message unchanged — ignore Telegram "not modified" errors


@router.callback_query(F.data == "acc_all", CampaignWizard.accounts)
async def acc_select_all(call: types.CallbackQuery, state: FSMContext):
    await call.answer("🌐 All accounts selected")
    await state.update_data(accounts_used="/all", selected_phones=[])
    await state.set_state(CampaignWizard.delay_groups)
    try:
        await call.message.edit_text(
            "🌐 <b>All accounts will be used.</b>\n\n"
            "⏱️ Enter delay between groups (seconds):"
        )
    except Exception:
        pass


@router.callback_query(F.data == "acc_confirm", CampaignWizard.accounts)
async def acc_confirm(call: types.CallbackQuery, state: FSMContext):
    data     = await state.get_data()
    selected = data.get("selected_phones", [])

    if not selected:
        await call.answer("⚠️ Select at least one account, or tap 'Use ALL'.", show_alert=True)
        return

    await call.answer(f"✅ {len(selected)} account(s) confirmed")
    accounts_used = ",".join(selected)
    await state.update_data(accounts_used=accounts_used)
    await state.set_state(CampaignWizard.delay_groups)
    try:
        await call.message.edit_text(
            f"✅ <b>{len(selected)} account(s) selected.</b>\n\n"
            "⏱️ Enter delay between groups (seconds):"
        )
    except Exception:
        pass


# ── Wizard: delays → save ─────────────────────────────────────────────────────

@router.message(CampaignWizard.delay_groups)
async def step_delay_groups(msg: types.Message, state: FSMContext):
    try:
        await state.update_data(delay_groups=int(msg.text))
    except ValueError:
        await msg.answer("⚠️ Please enter a valid number:")
        return
    await state.set_state(CampaignWizard.delay_messages)
    await msg.answer("⏳ Enter delay between messages within a group (seconds):")


@router.message(CampaignWizard.delay_messages)
async def step_delay_messages(msg: types.Message, state: FSMContext):
    try:
        delay_messages = int(msg.text)
    except ValueError:
        await msg.answer("⚠️ Please enter a valid number:")
        return

    data          = await state.get_data()
    accounts_used = data.get("accounts_used", "/all")

    campaign_id = await save_campaign(
        owner_id      = msg.from_user.id,
        name          = data["name"],
        text          = data["text"],
        media_path    = data.get("media"),
        target_groups = data["groups"],
        accounts_used = accounts_used,
        delay_group   = data["delay_groups"],
        delay_msg     = delay_messages,
    )

    count = await count_user_campaigns(msg.from_user.id)

    if accounts_used == "/all":
        acc_summary = "🌐 All linked accounts"
    else:
        phones      = accounts_used.split(",")
        acc_summary = f"{len(phones)} account(s): " + ", ".join(f"<code>{p}</code>" for p in phones)

    await msg.answer(
        f"✅ <b>Campaign '{data['name']}' saved and started!</b>\n\n"
        f"👤 Accounts: {acc_summary}\n"
        f"📮 Groups: {len(data['groups'])}\n"
        f"⏱️ Delay: {data['delay_groups']}s / {delay_messages}s\n"
        f"📊 Slots used: {count}/{CAMPAIGN_LIMIT}\n\n"
        "Use /my_campaigns to manage your campaigns."
    )

    task = asyncio.create_task(schedule_campaign(str(campaign_id)))
    task_registry.register(str(campaign_id), task)
    await state.clear()


# ── /my_campaigns ─────────────────────────────────────────────────────────────

@router.message(Command("my_campaigns"))
async def my_campaigns(msg: types.Message):
    campaigns = await get_user_campaigns(msg.from_user.id)
    if not campaigns:
        return await msg.answer(
            "📭 You have no campaigns yet.\n"
            "Use /new_campaign to create one."
        )

    count = len(campaigns)
    await msg.answer(
        f"📣 <b>Your Campaigns ({count}/{CAMPAIGN_LIMIT})</b>\n"
        "Tap the buttons below to control each campaign:"
    )

    for c in campaigns:
        cid       = str(c["_id"])
        status    = c.get("status", "stopped")
        icon      = status_icon(status)
        groups    = c.get("target_groups", [])
        acc       = c.get("accounts_used", "/all")
        acc_label = "All accounts" if acc == "/all" else f"{len(acc.split(','))} account(s)"
        media_tag = " 📎" if c.get("media_path") else ""

        text = (
            f"{icon} <b>{c['name']}</b>{media_tag}\n"
            f"Status: <code>{status}</code>\n"
            f"Groups: {len(groups)}  |  Accounts: {acc_label}\n"
            f"Delay: {c.get('interval_between_groups', '?')}s between groups"
        )
        await msg.answer(text, reply_markup=campaign_keyboard(cid, status))


# ── Campaign control callbacks ─────────────────────────────────────────────────
# FIX: call.answer() fires FIRST in every callback before any DB/network work.
# This prevents the 60s Telegram timeout on slow networks (Koyeb issue).

@router.callback_query(F.data.startswith("camp_pause:"))
async def cb_pause(call: types.CallbackQuery):
    await call.answer("⏸ Pausing...")
    cid = call.data.split(":")[1]
    task_registry.cancel(cid)
    await _set_status(cid, "paused")
    try:
        await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "paused"))
    except Exception:
        pass
    logger.info(f"User {call.from_user.id} paused campaign {cid}")


@router.callback_query(F.data.startswith("camp_stop:"))
async def cb_stop(call: types.CallbackQuery):
    await call.answer("⏹ Stopping...")
    cid = call.data.split(":")[1]
    task_registry.cancel(cid)
    await _set_status(cid, "stopped")
    try:
        await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "stopped"))
    except Exception:
        pass
    logger.info(f"User {call.from_user.id} stopped campaign {cid}")


@router.callback_query(F.data.startswith("camp_resume:"))
async def cb_resume(call: types.CallbackQuery):
    await call.answer("▶️ Resuming...")
    cid  = call.data.split(":")[1]
    await _set_status(cid, "active")
    task = asyncio.create_task(schedule_campaign(cid))
    task_registry.register(cid, task)
    try:
        await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "active"))
    except Exception:
        pass
    logger.info(f"User {call.from_user.id} resumed campaign {cid}")


@router.callback_query(F.data.startswith("camp_restart:"))
async def cb_restart(call: types.CallbackQuery):
    await call.answer("🔁 Restarting...")
    cid  = call.data.split(":")[1]
    task_registry.cancel(cid)
    await _set_status(cid, "active")
    task = asyncio.create_task(schedule_campaign(cid))
    task_registry.register(cid, task)
    try:
        await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "active"))
    except Exception:
        pass
    logger.info(f"User {call.from_user.id} restarted campaign {cid}")


@router.callback_query(F.data.startswith("camp_delete:"))
async def cb_delete(call: types.CallbackQuery):
    await call.answer("🗑 Deleting...")
    cid = call.data.split(":")[1]
    task_registry.cancel(cid)
    await delete_campaign(cid)
    count = await count_user_campaigns(call.from_user.id)
    try:
        await call.message.edit_text(
            f"🗑 Campaign deleted.\n"
            f"📊 Slots used: {count}/{CAMPAIGN_LIMIT}\n\n"
            "Use /new_campaign to create a new one."
        )
    except Exception:
        pass
    logger.info(f"User {call.from_user.id} deleted campaign {cid}")


@router.callback_query(F.data.startswith("camp_logs:"))
async def cb_logs(call: types.CallbackQuery):
    # FIX: answer immediately, then do DB work in background
    await call.answer("📊 Loading logs...")
    asyncio.create_task(_send_logs(call))


async def _send_logs(call: types.CallbackQuery):
    from database import db
    try:
        cid      = call.data.split(":")[1]
        campaign = await db.campaigns.find_one({"_id": ObjectId(cid)})
        if not campaign:
            await call.message.answer("❌ Campaign not found.")
            return

        logs = await db.logs.find(
            {"campaign": campaign["name"], "account_owner": call.from_user.id}
        ).sort("timestamp", -1).to_list(10)

        if not logs:
            await call.message.answer(f"📭 No logs yet for <b>{campaign['name']}</b>.")
            return

        sent   = sum(1 for l in logs if l["status"] == "success")
        failed = sum(1 for l in logs if l["status"] != "success")
        text   = (
            f"📊 <b>Last 10 logs — {campaign['name']}</b>\n\n"
            f"✅ Sent: {sent}  ❌ Failed: {failed}\n\n"
        )
        for l in logs:
            ts   = l["timestamp"].strftime("%m-%d %H:%M")
            icon = "✅" if l["status"] == "success" else "❌"
            text += f"{icon} @{l['group']} — {ts}\n"

        await call.message.answer(text)
    except Exception as e:
        logger.error(f"_send_logs error: {e}")
        await call.message.answer(f"⚠️ Error loading logs: {e}")


# ── Internal ──────────────────────────────────────────────────────────────────

async def _set_status(campaign_id: str, new_status: str):
    from database import db
    await db.campaigns.update_one(
        {"_id": ObjectId(campaign_id)},
        {"$set": {"status": new_status}}
    )
