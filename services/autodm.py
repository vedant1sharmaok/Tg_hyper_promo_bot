"""
services/autodm.py — "Auto DM": automatic reply for NEW private chats.

How it works
------------
For every user that has Auto-DM switched ON, each selected (active) account is kept
connected with Telethon and listens for incoming private messages.

When somebody writes to the account for the first time (a brand-new chat — no earlier
conversation, nothing we ever sent them) the account answers ONCE with the message the
owner configured in  ➜ Main menu ▸ 💬 Auto DM.

Safety rails (so accounts don't get limited by Telegram):
  • one reply per person per account – claimed atomically in MongoDB, so two quick
    messages from the same person never produce two replies
  • bots, service accounts (777000), deleted users and ourselves are ignored
  • groups / channels are ignored (private chats only)
  • human-like pause + "typing…" before replying
  • hard cap on replies per account per hour (AUTODM_MAX_PER_HOUR)
  • PeerFlood / FloodWait ⇒ that account pauses auto-replies for a while
  • dead sessions are marked inactive and disconnected
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from collections import deque
from datetime import datetime, timedelta

from telethon import TelegramClient, events
from telethon.sessions import StringSession

import telethon.errors as tge

from config import API_ID, API_HASH
from database import (
    accounts_col, autodm_col, autodm_seen_col, get_autodm, get_user_limits,
    set_account_active,
)
from utils.premium_emoji import strip_premium_emojis

logger = logging.getLogger("services.autodm")

AUTODM_MAX_PER_HOUR   = 30        # replies per account per hour
NEW_CHAT_BURST_SECS   = 90        # earlier messages younger than this still count as "the same first contact"
RECONCILE_EVERY       = 300       # seconds
CONFIG_TTL            = 20        # seconds a user's config is cached in memory
SERVICE_USER_IDS      = {777000, 42777}

_FloodWait = getattr(tge, "FloodWaitError", Exception)
_PeerFlood = getattr(tge, "PeerFloodError", Exception)
_DEAD = tuple(getattr(tge, n) for n in (
    "AuthKeyUnregisteredError", "SessionRevokedError", "SessionExpiredError",
    "UserDeactivatedError", "UserDeactivatedBanError", "AuthKeyDuplicatedError",
) if hasattr(tge, n))


class AutoDMManager:
    def __init__(self):
        self._clients: dict[tuple[int, str], TelegramClient] = {}
        self._cfg_cache: dict[int, tuple[float, dict]] = {}
        self._sent: dict[tuple[int, str], deque] = {}
        self._paused_until: dict[tuple[int, str], float] = {}
        self._lock = asyncio.Lock()
        self._loop_task: asyncio.Task | None = None
        self._indexes_ready = False

    # ── lifecycle ─────────────────────────────────────────────────────────────

    async def start(self):
        await self._ensure_indexes()
        await self.reconcile_all()
        if not self._loop_task or self._loop_task.done():
            self._loop_task = asyncio.create_task(self._reconcile_loop())
        logger.info(f"Auto-DM manager started — {len(self._clients)} account(s) listening")

    async def stop(self):
        if self._loop_task:
            self._loop_task.cancel()
        for key in list(self._clients):
            await self._stop_account(key)

    async def _ensure_indexes(self):
        if self._indexes_ready:
            return
        try:
            await autodm_seen_col.create_index(
                [("owner_id", 1), ("phone", 1), ("peer_id", 1)], unique=True)
            await autodm_seen_col.create_index("at", expireAfterSeconds=90 * 86400)
            self._indexes_ready = True
        except Exception as e:
            logger.warning(f"autodm index creation failed: {e}")

    async def _reconcile_loop(self):
        while True:
            try:
                await asyncio.sleep(RECONCILE_EVERY)
                await self.reconcile_all()
            except asyncio.CancelledError:
                return
            except Exception as e:
                logger.error(f"autodm reconcile loop error: {e}", exc_info=True)

    async def reconcile_all(self):
        enabled = await autodm_col.find({"enabled": True}).to_list(5000)
        enabled_ids = {d["owner_id"] for d in enabled}
        for uid in enabled_ids:
            try:
                await self.refresh_user(uid)
            except Exception as e:
                logger.warning(f"autodm refresh {uid} failed: {e}")
        # users that switched it off / were removed
        for key in [k for k in self._clients if k[0] not in enabled_ids]:
            await self._stop_account(key)

    # ── per-user sync ─────────────────────────────────────────────────────────

    async def refresh_user(self, uid: int):
        """Make the set of connected accounts match the user's current settings."""
        self._cfg_cache.pop(uid, None)
        cfg = await get_autodm(uid)
        limits = await get_user_limits(uid)
        want: dict[str, dict] = {}
        if cfg.get("enabled") and (cfg.get("message") or "").strip() and limits.get("auto_dm"):
            accs = await accounts_col.find({"owner_id": uid}).to_list(200)
            chosen = set(cfg.get("accounts") or [])        # empty = all accounts
            for a in accs:
                if chosen and a.get("phone") not in chosen:
                    continue
                if a.get("active") is False or not a.get("session_string"):
                    continue
                want[a["phone"]] = a
        have = {k[1] for k in self._clients if k[0] == uid}
        for phone in have - set(want):
            await self._stop_account((uid, phone))
        for phone, acc in want.items():
            if phone not in have:
                await self._start_account(uid, acc)

    async def _start_account(self, uid: int, acc: dict):
        key = (uid, acc["phone"])
        async with self._lock:
            if key in self._clients:
                return
            client = TelegramClient(StringSession(acc["session_string"]), API_ID, API_HASH)
            try:
                await asyncio.wait_for(client.connect(), timeout=30)
                if not await client.is_user_authorized():
                    await client.disconnect()
                    await set_account_active(uid, acc["phone"], False, "session expired")
                    logger.info(f"autodm: {acc['phone']} not authorised — marked inactive")
                    return
                me = await client.get_me()
                async def _handler(ev, _uid=uid, _phone=acc["phone"], _me=me.id):
                    await self._on_message(ev, _uid, _phone, _me)
                client.add_event_handler(_handler, events.NewMessage(incoming=True))
                self._clients[key] = client
                logger.info(f"autodm: listening on {acc['phone']} (owner {uid})")
            except _DEAD:
                try: await client.disconnect()
                except Exception: pass
                await set_account_active(uid, acc["phone"], False, "session revoked")
            except Exception as e:
                logger.warning(f"autodm: cannot start {acc['phone']}: {e}")
                try: await client.disconnect()
                except Exception: pass

    async def _stop_account(self, key: tuple[int, str]):
        client = self._clients.pop(key, None)
        if client:
            try: await client.disconnect()
            except Exception: pass
            logger.info(f"autodm: stopped {key[1]}")

    # ── config cache ──────────────────────────────────────────────────────────

    async def _config(self, uid: int) -> dict:
        ts, cfg = self._cfg_cache.get(uid, (0, None))
        if cfg is None or time.monotonic() - ts > CONFIG_TTL:
            cfg = await get_autodm(uid)
            self._cfg_cache[uid] = (time.monotonic(), cfg)
        return cfg

    # ── message handling ──────────────────────────────────────────────────────

    async def _on_message(self, event, uid: int, phone: str, my_id: int):
        try:
            if not event.is_private or event.out:
                return
            key = (uid, phone)
            if time.monotonic() < self._paused_until.get(key, 0):
                return
            cfg = await self._config(uid)
            if not cfg.get("enabled") or not (cfg.get("message") or "").strip():
                return

            sender = await event.get_sender()
            if (not sender or getattr(sender, "bot", False) or getattr(sender, "deleted", False)
                    or sender.id == my_id or sender.id in SERVICE_USER_IDS
                    or getattr(sender, "is_self", False)):
                return

            client = self._clients.get(key)
            if not client:
                return

            # already handled this person?
            if await autodm_seen_col.find_one(
                    {"owner_id": uid, "phone": phone, "peer_id": sender.id}, {"_id": 1}):
                return

            # is it really a NEW chat?
            if not await self._is_new_chat(client, event):
                await self._claim(uid, phone, sender.id, replied=False)
                return

            # hourly cap
            dq = self._sent.setdefault(key, deque())
            now = time.monotonic()
            while dq and now - dq[0] > 3600:
                dq.popleft()
            if len(dq) >= AUTODM_MAX_PER_HOUR:
                logger.info(f"autodm: hourly cap reached for {phone}")
                return

            # atomically claim this chat — only one concurrent event gets to reply
            if not await self._claim(uid, phone, sender.id, replied=True):
                return

            text = cfg["message"]
            await asyncio.sleep(random.uniform(2.5, 7.0))
            try:
                async with client.action(event.chat_id, "typing"):
                    await asyncio.sleep(random.uniform(1.0, 2.5))
            except Exception:
                pass
            await self._send(client, event.chat_id, text)

            dq.append(time.monotonic())
            await autodm_col.update_one({"owner_id": uid}, {"$inc": {"replies_total": 1}})
            await autodm_col.update_one(
                {"owner_id": uid},
                {"$inc": {f"per_account.{phone.replace('.', '_').replace('$', '_')}": 1},
                 "$set": {"last_reply_at": datetime.utcnow()}})
            logger.info(f"autodm: replied to new chat {sender.id} on {phone}")

        except _PeerFlood:
            self._paused_until[(uid, phone)] = time.monotonic() + 3600
            logger.warning(f"autodm: PeerFlood on {phone} — pausing 1h")
        except _FloodWait as fw:
            self._paused_until[(uid, phone)] = time.monotonic() + int(getattr(fw, "seconds", 60)) + 5
        except _DEAD:
            await set_account_active(uid, phone, False, "session revoked")
            await self._stop_account((uid, phone))
        except Exception as e:
            logger.warning(f"autodm handler error ({phone}): {e}")

    async def _is_new_chat(self, client: TelegramClient, event) -> bool:
        """True if there was no conversation before this (burst of) first message(s)."""
        try:
            earlier = await client.get_messages(event.chat_id, limit=10, max_id=event.id)
        except Exception:
            return False                      # can't verify → do not reply (be conservative)
        for m in earlier:
            if m.out:
                return False                  # we've written to them before
            if m.date and event.date and (event.date - m.date).total_seconds() > NEW_CHAT_BURST_SECS:
                return False                  # older conversation exists
        return True

    async def _claim(self, uid: int, phone: str, peer_id: int, replied: bool) -> bool:
        """Insert-if-absent. True only for the caller that created the record."""
        try:
            res = await autodm_seen_col.update_one(
                {"owner_id": uid, "phone": phone, "peer_id": peer_id},
                {"$setOnInsert": {"at": datetime.utcnow(), "replied": replied}},
                upsert=True,
            )
            return res.upserted_id is not None
        except Exception as e:                # duplicate-key race → someone else claimed it
            logger.debug(f"autodm claim race: {e}")
            return False

    async def _send(self, client: TelegramClient, chat_id: int, text: str):
        try:
            await client.send_message(chat_id, text, parse_mode="html", link_preview=False)
        except Exception as e:
            if any(k in str(e).lower() for k in ("emoji", "entities", "unsupported")):
                await client.send_message(chat_id, strip_premium_emojis(text),
                                          parse_mode="html", link_preview=False)
            else:
                raise

    # ── info for UI ───────────────────────────────────────────────────────────

    def listening_accounts(self, uid: int) -> list[str]:
        return sorted(k[1] for k in self._clients if k[0] == uid)


autodm_manager = AutoDMManager()
