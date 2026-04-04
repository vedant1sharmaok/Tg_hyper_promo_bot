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
    update_campaign_status,
    delete_campaign,
    count_user_campaigns,
)
from handlers.message import schedule_campaign
from campaign_tasks import task_registry

logger = logging.getLogger("handlers.campaign")

router = Router()

# ── Campaign limit per user (change this value to adjust the limit) ───────────
CAMPAIGN_LIMIT = 5


class CampaignWizard(StatesGroup):
    name           = State()
    text           = State()
    media          = State()
    groups         = State()
    accounts       = State()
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
            text += f"{i}. {icon} {c['name']} — <code>{c.get('status','?')}</code>\n"
        text += "\nUse /my_campaigns to manage and delete them."
        return await msg.answer(text)

    await state.set_state(CampaignWizard.name)
    await msg.answer(
        f"📛 <b>New Campaign</b> ({count}/{CAMPAIGN_LIMIT} slots used)\n\n"
        "Enter a name for this campaign:"
    )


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
    await msg.answer("📮 Enter target group usernames (comma-separated):\nExample: <code>@group1, group2</code>")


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
    await msg.answer("📮 Enter target group usernames (comma-separated):\nExample: <code>@group1, group2</code>")


@router.message(CampaignWizard.groups)
async def step_groups(msg: types.Message, state: FSMContext):
    groups = [g.strip().lstrip("@") for g in msg.text.replace(",", " ").split() if g.strip()]
    if not groups:
        await msg.answer("⚠️ Please enter at least one group username.")
        return
    await state.update_data(groups=groups)
    await state.set_state(CampaignWizard.accounts)
    await msg.answer("👤 Enter account phone numbers to use (comma-separated), or send <code>/all</code> to use all linked accounts:")


@router.message(CampaignWizard.accounts)
async def step_accounts(msg: types.Message, state: FSMContext):
    await state.update_data(accounts=msg.text.strip())
    await state.set_state(CampaignWizard.delay_groups)
    await msg.answer("⏱️ Enter delay between groups (seconds):")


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

    data = await state.get_data()
    campaign_id = await save_campaign(
        owner_id      = msg.from_user.id,
        name          = data["name"],
        text          = data["text"],
        media_path    = data.get("media"),
        target_groups = data["groups"],
        accounts_used = data["accounts"],
        delay_group   = data["delay_groups"],
        delay_msg     = delay_messages,
    )

    count = await count_user_campaigns(msg.from_user.id)
    await msg.answer(
        f"✅ <b>Campaign '{data['name']}' saved and started!</b>\n"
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
        "Tap a button to control each campaign:"
    )

    for c in campaigns:
        cid    = str(c["_id"])
        status = c.get("status", "stopped")
        icon   = status_icon(status)
        groups = c.get("target_groups", [])
        text   = (
            f"{icon} <b>{c['name']}</b>\n"
            f"Status: <code>{status}</code>\n"
            f"Groups: {len(groups)}  |  "
            f"Delay: {c.get('interval_between_groups', '?')}s\n"
        )
        await msg.answer(text, reply_markup=campaign_keyboard(cid, status))


# ── Campaign control callbacks ────────────────────────────────────────────────

@router.callback_query(F.data.startswith("camp_pause:"))
async def cb_pause(call: types.CallbackQuery):
    cid = call.data.split(":")[1]
    await update_campaign_status_by_id(cid, "paused")
    task_registry.cancel(cid)
    await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "paused"))
    await call.answer("⏸ Campaign paused.")
    logger.info(f"User {call.from_user.id} paused campaign {cid}")


@router.callback_query(F.data.startswith("camp_stop:"))
async def cb_stop(call: types.CallbackQuery):
    cid = call.data.split(":")[1]
    await update_campaign_status_by_id(cid, "stopped")
    task_registry.cancel(cid)
    await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "stopped"))
    await call.answer("⏹ Campaign stopped.")
    logger.info(f"User {call.from_user.id} stopped campaign {cid}")


@router.callback_query(F.data.startswith("camp_resume:"))
async def cb_resume(call: types.CallbackQuery):
    cid = call.data.split(":")[1]
    await update_campaign_status_by_id(cid, "active")
    task = asyncio.create_task(schedule_campaign(cid))
    task_registry.register(cid, task)
    await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "active"))
    await call.answer("▶️ Campaign resumed.")
    logger.info(f"User {call.from_user.id} resumed campaign {cid}")


@router.callback_query(F.data.startswith("camp_restart:"))
async def cb_restart(call: types.CallbackQuery):
    cid = call.data.split(":")[1]
    task_registry.cancel(cid)
    await update_campaign_status_by_id(cid, "active")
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
        f"🗑 Campaign deleted. ({count}/{CAMPAIGN_LIMIT} slots used)"
    )
    await call.answer("🗑 Deleted.")
    logger.info(f"User {call.from_user.id} deleted campaign {cid}")


@router.callback_query(F.data.startswith("camp_logs:"))
async def cb_logs(call: types.CallbackQuery):
    from database import db
    cid = call.data.split(":")[1]

    # Get campaign name first
    campaign = await db.campaigns.find_one({"_id": ObjectId(cid)})
    if not campaign:
        return await call.answer("Campaign not found.", show_alert=True)

    logs = await db.logs.find(
        {"campaign": campaign["name"], "account_owner": call.from_user.id}
    ).sort("timestamp", -1).to_list(10)

    if not logs:
        return await call.answer("No logs yet for this campaign.", show_alert=True)

    sent   = sum(1 for l in logs if l["status"] == "success")
    failed = sum(1 for l in logs if l["status"] == "failed")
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


# ── Internal helper ───────────────────────────────────────────────────────────

async def update_campaign_status_by_id(campaign_id: str, new_status: str):
    from database import db
    await db.campaigns.update_one(
        {"_id": ObjectId(campaign_id)},
        {"$set": {"status": new_status}}
    )
