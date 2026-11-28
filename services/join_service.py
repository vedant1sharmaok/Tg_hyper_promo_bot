"""
services/join_service.py — joining groups/channels with Telethon user accounts.

What was wrong with the old implementation (services/group_scraper.py):
  • it only called JoinChannelRequest(<string>) – that works for @usernames but
    fails for invite links (t.me/+HASH, joinchat/HASH, tg://join?invite=HASH)
  • "@name", "https://t.me/name", "t.me/name" ... were not normalised
  • a session that is dead/unauthorised was never detected, so every group just
    failed with a cryptic "Failed:name:ErrorName"
  • "already a member", "join request sent", "too many groups joined",
    "invite expired", "banned" etc. all looked the same
  • only the first linked account was ever used

This module gives every group a clear result (joined / already / requested /
failed + human reason), supports every link format (see utils/link_parser.py),
can spread the work over several accounts, honours FloodWait and marks dead
accounts inactive.
"""
from __future__ import annotations
from utils.tg_connect import make_client

import asyncio
import logging
import random
from collections import deque
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

import telethon.errors as tge
from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.tl.functions.channels import GetParticipantRequest, JoinChannelRequest
from telethon.tl.functions.messages import CheckChatInviteRequest, ImportChatInviteRequest
from telethon.tl.types import ChatInviteAlready, InputPeerChannel, InputPeerChat, InputPeerUser

from config import API_ID, API_HASH
from utils.link_parser import GroupRef, extract_group_refs

logger = logging.getLogger("services.join_service")

MIN_DELAY = 5
MAX_AUTO_WAIT = 600          # a FloodWait longer than this stops the account instead of sleeping


def _E(name: str):
    """Resolve a telethon error class by name; fall back to a never-raised dummy."""
    return getattr(tge, name, type(name, (Exception,), {}))


FloodWaitError            = _E("FloodWaitError")
UserAlreadyParticipant    = _E("UserAlreadyParticipantError")
InviteRequestSent         = _E("InviteRequestSentError")
InviteExpired             = _E("InviteHashExpiredError")
InviteInvalid             = (_E("InviteHashInvalidError"), _E("InviteHashEmptyError"))
UsernameMissing           = (_E("UsernameNotOccupiedError"), _E("UsernameInvalidError"))
ChannelPrivate            = _E("ChannelPrivateError")
TooManyChannels           = (_E("ChannelsTooMuchError"), _E("UserChannelsTooMuchError"))
UserBanned                = _E("UserBannedInChannelError")
UserKicked                = _E("UserKickedError")
PeerInvalid               = (_E("ChannelInvalidError"), _E("ChatInvalidError"), _E("PeerIdInvalidError"))
UsersTooMuch              = _E("UsersTooMuchError")
UserNotParticipant        = _E("UserNotParticipantError")
PeerFlood                 = _E("PeerFloodError")
DEAD_SESSION_ERRORS = tuple(_E(n) for n in (
    "AuthKeyUnregisteredError", "SessionRevokedError", "SessionExpiredError",
    "UserDeactivatedError", "UserDeactivatedBanError", "AuthKeyDuplicatedError",
    "AuthKeyInvalidError",
))


@dataclass
class JoinResult:
    ref: str                 # what the user asked for (canonical)
    status: str              # joined | already | requested | failed | invalid | unsupported | skipped
    detail: str = ""
    account: str = ""        # phone of the account that handled it


@dataclass
class AccountOutcome:
    phone: str
    usable: bool = True
    reason: str = ""
    results: list[JoinResult] = field(default_factory=list)


ProgressCB = Callable[[int, int, JoinResult], Awaitable[None]]


# ── error translation ────────────────────────────────────────────────────────

def describe_error(e: Exception) -> tuple[str, str]:
    """Map a Telethon exception to (status, human readable reason)."""
    if isinstance(e, UserAlreadyParticipant):
        return "already", "already a member"
    if isinstance(e, InviteRequestSent):
        return "requested", "join request sent — waiting for admin approval"
    if isinstance(e, InviteExpired):
        return "failed", "invite link expired or revoked"
    if isinstance(e, InviteInvalid):
        return "failed", "invite link is invalid"
    if isinstance(e, UsernameMissing):
        return "failed", "username doesn't exist"
    if isinstance(e, ChannelPrivate):
        return "failed", "group is private / account was removed or banned there"
    if isinstance(e, TooManyChannels):
        return "failed", "account has joined the maximum number of groups (leave some first)"
    if isinstance(e, UserBanned):
        return "failed", "account is banned in that group"
    if isinstance(e, UserKicked):
        return "failed", "account was removed from that group and can't rejoin"
    if isinstance(e, PeerInvalid):
        return "failed", "group not accessible (deleted or invalid)"
    if isinstance(e, UsersTooMuch):
        return "failed", "group is full"
    if isinstance(e, PeerFlood):
        return "failed", "account is temporarily limited by Telegram (PeerFlood)"
    if isinstance(e, ValueError):
        msg = str(e)
        if "Cannot find any entity" in msg or "No user has" in msg:
            return "failed", "username not found"
        if "not part of" in msg:
            return "failed", "private group — use its invite link"
        return "failed", msg[:80]
    return "failed", f"{e.__class__.__name__}: {str(e)[:80]}"


def is_dead_session(e: Exception) -> bool:
    return isinstance(e, DEAD_SESSION_ERRORS)


# ── single join ──────────────────────────────────────────────────────────────

async def join_one(client: TelegramClient, ref: GroupRef) -> tuple[str, str]:
    """Join one group. Returns (status, detail). Raises FloodWaitError / dead-session errors."""
    if ref.kind == "invite":
        try:
            info = await client(CheckChatInviteRequest(ref.value))
            if isinstance(info, ChatInviteAlready):
                return "already", getattr(info.chat, "title", "") or "already a member"
            title = getattr(info, "title", "") or ""
            await client(ImportChatInviteRequest(ref.value))
            return "joined", title
        except (FloodWaitError,) + DEAD_SESSION_ERRORS:
            raise
        except Exception as e:
            return describe_error(e)

    if ref.kind == "username":
        try:
            peer = await client.get_input_entity(ref.value)
        except (FloodWaitError,) + DEAD_SESSION_ERRORS:
            raise
        except Exception as e:
            return describe_error(e)

        if isinstance(peer, InputPeerUser):
            return "failed", "that username belongs to a user/bot, not a group"
        if isinstance(peer, InputPeerChat):
            return "already", "basic group"
        if not isinstance(peer, InputPeerChannel):
            return "failed", "not a joinable group/channel"

        # JoinChannelRequest on an already-joined channel succeeds silently, so check first
        try:
            await client(GetParticipantRequest(peer, "me"))
            return "already", "already a member"
        except UserNotParticipant:
            pass
        except (FloodWaitError,) + DEAD_SESSION_ERRORS:
            raise
        except Exception:
            pass                                         # can't tell → just try to join

        try:
            await client(JoinChannelRequest(peer))
            return "joined", ""
        except (FloodWaitError,) + DEAD_SESSION_ERRORS:
            raise
        except Exception as e:
            return describe_error(e)

    if ref.kind == "private_post":
        return "failed", "private post links can't be joined — send the group's invite link"
    if ref.kind == "numeric":
        return "failed", "numeric IDs can't be joined — send a @username or invite link"
    return "failed", "unrecognised format"


# ── per-account worker ───────────────────────────────────────────────────────

async def _connect(acc: dict) -> tuple[Optional[TelegramClient], str, bool]:
    """
    Returns (client, reason, dead).

    ``dead`` is True ONLY when Telegram itself says the session is gone (not authorised /
    revoked / banned / nothing stored).  Network trouble, timeouts and the like return
    dead=False so a bad moment on the wire never switches a healthy account off.
    """
    session = acc.get("session_string")
    if not session:
        return None, "no session stored — re-add the account", True
    client = make_client(session)
    try:
        await asyncio.wait_for(client.connect(), timeout=30)
        if not await client.is_user_authorized():
            await client.disconnect()
            return None, "session expired — log in again (🔄 Refresh session or re-add the account)", True
        return client, "", False
    except DEAD_SESSION_ERRORS:
        try: await client.disconnect()
        except Exception: pass
        return None, "session revoked/banned — re-add the account", True
    except Exception as e:
        try: await client.disconnect()
        except Exception: pass
        return None, f"temporary connection problem ({e.__class__.__name__}) — try again in a minute", False


async def _mark_dead(acc: dict, reason: str):
    try:
        if acc.get("owner_id") is None or not acc.get("phone"):
            return                                   # ad-hoc session (admin tools) — nothing stored
        from database import set_account_active
        await set_account_active(acc["owner_id"], acc["phone"], False, reason)
    except Exception as e:
        logger.debug(f"mark_dead failed: {e}")


async def _heal(acc: dict):
    """The account just connected fine: undo an earlier (possibly wrong) 'inactive' flag."""
    try:
        if acc.get("active") is False and not acc.get("frozen") \
                and acc.get("owner_id") is not None and acc.get("phone"):
            from database import set_account_active
            await set_account_active(acc["owner_id"], acc["phone"], True)
            acc["active"] = True
            logger.info(f"[join {acc['phone']}] session is fine again — re-activated")
    except Exception as e:
        logger.debug(f"heal failed: {e}")


class _Source:
    """
    Where a worker takes its next group from.
      shared=True  : one queue used by all accounts ("split" mode). A group an account
                     could not handle (flood-limited / dead) is handed back for the others.
      shared=False : the account's own list ("every account joins every group").
    """
    def __init__(self, items, shared: bool):
        self._q = deque(items)
        self.shared = shared

    def take(self) -> Optional[GroupRef]:
        return self._q.popleft() if self._q else None

    def give_back(self, ref: GroupRef):
        self._q.appendleft(ref)

    def empty(self) -> bool:
        return not self._q

    def drain(self) -> list[GroupRef]:
        items = list(self._q)
        self._q.clear()
        return items


async def _account_worker(
    acc: dict, src: _Source, delay: int,
    on_result: Callable[[JoinResult], Awaitable[None]],
    stop: Optional[asyncio.Event] = None,
) -> AccountOutcome:
    phone = acc.get("phone", "?")
    out = AccountOutcome(phone=phone)

    async def emit(ref: GroupRef, status: str, detail: str):
        res = JoinResult(ref.canonical, status, detail, phone)
        out.results.append(res)
        await on_result(res)

    async def retire(reason: str, current: Optional[GroupRef] = None):
        """This account can't continue. Shared work goes back to the others."""
        out.usable, out.reason = False, reason
        if src.shared:
            if current is not None:
                src.give_back(current)
        else:
            rest = ([current] if current is not None else []) + src.drain()
            for r in rest:
                await emit(r, "skipped", f"account unavailable: {reason}")

    client, why, dead = await _connect(acc)
    if not client:
        if dead:
            await _mark_dead(acc, why)
        await retire(why)
        return out
    await _heal(acc)

    try:
        pause = 0.0
        while True:
            if pause:                                        # sleep BEFORE taking work so a throttled
                await asyncio.sleep(pause)                   # account never hoards a group
                pause = 0.0
            if stop and stop.is_set():
                break                                        # leftovers are reported by join_groups()
            ref = src.take()
            if ref is None:
                break

            res: Optional[tuple[str, str]] = None
            for attempt in (1, 2):
                try:
                    res = await join_one(client, ref)
                    break
                except FloodWaitError as fw:
                    secs = int(getattr(fw, "seconds", 60))
                    if secs > MAX_AUTO_WAIT or attempt == 2:
                        await retire(f"rate-limited by Telegram for {secs}s", ref)
                        return out
                    logger.warning(f"[join {phone}] FloodWait {secs}s — sleeping")
                    await asyncio.sleep(secs + 2)
                except DEAD_SESSION_ERRORS:
                    await _mark_dead(acc, "session revoked/banned")
                    await retire("session revoked/banned", ref)
                    return out
                except Exception as e:                       # unexpected → report, keep going
                    res = describe_error(e)
                    break

            status, detail = res if res else ("failed", "no result")
            await emit(ref, status, detail)

            # pause before the next join only when we really asked Telegram to join something
            if not src.empty():
                if status in ("joined", "requested"):
                    pause = max(MIN_DELAY, delay) * random.uniform(1.0, 1.25)
                else:
                    pause = random.uniform(1.0, 2.5)
        return out
    finally:
        try: await client.disconnect()
        except Exception: pass


# ── public API ───────────────────────────────────────────────────────────────

def split_round_robin(items: list, n: int) -> list[list]:
    buckets = [[] for _ in range(max(1, n))]
    for i, it in enumerate(items):
        buckets[i % len(buckets)].append(it)
    return buckets


async def join_groups(
    accounts: list[dict],
    refs: list[GroupRef],
    delay: int = 45,
    mode: str = "split",                 # "split" = accounts share the list, "all" = every account joins every group
    progress: Optional[ProgressCB] = None,
    stop: Optional[asyncio.Event] = None,
) -> tuple[list[JoinResult], list[AccountOutcome]]:
    """
    Join ``refs`` using ``accounts``. Non-joinable refs are reported, not attempted.
    Accounts work in parallel, each one honouring ``delay`` between its own joins.
    In "split" mode a group that one account can't handle (dead session, flood limit)
    is picked up by another account instead of being lost.
    Every group ends up with exactly one result per account that was meant to join it.
    """
    results: list[JoinResult] = []
    joinable: list[GroupRef] = []
    for r in refs:
        if r.joinable:
            joinable.append(r)
        else:
            kind = "unsupported" if r.kind in ("private_post", "numeric") else "invalid"
            msg = {
                "private_post": "private post link — send the invite link (t.me/+...) instead",
                "numeric":      "numeric ID — send a @username or invite link instead",
            }.get(r.kind, "not a valid group link / username")
            results.append(JoinResult(r.raw, kind, msg))

    total = len(joinable) * (len(accounts) if mode == "all" else 1) + len(results)
    done = len(results)
    lock = asyncio.Lock()

    async def on_result(res: JoinResult):
        nonlocal done
        async with lock:
            done += 1
            results.append(res)
            if progress:
                try: await progress(done, total, res)
                except Exception: pass

    if not accounts or not joinable:
        return results, []

    if mode == "all":
        plans = [(a, _Source(joinable, shared=False)) for a in accounts]
    else:
        shared = _Source(joinable, shared=True)
        plans = [(a, shared) for a in accounts]

    outcomes = list(await asyncio.gather(*[
        _account_worker(a, src, delay, on_result, stop) for a, src in plans
    ]))

    # anything still queued: the user pressed Stop, or every account became unusable
    leftovers: list[GroupRef] = []
    seen_src: set[int] = set()
    for _, src in plans:
        if id(src) in seen_src:
            continue
        seen_src.add(id(src))
        leftovers += src.drain()
    if leftovers:
        if stop and stop.is_set():
            why = "stopped by user"
        else:
            reasons = sorted({o.reason for o in outcomes if o.reason})
            why = "no usable account left" + (f" ({'; '.join(reasons)[:120]})" if reasons else "")
        for r in leftovers:
            await on_result(JoinResult(r.canonical, "skipped", why))
    return results, outcomes


async def join_with_session(session_str: str, raw_refs: list[str], delay: int = 6) -> list[JoinResult]:
    """Convenience for admin auto-join / bulk-join: one session, raw strings in any format."""
    refs = [r for raw in raw_refs for r in extract_group_refs(raw)]
    res, _ = await join_groups([{"session_string": session_str, "phone": "session"}], refs, delay=delay)
    return res


# ── formatting ───────────────────────────────────────────────────────────────

_ICON = {"joined": "✅", "already": "♻️", "requested": "📨", "failed": "❌",
         "invalid": "⚠️", "unsupported": "⚠️", "skipped": "⏭"}


def format_summary(results: list[JoinResult], outcomes: list[AccountOutcome] | None = None) -> list[str]:
    """Telegram-safe message chunks (<4000 chars each)."""
    cnt = {k: 0 for k in _ICON}
    for r in results:
        cnt[r.status] = cnt.get(r.status, 0) + 1
    head = (
        "🤝 <b>Auto-Join finished</b>\n\n"
        f"✅ Joined: <b>{cnt['joined']}</b>   ♻️ Already in: <b>{cnt['already']}</b>   "
        f"📨 Requested: <b>{cnt['requested']}</b>\n"
        f"❌ Failed: <b>{cnt['failed']}</b>   ⏭ Skipped: <b>{cnt['skipped']}</b>   "
        f"⚠️ Invalid: <b>{cnt['invalid'] + cnt['unsupported']}</b>"
    )
    lines = []
    if outcomes:
        bad = [o for o in outcomes if not o.usable]
        for o in bad:
            lines.append(f"🚫 Account <code>{o.phone}</code> unusable: {o.reason}")
        if lines:
            lines.append("")
    problems = [r for r in results if r.status not in ("joined", "already")]
    for r in problems[:60]:
        who = f" <i>({r.account})</i>" if r.account and len(outcomes or []) > 1 else ""
        lines.append(f"{_ICON.get(r.status,'•')} <code>{_esc(r.ref)}</code> — {_esc(r.detail)}{who}")
    if len(problems) > 60:
        lines.append(f"… and {len(problems) - 60} more")
    text = head + ("\n\n" + "\n".join(lines) if lines else "")

    chunks, cur = [], ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > 3900:
            chunks.append(cur); cur = ""
        cur += (line + "\n")
    if cur.strip():
        chunks.append(cur)
    return chunks


def _esc(s: str) -> str:
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
