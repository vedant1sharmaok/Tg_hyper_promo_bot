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

router     = Router()
CAMPAIGN_LIMIT = 5
MEDIA_DIR      = "media_cache"
os.makedirs(MEDIA_DIR, exist_ok=True)


# ── FSM States ────────────────────────────────────────────────────────────────

class CampaignWizard(StatesGroup):
    name            = State()
    text            = State()
    media           = State()
    groups          = State()
    accounts        = State()
    delay_groups    = State()
    delay_messages  = State()
    repeat_interval = State()   # NEW: how often the full cycle repeats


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


# ── Safe call.answer() ────────────────────────────────────────────────────────
# On Koyeb the network is so flaky that even call.answer() can time out.
# We wrap it in try/except so the real logic always runs regardless.

async def safe_answer(call: types.CallbackQuery, text: str = "", alert: bool = False):
    try:
        await call.answer(text, show_alert=alert)
    except Exception:
        pass  # Telegram already got the action via the DB change / task start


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


# ── Wizard ────────────────────────────────────────────────────────────────────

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
    # Acknowledge first so Telegram doesn't time out during download
    wait_msg = await msg.answer("⏳ Downloading media, please wait...")

    file_obj  = None
    extension = "bin"
    if msg.photo:
        file_obj  = msg.photo[-1]
        extension = "jpg"
    elif msg.document:
        file_obj  = msg.document
        extension = (msg.document.file_name or "file.bin").rsplit(".", 1)[-1]
    elif msg.video:
        file_obj  = msg.video
        extension = "mp4"

    local_path = None
    if file_obj:
        try:
            local_path = os.path.join(MEDIA_DIR, f"{file_obj.file_id}.{extension}")
            if not os.path.exists(local_path):
                await msg.bot.download(file_obj, destination=local_path)
            await wait_msg.edit_text(f"✅ Media saved ({extension.upper()})")
        except Exception as e:
            logger.error(f"Media download failed: {e}")
            await wait_msg.edit_text(f"⚠️ Could not save media: {e}\nContinuing without media.")
            local_path = None
    else:
        await wait_msg.edit_text("⚠️ Unrecognised media type. Continuing without media.")

    await state.update_data(media=local_path)
    await state.set_state(CampaignWizard.groups)
    await msg.answer(
        "📮 Enter target group usernames (comma-separated):\n"
        "Example: <code>@group1, group2, @group3</code>"
    )


@router.message(CampaignWizard.groups)
async def step_groups(msg: types.Message, state: FSMContext):
    groups = [g.strip().lstrip("@") for g in msg.text.replace(",", " ").split() if g.strip()]
    if not groups:
        await msg.answer("⚠️ Please enter at least one group username.")
        return

    await state.update_data(groups=groups, selected_phones=[])
    await state.set_state(CampaignWizard.accounts)
    # Defer DB work to background so handler returns instantly (avoids 60s timeout)
    asyncio.create_task(_send_account_picker(msg, state))


async def _send_account_picker(msg: types.Message, state: FSMContext):
    try:
        accounts = await get_user_accounts(msg.from_user.id)
        if not accounts:
            await msg.answer(
                "⚠️ No accounts linked yet. Use /add_account first.\n\n"
                "Defaulting to all accounts.\n"
                "⏱️ Enter delay between groups (seconds):"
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
    await safe_answer(call)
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
        pass


@router.callback_query(F.data == "acc_all", CampaignWizard.accounts)
async def acc_select_all(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call, "🌐 All accounts selected")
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
        await safe_answer(call, "⚠️ Select at least one account, or tap 'Use ALL'.", alert=True)
        return
    await safe_answer(call, f"✅ {len(selected)} account(s) confirmed")
    await state.update_data(accounts_used=",".join(selected))
    await state.set_state(CampaignWizard.delay_groups)
    try:
        await call.message.edit_text(
            f"✅ <b>{len(selected)} account(s) selected.</b>\n\n"
            "⏱️ Enter delay between groups (seconds):"
        )
    except Exception:
        pass


# ── Delay steps ───────────────────────────────────────────────────────────────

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
        await state.update_data(delay_messages=int(msg.text))
    except ValueError:
        await msg.answer("⚠️ Please enter a valid number:")
        return
    await state.set_state(CampaignWizard.repeat_interval)
    await msg.answer(
        "🔁 <b>How often should this campaign repeat?</b>\n\n"
        "Enter the interval in <b>seconds</b> between full cycles.\n\n"
        "Examples:\n"
        "  • <code>3600</code> — repeat every 1 hour\n"
        "  • <code>86400</code> — repeat every 24 hours\n"
        "  • <code>0</code> — run once and stop"
    )


@router.message(CampaignWizard.repeat_interval)
async def step_repeat_interval(msg: types.Message, state: FSMContext):
    try:
        repeat_interval = int(msg.text)
        if repeat_interval < 0:
            raise ValueError
    except ValueError:
        await msg.answer("⚠️ Please enter a valid number (0 or more seconds):")
        return

    data          = await state.get_data()
    accounts_used = data.get("accounts_used", "/all")

    campaign_id = await save_campaign(
        owner_id        = msg.from_user.id,
        name            = data["name"],
        text            = data["text"],
        media_path      = data.get("media"),
        target_groups   = data["groups"],
        accounts_used   = accounts_used,
        delay_group     = data["delay_groups"],
        delay_msg       = data["delay_messages"],
        repeat_interval = repeat_interval,
    )

    count = await count_user_campaigns(msg.from_user.id)

    if accounts_used == "/all":
        acc_summary = "🌐 All linked accounts"
    else:
        phones      = accounts_used.split(",")
        acc_summary = f"{len(phones)} account(s): " + ", ".join(f"<code>{p}</code>" for p in phones)

    if repeat_interval == 0:
        repeat_summary = "▶️ Run once then stop"
    else:
        hours   = repeat_interval // 3600
        minutes = (repeat_interval % 3600) // 60
        secs    = repeat_interval % 60
        parts   = []
        if hours:   parts.append(f"{hours}h")
        if minutes: parts.append(f"{minutes}m")
        if secs:    parts.append(f"{secs}s")
        repeat_summary = f"🔁 Repeats every {' '.join(parts)}"

    await msg.answer(
        f"✅ <b>Campaign '{data['name']}' saved and started!</b>\n\n"
        f"👤 Accounts: {acc_summary}\n"
        f"📮 Groups: {len(data['groups'])}\n"
        f"⏱️ Delay: {data['delay_groups']}s / {data['delay_messages']}s\n"
        f"{repeat_summary}\n"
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
        ri        = int(c.get("repeat_interval", 0))
        if ri == 0:
            repeat_label = "once"
        else:
            h = ri // 3600; m = (ri % 3600) // 60; s = ri % 60
            parts = []
            if h: parts.append(f"{h}h")
            if m: parts.append(f"{m}m")
            if s: parts.append(f"{s}s")
            repeat_label = f"every {' '.join(parts)}"

        text = (
            f"{icon} <b>{c['name']}</b>{media_tag}\n"
            f"Status: <code>{status}</code>  |  🔁 {repeat_label}\n"
            f"Groups: {len(groups)}  |  Accounts: {acc_label}\n"
            f"Delay: {c.get('interval_between_groups', '?')}s between groups"
        )
        await msg.answer(text, reply_markup=campaign_keyboard(cid, status))


# ── Campaign control callbacks ────────────────────────────────────────────────
# safe_answer() is used everywhere — call.answer() can timeout on slow networks
# and must never block the actual action (DB update + task cancel/start).

@router.callback_query(F.data.startswith("camp_pause:"))
async def cb_pause(call: types.CallbackQuery):
    await safe_answer(call, "⏸ Pausing...")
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
    await safe_answer(call, "⏹ Stopping...")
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
    await safe_answer(call, "▶️ Resuming...")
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
    await safe_answer(call, "🔁 Restarting...")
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
    await safe_answer(call, "🗑 Deleting...")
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
    await safe_answer(call, "📊 Loading logs...")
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
        try:
            await call.message.answer(f"⚠️ Error loading logs: {e}")
        except Exception:
            pass


# ── Internal ──────────────────────────────────────────────────────────────────

async def _set_status(campaign_id: str, new_status: str):
    from database import db
    await db.campaigns.update_one(
        {"_id": ObjectId(campaign_id)},
        {"$set": {"status": new_status}}
    )
