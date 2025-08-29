from aiogram import Router, types, F
from aiogram.fsm.context import FSMContext
from aiogram.filters import Command
from aiogram.fsm.state import StatesGroup, State
from database.db import save_campaign  # existing DB function
from handlers.message import schedule_campaign  # existing scheduler
import asyncio

router = Router()

class CampaignWizard(StatesGroup):
    name = State()
    text = State()
    media = State()
    groups = State()
    accounts = State()
    delay_groups = State()
    delay_messages = State()

@router.message(Command("new_campaign"))
async def cmd_new_campaign(msg: types.Message, state: FSMContext):
    await state.set_state(CampaignWizard.name)
    await msg.answer("📛 Enter campaign name:")

@router.message(CampaignWizard.name)
async def step_name(msg: types.Message, state: FSMContext):
    await state.update_data(name=msg.text)
    await state.set_state(CampaignWizard.text)
    await msg.answer("📝 Enter the message text:")

@router.message(CampaignWizard.text)
async def step_text(msg: types.Message, state: FSMContext):
    await state.update_data(text=msg.text)
    await state.set_state(CampaignWizard.media)
    await msg.answer("📎 Send an image/video/document for media or /skip:")

@router.message(CampaignWizard.media, F.text == "/skip")
async def step_media_skip(msg: types.Message, state: FSMContext):
    await state.update_data(media=None)
    await state.set_state(CampaignWizard.groups)
    await msg.answer("📮 Enter target group usernames separated by commas:")

@router.message(CampaignWizard.media)
async def step_media(msg: types.Message, state: FSMContext):
    # store just a file_id (works for photo/document/video)
    file_id = None
    if msg.photo:
        file_id = msg.photo[-1].file_id
    elif msg.document:
        file_id = msg.document.file_id
    elif msg.video:
        file_id = msg.video.file_id
    await state.update_data(media=file_id)
    await state.set_state(CampaignWizard.groups)
    await msg.answer("📮 Enter target group usernames separated by commas:")

@router.message(CampaignWizard.groups)
async def step_groups(msg: types.Message, state: FSMContext):
    groups = [g.strip().lstrip("@") for g in msg.text.replace(",", " ").split() if g.strip()]
    await state.update_data(groups=groups)
    await state.set_state(CampaignWizard.accounts)
    await msg.answer("👤 Enter account IDs to use (comma-separated or /all):")

@router.message(CampaignWizard.accounts)
async def step_accounts(msg: types.Message, state: FSMContext):
    await state.update_data(accounts=msg.text.strip())
    await state.set_state(CampaignWizard.delay_groups)
    await msg.answer("⏱️ Enter delay between groups (seconds):")

@router.message(CampaignWizard.delay_groups)
async def step_delay_groups(msg: types.Message, state: FSMContext):
    await state.update_data(delay_groups=int(msg.text))
    await state.set_state(CampaignWizard.delay_messages)
    await msg.answer("⏳ Enter delay between messages in a group (seconds):")

@router.message(CampaignWizard.delay_messages)
async def step_delay_messages(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    delay_messages = int(msg.text)

    campaign_id = await save_campaign(
        user_id=msg.from_user.id,
        name=data["name"],
        text=data["text"],
        media=data.get("media"),
        groups=data["groups"],                 # list of usernames (no @)
        accounts=data["accounts"],             # "/all" or "1,2,3"
        delay_groups=data["delay_groups"],
        delay_messages=delay_messages
    )

    await msg.answer("✅ Campaign saved and activated!")
    # 🚀 start immediately in background
    asyncio.create_task(schedule_campaign(campaign_id))
    await state.clear()
    
