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
from utils.tg_connect import build_session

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
    set_account_active, autodm_rules, pick_autodm_rule,
)
from utils.premium_emoji import strip_premium_emojis
from utils.html_entities import html_to_entities, to_telethon_entities

logger = logging.getLogger("services.autodm")

AUTODM_MAX_PER_HOUR   = 30        # "first message" replies per account per hour
EVERY_MAX_PER_HOUR    = 300       # "every message" replies per account per hour (safety ceiling)
EVERY_PER_PEER_PER_MIN = 6        # ...and per person per minute (stops bot-vs-bot reply loops)
NEW_CHAT_BURST_SECS   = 90        # earlier messages younger than this still count as "the same first contact"
RECONCILE_EVERY       = 90        # seconds (also re-connects listeners whose connection dropped)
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
        self._my_ids: dict[tuple[int, str], int] = {}      # our own account ids (never auto-reply to them)
        self._peer_hits: dict[tuple, deque] = {}
        self._last_group: dict[tuple, int] = {}            # album dedupe
        self._errors: dict[tuple[int, str], str] = {}      # why an account is NOT listening (shown in the UI)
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
        # users that switched it off / were removed
        for key in [k for k in self._clients if k[0] not in enabled_ids]:
            await self._stop_account(key)
        # listeners whose connection silently died are dropped; refresh_user below starts them again
        for key, client in list(self._clients.items()):
            try:
                alive = client.is_connected()
            except Exception:
                alive = False
            if not alive:
                logger.warning(f"autodm: connection of {key[1]} dropped - reconnecting")
                await self._stop_account(key)
        for uid in enabled_ids:
            try:
                await self.refresh_user(uid)
            except Exception as e:
                logger.warning(f"autodm refresh {uid} failed: {e}")

    # ── per-user sync ─────────────────────────────────────────────────────────

    async def refresh_user(self, uid: int):
        """Make the set of connected accounts match the user's current settings."""
        self._cfg_cache.pop(uid, None)
        cfg = await get_autodm(uid)
        limits = await get_user_limits(uid)
        want: dict[str, dict] = {}
        rules = [r for r in autodm_rules(cfg) if (r.get("message") or "").strip()]
        if cfg.get("enabled") and rules and limits.get("auto_dm"):
            accs = await accounts_col.find({"owner_id": uid}).to_list(200)
            for a in accs:
                # an account is needed when at least one rule covers it
                if not any(not r.get("accounts") or a.get("phone") in r["accounts"] for r in rules):
                    continue
                # NOTE: accounts flagged "inactive" are still tried - the flag is often stale (a one-off
                # timeout) and a successful connect below switches it back on. Only plan-frozen
                # accounts and accounts without a stored session are skipped.
                if a.get("frozen"):
                    self._errors[(uid, a["phone"])] = "frozen (plan expired)"
                    continue
                if not a.get("session_string"):
                    self._errors[(uid, a["phone"])] = "no session stored - re-add the account"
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
            client = TelegramClient(build_session(acc["session_string"]), API_ID, API_HASH)
            try:
                await asyncio.wait_for(client.connect(), timeout=30)
                if not await client.is_user_authorized():
                    await client.disconnect()
                    await set_account_active(uid, acc["phone"], False, "session expired")
                    self._errors[key] = "session expired - use 🔄 Refresh session"
                    logger.info(f"autodm: {acc['phone']} not authorised — marked inactive")
                    return
                me = await client.get_me()
                if acc.get("active") is False:
                    await set_account_active(uid, acc["phone"], True)      # it connects fine -> heal the stale flag
                    logger.info(f"autodm: {acc['phone']} was flagged inactive but works - re-activated")
                async def _handler(ev, _uid=uid, _phone=acc["phone"], _me=me.id):
                    await self._on_message(ev, _uid, _phone, _me)
                client.add_event_handler(_handler, events.NewMessage(incoming=True))
                self._clients[key] = client
                self._my_ids[key] = me.id
                self._errors.pop(key, None)
                logger.info(f"autodm: listening on {acc['phone']} (owner {uid})")
            except _DEAD:
                try: await client.disconnect()
                except Exception: pass
                await set_account_active(uid, acc["phone"], False, "session revoked")
                self._errors[key] = "session revoked - re-add the account"
            except Exception as e:
                self._errors[key] = f"connection problem ({e.__class__.__name__})"
                logger.warning(f"autodm: cannot start {acc['phone']}: {e}")
                try: await client.disconnect()
                except Exception: pass

    async def _stop_account(self, key: tuple[int, str]):
        client = self._clients.pop(key, None)
        self._my_ids.pop(key, None)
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
        claimed = False
        sender_id = None
        try:
            if not event.is_private or event.out:
                return
            if getattr(getattr(event, "message", None), "action", None):
                return                                        # service message ("joined Telegram" ...)
            key = (uid, phone)
            if time.monotonic() < self._paused_until.get(key, 0):
                logger.info(f"autodm[{phone}]: paused - ignoring message")
                return
            cfg = await self._config(uid)
            if not cfg.get("enabled"):
                return
            rules = autodm_rules(cfg)
            first_rule = pick_autodm_rule(rules, phone, "first")
            every_rule = pick_autodm_rule(rules, phone, "every")
            if not first_rule and not every_rule:
                return

            sender = await event.get_sender()
            if (not sender or getattr(sender, "bot", False) or getattr(sender, "deleted", False)
                    or sender.id == my_id or sender.id in SERVICE_USER_IDS
                    or getattr(sender, "is_self", False)):
                return
            sender_id = sender.id
            # never answer the user's own other accounts (two "every" accounts would ping-pong forever)
            if sender.id in {v for k, v in self._my_ids.items() if k[0] == uid}:
                return

            client = self._clients.get(key)
            if not client:
                return

            # album = several messages with one grouped_id -> answer once
            gid = getattr(getattr(event, "message", None), "grouped_id", None)
            if gid:
                if self._last_group.get((key, sender.id)) == gid:
                    return
                self._last_group[(key, sender.id)] = gid

            # the peer to answer: the input peer carried by the update itself (always resolvable,
            # even for a stranger that is not in the entity cache yet)
            try:
                peer = await event.get_input_sender()
            except Exception:
                peer = event.chat_id

            # ── is this the person's FIRST message?  (claimed atomically, once per person+account)
            is_first = False
            if not await autodm_seen_col.find_one(
                    {"owner_id": uid, "phone": phone, "peer_id": sender.id}, {"_id": 1}):
                new_chat = await self._is_new_chat(client, event, peer)
                if not new_chat:
                    logger.info(f"autodm[{phone}]: {sender.id} already has a conversation - not a new chat")
                if await self._claim(uid, phone, sender.id, replied=new_chat):
                    is_first = new_chat
                    claimed = new_chat

            if is_first and first_rule:
                rule, mode = first_rule, "first"           # first contact: the "first message" reply wins
            elif every_rule:
                rule, mode = every_rule, "every"
            else:
                return

            now = time.monotonic()
            dq = self._sent.setdefault((key, mode), deque())
            while dq and now - dq[0] > 3600:
                dq.popleft()
            if len(dq) >= (AUTODM_MAX_PER_HOUR if mode == "first" else EVERY_MAX_PER_HOUR):
                logger.info(f"autodm: hourly cap ({mode}) reached for {phone}")
                await self._release(uid, phone, sender_id, claimed)
                claimed = False
                return
            if mode == "every":
                hits = self._peer_hits.setdefault((key, sender.id), deque())
                while hits and now - hits[0] > 60:
                    hits.popleft()
                if len(hits) >= EVERY_PER_PEER_PER_MIN:
                    logger.info(f"autodm[{phone}]: {sender.id} is sending too fast - skipping (loop guard)")
                    return
                hits.append(now)

            if mode == "first":
                # human-like pause + typing only for the first-contact reply
                await asyncio.sleep(random.uniform(2.5, 7.0))
                try:
                    async with client.action(peer, "typing"):
                        await asyncio.sleep(random.uniform(1.0, 2.5))
                except Exception:
                    pass
            # mode == "every": instant reply, no delay

            await self._send(client, peer, rule["message"])

            dq.append(time.monotonic())
            rid = str(rule.get("id", "x")).replace(".", "_").replace("$", "_")
            await autodm_col.update_one(
                {"owner_id": uid},
                {"$inc": {"replies_total": 1,
                          f"per_account.{phone.replace('.', '_').replace('$', '_')}": 1,
                          f"per_rule.{rid}": 1},
                 "$set": {"last_reply_at": datetime.utcnow()}})
            logger.info(f"autodm: [{mode}] replied to {sender.id} on {phone}")

        except _PeerFlood:
            await self._release(uid, phone, sender_id, claimed)
            self._paused_until[(uid, phone)] = time.monotonic() + 3600
            logger.warning(f"autodm: PeerFlood on {phone} — pausing 1h")
        except _FloodWait as fw:
            await self._release(uid, phone, sender_id, claimed)
            self._paused_until[(uid, phone)] = time.monotonic() + int(getattr(fw, "seconds", 60)) + 5
        except _DEAD:
            await self._release(uid, phone, sender_id, claimed)
            await set_account_active(uid, phone, False, "session revoked")
            await self._stop_account((uid, phone))
        except Exception as e:
            # a failed delivery must not burn the chat: release the claim so the next message retries
            await self._release(uid, phone, sender_id, claimed)
            logger.warning(f"autodm handler error ({phone}): {e.__class__.__name__}: {e}")

    async def _is_new_chat(self, client: TelegramClient, event, peer=None) -> bool:
        """True if there was no conversation before this (burst of) first message(s)."""
        earlier = None
        for target in (peer, event.chat_id):
            if target is None:
                continue
            try:
                earlier = await client.get_messages(target, limit=10, max_id=event.id)
                break
            except Exception as e:
                logger.debug(f"autodm: history lookup failed ({e.__class__.__name__}: {e})")
        if earlier is None:
            # history can't be read at all - that happens for brand-new strangers, so treat as new
            # (the one-reply-per-person claim still protects against repeats)
            return True
        for m in earlier:
            if getattr(m, "action", None):
                continue                      # service message ("joined Telegram" ...) is not a conversation
            if m.out:
                return False                  # we've written to them before
            if m.date and event.date and (event.date - m.date).total_seconds() > NEW_CHAT_BURST_SECS:
                return False                  # older conversation exists
        return True

    async def _release(self, uid: int, phone: str, peer_id, claimed: bool):
        if not claimed or peer_id is None:
            return
        try:
            await autodm_seen_col.delete_one({"owner_id": uid, "phone": phone, "peer_id": peer_id})
        except Exception as e:
            logger.debug(f"autodm release failed: {e}")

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

    async def _send(self, client: TelegramClient, peer, html_text: str):
        """
        Send the configured message. The stored HTML is converted to plain text + entities by
        utils/html_entities (custom/premium emoji become real custom-emoji entities). If Telegram
        refuses them (the account has no Premium ...) the same text is sent with the other
        formatting but the normal fallback emoji.
        """
        text, ents = html_to_entities(html_text)
        if not text.strip():
            text, ents = strip_premium_emojis(html_text), []
        try:
            await client.send_message(peer, text, formatting_entities=to_telethon_entities(ents),
                                      link_preview=False)
            return
        except Exception as e:
            if isinstance(e, (_FloodWait, _PeerFlood) + _DEAD):
                raise
            logger.info(f"autodm: send with entities failed ({e.__class__.__name__}: {e}) - retrying without custom emoji")
        plain_ents = [x for x in ents if x["type"] != "custom_emoji"]
        await client.send_message(peer, text, formatting_entities=to_telethon_entities(plain_ents),
                                  link_preview=False)

    # ── info for UI ───────────────────────────────────────────────────────────

    def listening_accounts(self, uid: int) -> list[str]:
        return sorted(k[1] for k in self._clients if k[0] == uid)

    def errors_for(self, uid: int) -> dict[str, str]:
        """phone -> reason it is not listening (only accounts that are not listening)."""
        live = {k[1] for k in self._clients if k[0] == uid}
        return {k[1]: v for k, v in self._errors.items() if k[0] == uid and k[1] not in live}


autodm_manager = AutoDMManager()
