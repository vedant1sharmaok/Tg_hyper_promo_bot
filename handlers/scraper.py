from aiogram import Router, types
from aiogram.filters import Command
from services.group_scraper import (
    search_public_groups,          # existing
    fetch_joined_public_groups,    # added
    join_groups_with_intervals     # added
)
from services.accounts import get_user_accounts

router = Router()

@router.message(Command("groups"))
async def cmd_groups(msg: types.Message):
    accounts = await get_user_accounts(msg.from_user.id)
    if not accounts:
        return await msg.answer("🔐 You must add an account first using /add_account")
    session = accounts[0]["session_string"]
    groups = await fetch_joined_public_groups(session)
    await msg.answer("No public groups found." if not groups else ",".join(groups))

@router.message(Command("autojoin"))
async def cmd_autojoin(msg: types.Message):
    accounts = await get_user_accounts(msg.from_user.id)
    if not accounts:
        return await msg.answer("🔐 You must add an account first using /add_account")
    session = accounts[0]["session_string"]

    # parse usernames after command
    raw = msg.text.replace("/autojoin", "").strip()
    if not raw:
        return await msg.answer("Send group usernames separated by commas or spaces. Example: @group1, @group2")
    groups = [g.strip() for g in raw.replace(",", " ").split() if g.strip()]
    results = await join_groups_with_intervals(session, groups)
    await msg.answer("Joined/Results:\n" + "\n".join(results))
    
