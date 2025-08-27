import asyncio
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from telethon.tl.functions.channels import JoinChannelRequest
from config import API_ID, API_HASH

async def fetch_joined_public_groups(session_str):
    """
    Return usernames of public groups already joined: ['@g1','@g2',...]
    """
    client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        return []

    groups = []
    async for d in client.iter_dialogs():
        if d.is_group and getattr(d.entity, "username", None):
            groups.append("@" + d.entity.username)
    await client.disconnect()
    return groups

async def join_groups_with_intervals(session_str, groups, delay: int = 45):
    """
    Join public groups not already joined, spacing requests to avoid limits.
    groups can be ['@g1','g2',...]; returns ['@g1','Failed:g2:Reason', ...]
    """
    client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    await client.connect()

    results = []
    for g in groups:
        u = g.strip().lstrip("@")
        try:
            await client(JoinChannelRequest(u))
            results.append("@" + u)
        except FloodWaitError as e:
            results.append(f"FloodWait:{u}:{e.seconds}s")
            await asyncio.sleep(e.seconds + 3)
        except Exception as e:
            results.append(f"Failed:{u}:{e.__class__.__name__}")
        await asyncio.sleep(delay)

    await client.disconnect()
    return results
    
