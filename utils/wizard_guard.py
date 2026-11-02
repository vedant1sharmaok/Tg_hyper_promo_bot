"""
utils/wizard_guard.py

Protects the campaign-creation wizards (text / forward-post / multi-message):

1. INACTIVITY TIMEOUT (5 min)
   Every time the user answers a wizard step the timer is re-armed. If nothing
   arrives for WIZARD_TIMEOUT seconds the wizard is cancelled, the FSM state is
   cleared and the user gets a message — even if they never write again.

2. SPAM / DUPLICATE-INPUT PREVENTION  (only while a wizard is active, so the
   OTP numpad and other fast-tap screens are not affected)
     • Telegram re-deliveries      – same (chat_id, message_id) is processed once
     • identical input in a row    – same text/media/callback for the same step
                                     inside a short window is ignored
     • flooding                    – more than FLOOD_MAX events inside
                                     FLOOD_WINDOW seconds are dropped (with one
                                     "slow down" notice per cooldown)
     • concurrent updates          – a per-user lock serialises step handlers, so
                                     a double-tap on "Confirm" can't launch two
                                     campaigns
     • wrong content type          – a photo sent to a text-only step is rejected
                                     with a hint instead of crashing the handler

Register once on the dispatcher (see main.py):

    dp.message.middleware(WizardGuardMiddleware())
    dp.callback_query.middleware(WizardGuardMiddleware())
"""
from __future__ import annotations

import asyncio
import logging
import time
from collections import deque
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.fsm.context import FSMContext
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message,
)

logger = logging.getLogger("utils.wizard_guard")

WIZARD_TIMEOUT = 300          # seconds of silence before the wizard is cancelled (5 min)
DUP_WINDOW_MSG = 4.0          # identical message ignored if repeated within N sec
DUP_WINDOW_CB  = 2.0          # identical button tap ignored if repeated within N sec
FLOOD_WINDOW   = 5.0
FLOOD_MAX      = 8            # events allowed per FLOOD_WINDOW
FLOOD_NOTICE_COOLDOWN = 10.0

# FSM state groups that are "campaign creation" wizards
WIZARD_GROUPS = {"CampaignWizard", "LinkImportState", "MultiCampaignWizard"}
# steps that legitimately accept non-text content (photo / video / sticker ...)
MEDIA_STEP_SUFFIXES = (":media", ":msg_media")

_locks:     dict[int, asyncio.Lock]             = {}
_last_seen: dict[int, float]                    = {}      # uid -> last wizard activity
_last_sig:  dict[int, tuple[str, float]]        = {}      # uid -> (signature, ts)
_events:    dict[int, deque]                    = {}      # uid -> recent event timestamps
_notice_ts: dict[int, float]                    = {}
_seen_msgs: deque                               = deque(maxlen=2000)
_seen_set:  set                                 = set()
_timers:    dict[int, tuple[asyncio.Task, int]] = {}      # uid -> (task, token)
_token_counter = 0


def is_wizard_state(raw_state: str | None) -> bool:
    return bool(raw_state) and raw_state.split(":", 1)[0] in WIZARD_GROUPS


def _is_media_step(raw_state: str) -> bool:
    return raw_state.endswith(MEDIA_STEP_SUFFIXES)


def _signature(event, raw_state: str) -> str:
    if isinstance(event, CallbackQuery):
        return f"c|{raw_state}|{event.data}"
    m: Message = event
    if m.text:
        return f"t|{raw_state}|{m.text.strip()}"
    for attr in ("photo", "video", "animation", "sticker", "audio", "voice", "document"):
        obj = getattr(m, attr, None)
        if obj:
            if isinstance(obj, list):
                obj = obj[-1]
            return f"{attr}|{raw_state}|{getattr(obj, 'file_unique_id', '')}"
    return f"o|{raw_state}|{m.message_id}"


def _main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"),
    ]])


# ── timer ─────────────────────────────────────────────────────────────────────

def disarm(uid: int):
    entry = _timers.pop(uid, None)
    if entry and not entry[0].done():
        entry[0].cancel()


def arm(uid: int, chat_id: int, bot, state: FSMContext):
    """(Re)start the inactivity countdown for this user."""
    global _token_counter
    disarm(uid)
    _token_counter += 1
    token = _token_counter
    _last_seen[uid] = time.monotonic()

    async def _expire():
        try:
            await asyncio.sleep(WIZARD_TIMEOUT)
            entry = _timers.get(uid)
            if not entry or entry[1] != token:
                return                                  # re-armed / disarmed meanwhile
            _timers.pop(uid, None)
            raw = await state.get_state()
            if not is_wizard_state(raw):
                return
            await state.clear()
            _last_seen.pop(uid, None)
            try:
                await bot.send_message(
                    chat_id,
                    "⌛ <b>Campaign creation timed out</b>\n\n"
                    f"No response for {WIZARD_TIMEOUT // 60} minutes, so the setup was cancelled "
                    "and nothing was saved.\n"
                    "Start again from <b>📣 Campaigns</b> whenever you're ready.",
                    reply_markup=_main_menu_kb(),
                )
            except Exception as e:                      # user blocked bot etc.
                logger.debug(f"timeout notice failed for {uid}: {e}")
            logger.info(f"wizard timeout: cleared state for user {uid} (was {raw})")
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.error(f"wizard timer error for {uid}: {e}", exc_info=True)

    _timers[uid] = (asyncio.create_task(_expire()), token)


# ── helpers ───────────────────────────────────────────────────────────────────

def _flooding(uid: int) -> bool:
    now = time.monotonic()
    dq = _events.setdefault(uid, deque())
    dq.append(now)
    while dq and now - dq[0] > FLOOD_WINDOW:
        dq.popleft()
    return len(dq) > FLOOD_MAX


async def _notify(event, text: str, uid: int, alert: bool = False):
    """Rate-limited notice so we never answer spam with more spam."""
    now = time.monotonic()
    if isinstance(event, CallbackQuery):
        try:
            await event.answer(text, show_alert=alert)
        except Exception:
            pass
        return
    if now - _notice_ts.get(uid, 0) < FLOOD_NOTICE_COOLDOWN:
        return
    _notice_ts[uid] = now
    try:
        await event.answer(text)
    except Exception:
        pass


class WizardGuardMiddleware(BaseMiddleware):
    async def __call__(
        self,
        handler: Callable[[Any, dict[str, Any]], Awaitable[Any]],
        event: Message | CallbackQuery,
        data: dict[str, Any],
    ) -> Any:
        state: FSMContext | None = data.get("state")
        user = data.get("event_from_user") or getattr(event, "from_user", None)
        if state is None or user is None:
            return await handler(event, data)

        uid = user.id
        raw = await state.get_state()
        chat = event.chat if isinstance(event, Message) else (
            event.message.chat if event.message else None)
        chat_id = chat.id if chat else uid
        bot = data.get("bot") or event.bot

        # ── not inside a wizard: just let the handler run; it may START one ──
        if not is_wizard_state(raw):
            result = await handler(event, data)
            new_raw = await state.get_state()
            if is_wizard_state(new_raw):
                arm(uid, chat_id, bot, state)           # wizard just started
            return result

        # ── inside a wizard ──────────────────────────────────────────────────
        # (a) stale wizard (timer lost, e.g. after restart of the task) → expire
        last = _last_seen.get(uid)
        if last is not None and time.monotonic() - last > WIZARD_TIMEOUT + 5:
            disarm(uid)
            await state.clear()
            _last_seen.pop(uid, None)
            await _notify(
                event,
                "⌛ This campaign setup timed out (5 min of inactivity). "
                "Please start again from 📣 Campaigns.", uid, alert=True)
            if isinstance(event, Message):
                try:
                    await event.answer("⌛ Setup timed out. Start again:", reply_markup=_main_menu_kb())
                except Exception:
                    pass
            return None

        # (b) Telegram re-delivery of the very same message
        if isinstance(event, Message):
            key = (event.chat.id, event.message_id)
            if key in _seen_set:
                return None
            if len(_seen_msgs) == _seen_msgs.maxlen:
                _seen_set.discard(_seen_msgs[0])
            _seen_msgs.append(key)
            _seen_set.add(key)

        # (c) flooding
        if _flooding(uid):
            await _notify(event, "⚠️ You're sending too fast — please slow down.", uid)
            return None

        # (d) identical input repeated immediately
        sig = _signature(event, raw)
        prev = _last_sig.get(uid)
        now = time.monotonic()
        window = DUP_WINDOW_CB if isinstance(event, CallbackQuery) else DUP_WINDOW_MSG
        if prev and prev[0] == sig and now - prev[1] < window:
            await _notify(event, "⏳ Already received — please wait a moment.", uid)
            return None
        _last_sig[uid] = (sig, now)

        # (e) content-type sanity for text-only steps
        if isinstance(event, Message) and not _is_media_step(raw) and not event.text:
            await _notify(event, "⚠️ This step needs a <b>text</b> reply. "
                                 "Send text, or /cancel to stop.", uid)
            return None

        # (f) serialise per user so double-taps can't race through a step
        lock = _locks.setdefault(uid, asyncio.Lock())
        async with lock:
            # state may have changed while we waited for the lock
            raw_now = await state.get_state()
            if raw_now != raw:
                # The step this update was meant for is already finished
                # (e.g. a double-tap that queued behind the first tap) → drop it.
                if isinstance(event, CallbackQuery):
                    try: await event.answer()
                    except Exception: pass
                return None
            _last_seen[uid] = time.monotonic()
            try:
                result = await handler(event, data)
            finally:
                new_raw = await state.get_state()
                if is_wizard_state(new_raw):
                    arm(uid, chat_id, bot, state)       # user is active → restart 5-min clock
                else:
                    disarm(uid)
                    _last_seen.pop(uid, None)
            return result


def reset_user(uid: int):
    """Forget everything we know about a user (called on /cancel and on wizard completion)."""
    disarm(uid)
    for d in (_last_seen, _last_sig, _events, _notice_ts):
        d.pop(uid, None)
