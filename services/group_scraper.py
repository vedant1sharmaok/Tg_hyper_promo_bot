import asyncio
import logging
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import FloodWaitError, ChatAdminRequiredError
from telethon.tl.functions.channels import JoinChannelRequest, GetFullChannelRequest
from telethon.tl.functions.contacts import SearchRequest
from telethon.tl.types import Channel, Chat, InputPeerChannel, InputPeerChat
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
        logger.info(f"search_public_groups: '{keyword}' → {len(results)} results")
    except Exception as e:
        logger.error(f"search_public_groups error: {e}")
        raise
    finally:
        await client.disconnect()
    return results


async def fetch_joined_groups(
    session_str: str,
    include_public: bool = True,
    include_private: bool = False,
) -> list:
    """
    Item 1/2/6: Fetch joined groups without requiring admin status for public groups.
    For public groups, reading dialogs doesn't need admin rights.
    For private groups, we still attempt — admin rights may be needed to *post*
    but not to *list* them.

    Returns list of '@username' for public, 't.me/+HASH' style for private
    invite-only groups where no username exists (best-effort), or the group title
    with peer_id for private groups without invite link.

    Always returns every group the account can see — caller filters by type.
    """
    client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            logger.warning("fetch_joined_groups: session not authorized")
            return []

        groups: list[dict] = []
        async for d in client.iter_dialogs():
            entity = d.entity
            # Only megagroups, legacy groups and supergroups — exclude channels
            is_group = False
            is_public = False
            username = None
            invite_link = None
            title = getattr(entity, "title", "")

            if isinstance(entity, Channel):
                # Fix 3: broadcast=True means it's a channel (one-way), not a group.
                # megagroup/gigagroup flags are supplementary — the reliable signal is
                # NOT broadcast. This catches all supergroup variants including legacy ones.
                if not getattr(entity, "broadcast", True):
                    is_group  = True
                    username  = getattr(entity, "username", None) or ""
                    is_public = bool(username)
            elif isinstance(entity, Chat):
                is_group  = True  # legacy small group — always private
                is_public = False

            if not is_group:
                continue

            if is_public and include_public:
                groups.append({
                    "type":     "public",
                    "username": "@" + username,
                    "title":    title,
                    "peer_id":  str(d.id),
                })
            elif not is_public and include_private:
                # Always include private groups — Telethon can send to peer ID directly.
                # Try to get an invite link as a bonus; fall back to peer ID string.
                invite_link = None
                try:
                    if isinstance(entity, Channel):
                        full = await client(GetFullChannelRequest(entity))
                        invite_link = getattr(full.full_chat, "invite_link", None)
                    elif isinstance(entity, Chat):
                        from telethon.tl.functions.messages import GetFullChatRequest
                        full = await client(GetFullChatRequest(entity.id))
                        invite_link = getattr(full.full_chat, "invite_link", None)
                except Exception as _e:
                    logger.debug(f"Invite link fetch failed for {title}: {_e}")
                # Use invite link if available, otherwise store numeric peer ID.
                # The dispatcher resolves both formats via Telethon get_entity().
                peer_id_str = str(d.id)
                link_val    = invite_link or peer_id_str
                groups.append({
                    "type":     "private",
                    "username": link_val,
                    "title":    title,
                    "peer_id":  peer_id_str,
                })

        logger.info(
            f"fetch_joined_groups: {len([g for g in groups if g['type']=='public'])} public, "
            f"{len([g for g in groups if g['type']=='private'])} private"
        )
        return groups
    except Exception as e:
        logger.error(f"fetch_joined_groups error: {e}")
        raise
    finally:
        await client.disconnect()


async def fetch_joined_public_groups(session_str: str) -> list:
    """
    Backwards-compatible wrapper. Returns list of '@username' strings.
    Item 1: no admin status required for public groups.
    """
    groups = await fetch_joined_groups(session_str, include_public=True, include_private=False)
    return [g["username"] for g in groups]


async def fetch_joined_private_groups(session_str: str) -> list:
    """
    Item 2: Returns private groups. Admin status needed to post but not to list.
    """
    groups = await fetch_joined_groups(session_str, include_public=False, include_private=True)
    return [g["username"] for g in groups]


async def fetch_all_joined_groups(session_str: str) -> list:
    """Item 6: Returns both public and private joined groups."""
    groups = await fetch_joined_groups(session_str, include_public=True, include_private=True)
    return [g["username"] for g in groups]


# Item 11: send all group links in fewest messages possible (4096-char chunks)
def chunk_links(links: list[str], sep: str = "\n") -> list[str]:
    """Split a list of links into message-sized chunks (≤4096 chars each)."""
    MAX = 4000  # leave buffer for formatting
    chunks: list[str] = []
    current = ""
    for link in links:
        part = (sep + link) if current else link
        if len(current) + len(part) > MAX:
            if current:
                chunks.append(current)
            current = link
        else:
            current += part
    if current:
        chunks.append(current)
    return chunks if chunks else ["(no groups found)"]


async def join_groups_with_intervals(
    session_str: str,
    groups: list,
    delay: int = 45,
) -> list:
    """
    Join public groups one by one with a delay to avoid flood limits.
    Item 13: delay is now a parameter (custom or default).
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
