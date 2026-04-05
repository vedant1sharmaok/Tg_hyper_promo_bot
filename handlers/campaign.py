import asyncio
import logging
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

# ── Campaign limit per user ───────────────────────────────────────────────────
CAMPAIGN_LIMIT = 5


# ── FSM States ────────────────────────────────────────────────────────────────
class CampaignWizard(StatesGroup):
    name           = State()
    text           = State()
    media          = State()
    groups         = State()
    accounts       = State()   # shows inline account picker
    delay_groups   = State()
    delay_messages = State()


# ── Helpers ───────────────────────────────────────────────────────────────────

def status_icon(status: str) -> str:
    return {"active": "▶️", "paused": "⏸", "stopped": "⏹"}.get(status, "❓")


def campaign_keyboard(campaign_id: str, status: str) -> types.InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    cid = str(campaign_id)

    if status == "active":
        builder.row(
            InlineKeyboardButton(text="⏸ Pause",    callback_data=f"camp_pause:{cid}"),
            InlineKeyboardButton(text="⏹ Stop",     callback_data=f"camp_stop:{cid}"),
        )
    elif status == "paused":
        builder.row(
            InlineKeyboardButton(text="▶️ Resume",   callback_data=f"camp_resume:{cid}"),
            InlineKeyboardButton(text="⏹ Stop",     callback_data=f"camp_stop:{cid}"),
        )
    elif status == "stopped":
        builder.row(
            InlineKeyboardButton(text="🔁 Restart",  callback_data=f"camp_restart:{cid}"),
        )

    builder.row(
        InlineKeyboardButton(text="🗑 Delete",      callback_data=f"camp_delete:{cid}"),
        InlineKeyboardButton(text="📊 Logs",        callback_data=f"camp_logs:{cid}"),
    )
    return builder.as_markup()


def account_picker_keyboard(accounts: list, selected_phones: list) -> types.InlineKeyboardMarkup:
    """Inline keyboard showing each account as a toggle button."""
    builder = InlineKeyboardBuilder()
    for acc in accounts:
        phone    = acc.get("phone", "unknown")
        username = acc.get("username", "")
        checked  = "✅" if phone in selected_phones else "☑️"
        label    = f"{checked} {phone}"
        if username and username != "unknown":
            label += f" (@{username})"
        builder.row(InlineKeyboardButton(
            text          = label,
            callback_data = f"acc_toggle:{phone}",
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


# ── Wizard steps ──────────────────────────────────────────────────────────────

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
    file_id = None
    if msg.photo:
        file_id = msg.photo[-1].file_id
    elif msg.document:
        file_id = msg.document.file_id
    elif msg.video:
        file_id = msg.video.file_id
    await state.update_data(media=file_id)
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

    # ── Answer Telegram FIRST before any DB work to avoid timeout ────────────
    loading_msg = await msg.answer("👤 Loading your accounts...")

    await state.update_data(groups=groups, selected_phones=[])
    await state.set_state(CampaignWizard.accounts)

    uid      = msg.from_user.id
    accounts = await get_user_accounts(uid)

    if not accounts:
        await loading_msg.edit_text(
            "⚠️ No accounts linked yet.\n"
            "Defaulting to <b>all accounts</b> (none found).\n\n"
            "⏱️ Enter delay between groups (seconds):"
        )
        await state.update_data(accounts_used="/all")
        await state.set_state(CampaignWizard.delay_groups)
        return

    await loading_msg.edit_text(
        f"👤 <b>Select accounts to use</b> ({len(accounts)} linked):\n\n"
        "Tap each account to toggle it on/off.\n"
        "Then tap <b>✅ Confirm</b> to continue.",
        reply_markup=account_picker_keyboard(accounts, []),
    )


# ── Account picker callbacks ──────────────────────────────────────────────────

@router.callback_query(F.data.startswith("acc_toggle:"), CampaignWizard.accounts)
async def acc_toggle(call: types.CallbackQuery, state: FSMContext):
    phone = call.data.split(":", 1)[1]
    data  = await state.get_data()

    selected = data.get("selected_phones", [])
    if phone in selected:
        selected.remove(phone)
    else:
        selected.append(phone)

    await state.update_data(selected_phones=selected)

    uid      = call.from_user.id
    accounts = await get_user_accounts(uid)

    await call.message.edit_reply_markup(
        reply_markup=account_picker_keyboard(accounts, selected)
    )
    await call.answer()


@router.callback_query(F.data == "acc_all", CampaignWizard.accounts)
async def acc_select_all(call: types.CallbackQuery, state: FSMContext):
    await state.update_data(accounts_used="/all", selected_phones=[])
    await state.set_state(CampaignWizard.delay_groups)
    await call.message.edit_text(
        "🌐 <b>All accounts selected.</b>\n\n"
        "⏱️ Enter delay between groups (seconds):"
    )
    await call.answer("All accounts selected")


@router.callback_query(F.data == "acc_confirm", CampaignWizard.accounts)
async def acc_confirm(call: types.CallbackQuery, state: FSMContext):
    data     = await state.get_data()
    selected = data.get("selected_phones", [])

    if not selected:
        await call.answer("⚠️ Select at least one account, or tap 'Use ALL accounts'.", show_alert=True)
        return

    accounts_used = ",".join(selected)
    await state.update_data(accounts_used=accounts_used)
    await state.set_state(CampaignWizard.delay_groups)

    await call.message.edit_text(
        f"✅ <b>{len(selected)} account(s) selected.</b>\n\n"
        "⏱️ Enter delay between groups (seconds):"
    )
    await call.answer()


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
        delay_messages = int(msg.text)
    except ValueError:
        await msg.answer("⚠️ Please enter a valid number:")
        return

    data         = await state.get_data()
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

    # Show which accounts were selected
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
        "Use /my_campaigns to manage all your campaigns."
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
        cid    = str(c["_id"])
        status = c.get("status", "stopped")
        icon   = status_icon(status)
        groups = c.get("target_groups", [])
        acc    = c.get("accounts_used", "/all")
        acc_label = "All accounts" if acc == "/all" else f"{len(acc.split(','))} account(s)"

        text = (
            f"{icon} <b>{c['name']}</b>\n"
            f"Status: <code>{status}</code>\n"
            f"Groups: {len(groups)}  |  Accounts: {acc_label}\n"
            f"Delay: {c.get('interval_between_groups', '?')}s between groups"
        )
        await msg.answer(text, reply_markup=campaign_keyboard(cid, status))


# ── Campaign control callbacks ────────────────────────────────────────────────

@router.callback_query(F.data.startswith("camp_pause:"))
async def cb_pause(call: types.CallbackQuery):
    cid = call.data.split(":")[1]
    await _set_status(cid, "paused")
    task_registry.cancel(cid)
    await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "paused"))
    await call.answer("⏸ Campaign paused.")
    logger.info(f"User {call.from_user.id} paused campaign {cid}")


@router.callback_query(F.data.startswith("camp_stop:"))
async def cb_stop(call: types.CallbackQuery):
    cid = call.data.split(":")[1]
    await _set_status(cid, "stopped")
    task_registry.cancel(cid)
    await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "stopped"))
    await call.answer("⏹ Campaign stopped.")
    logger.info(f"User {call.from_user.id} stopped campaign {cid}")


@router.callback_query(F.data.startswith("camp_resume:"))
async def cb_resume(call: types.CallbackQuery):
    cid = call.data.split(":")[1]
    await _set_status(cid, "active")
    task = asyncio.create_task(schedule_campaign(cid))
    task_registry.register(cid, task)
    await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "active"))
    await call.answer("▶️ Campaign resumed.")
    logger.info(f"User {call.from_user.id} resumed campaign {cid}")


@router.callback_query(F.data.startswith("camp_restart:"))
async def cb_restart(call: types.CallbackQuery):
    cid = call.data.split(":")[1]
    task_registry.cancel(cid)
    await _set_status(cid, "active")
    task = asyncio.create_task(schedule_campaign(cid))
    task_registry.register(cid, task)
    await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "active"))
    await call.answer("🔁 Campaign restarted.")
    logger.info(f"User {call.from_user.id} restarted campaign {cid}")


@router.callback_query(F.data.startswith("camp_delete:"))
async def cb_delete(call: types.CallbackQuery):
    cid = call.data.split(":")[1]
    task_registry.cancel(cid)
    await delete_campaign(cid)
    count = await count_user_campaigns(call.from_user.id)
    await call.message.edit_text(
        f"🗑 Campaign deleted.\n"
        f"📊 Slots used: {count}/{CAMPAIGN_LIMIT}\n\n"
        "Use /new_campaign to create a new one."
    )
    await call.answer("🗑 Deleted.")
    logger.info(f"User {call.from_user.id} deleted campaign {cid}")


@router.callback_query(F.data.startswith("camp_logs:"))
async def cb_logs(call: types.CallbackQuery):
    from database import db
    cid      = call.data.split(":")[1]
    campaign = await db.campaigns.find_one({"_id": ObjectId(cid)})
    if not campaign:
        return await call.answer("Campaign not found.", show_alert=True)

    logs = await db.logs.find(
        {"campaign": campaign["name"], "account_owner": call.from_user.id}
    ).sort("timestamp", -1).to_list(10)

    if not logs:
        return await call.answer("No logs yet for this campaign.", show_alert=True)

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
    await call.answer()


# ── Internal ──────────────────────────────────────────────────────────────────

async def _set_status(campaign_id: str, new_status: str):
    from database import db
    await db.campaigns.update_one(
        {"_id": ObjectId(campaign_id)},
        {"$set": {"status": new_status}}
    )
