import asyncio
import logging
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError
from telethon.tl.functions.channels import JoinChannelRequest
from telethon.tl.functions.contacts import SearchRequest
from config import API_ID, API_HASH

logger = logging.getLogger("services.group_scraper")


async def search_public_groups(session_str: str, keyword: str) -> list:
    """
    Search Telegram for public groups/channels matching keyword.
    Returns list of dicts: [{name, username, members}, ...]
    """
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
        logger.info(f"search_public_groups: '{keyword}' â {len(results)} results")
    except Exception as e:
        logger.error(f"search_public_groups error: {e}")
        raise
    finally:
        await client.disconnect()
    return results


async def fetch_joined_public_groups(session_str: str) -> list:
    """
    Return usernames of public groups already joined: ['@g1', '@g2', ...]
    """
    client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            logger.warning("fetch_joined_public_groups: session not authorized")
            return []

        groups = []
        async for d in client.iter_dialogs():
            if d.is_group and getattr(d.entity, "username", None):
                groups.append("@" + d.entity.username)
        logger.info(f"fetch_joined_public_groups: found {len(groups)} groups")
        return groups
    except Exception as e:
        logger.error(f"fetch_joined_public_groups error: {e}")
        raise
    finally:
        await client.disconnect()


async def join_groups_with_intervals(session_str: str, groups: list, delay: int = 45) -> list:
    """
    Join public groups one by one with a delay to avoid flood limits.
    groups can be ['@g1', 'g2', ...].
    Returns list of results: ['@g1', 'Failed:g2:Reason', 'FloodWait:g3:30s', ...]
    """
    client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    await client.connect()

    results = []
    try:
        for g in groups:
            u = g.strip().lstrip("@")
            try:
                await client(JoinChannelRequest(u))
                results.append("@" + u)
                logger.info(f"Joined group: @{u}")
            except FloodWaitError as e:
                logger.warning(f"FloodWait on @{u}: {e.seconds}s")
                results.append(f"FloodWait:{u}:{e.seconds}s")
                await asyncio.sleep(e.seconds + 3)
            except Exception as e:
                logger.error(f"Failed to join @{u}: {e.__class__.__name__}: {e}")
                results.append(f"Failed:{u}:{e.__class__.__name__}")
            await asyncio.sleep(delay)
    finally:
        await client.disconnect()

    return results
