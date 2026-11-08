import asyncio
import functools
import logging
import os
import re
from aiogram import Router, types, F
from aiogram.fsm.context import FSMContext
from aiogram.filters import Command
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from bson import ObjectId

from database import users_col, get_free_limits, get_premium_limits, get_setting
from services.campaigns import (
    save_campaign, get_user_campaigns, delete_campaign, count_user_campaigns,
    campaign_name_exists, recent_duplicate_campaign,
)
from database import get_user_limits
from utils.link_parser import normalize_group_list, parse_post_link, group_key
from utils import wizard_guard
from services.accounts import get_user_accounts
from handlers.message import schedule_campaign
from campaign_tasks import task_registry
from config import ADMINS
from utils.raw_zone import raw
from utils import ui

logger = logging.getLogger("handlers.campaign")
router = Router()
MEDIA_DIR = "media_cache"
os.makedirs(MEDIA_DIR, exist_ok=True)

# ── FSM States ────────────────────────────────────────────────────────────────

class CampaignWizard(StatesGroup):
    name            = State()
    text            = State()
    buttons         = State()
    media           = State()
    group_type      = State()   # Item 6: public / private / both / custom
    groups          = State()
    exclude_groups  = State()   # Item 7: optional exclusion list
    accounts        = State()
    delay_groups    = State()
    delay_messages  = State()
    repeat_interval = State()
    auto_reply      = State()

class EditIntervalState(StatesGroup):  # Item 5: edit intervals after creation
    waiting_campaign = State()
    waiting_values   = State()

class LinkImportState(StatesGroup):
    waiting_link           = State()
    waiting_name           = State()
    waiting_buttons        = State()
    waiting_group_type     = State()   # Fix 5d
    waiting_groups         = State()
    waiting_exclude        = State()   # Fix 5d
    waiting_accounts       = State()
    waiting_delay_groups   = State()
    waiting_delay_messages = State()
    waiting_repeat         = State()
    waiting_auto_reply     = State()   # Item 8

class EditCampaignState(StatesGroup):
    """One generic "waiting for the new value" step of the campaign edit menu."""
    value = State()


# ── Helpers ───────────────────────────────────────────────────────────────────

def capture_html(msg) -> str:
    """The user's text exactly as written: bold/italic/links AND premium emojis are kept
    (Telegram sends them as entities; no emoji ids ever need to be typed)."""
    try:
        t = (msg.html_text or "").strip()
    except Exception:
        t = ""
    return t or (getattr(msg, "text", None) or getattr(msg, "caption", None) or "").strip()


def launched_keyboard(cid) -> InlineKeyboardMarkup:
    """Buttons shown under every "campaign launched" message."""
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="✏️ Edit Campaign", callback_data=f"camp_edit:{cid}"),
        InlineKeyboardButton(text="📋 My Campaigns",  callback_data="camp_list"),
    )
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    return b.as_markup()


def status_icon(s):
    return {"active": "▶️", "paused": "⏸", "stopped": "⏹"}.get(s, "❓")

def back_to_main() -> InlineKeyboardButton:
    return InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main")

def campaign_keyboard(cid: str, status: str) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if status == "active":
        b.row(
            InlineKeyboardButton(text="⏸ Pause",  callback_data=f"camp_pause:{cid}"),
            InlineKeyboardButton(text="⏹ Stop",   callback_data=f"camp_stop:{cid}"),
        )
    elif status == "paused":
        b.row(
            InlineKeyboardButton(text="▶️ Resume", callback_data=f"camp_resume:{cid}"),
            InlineKeyboardButton(text="⏹ Stop",   callback_data=f"camp_stop:{cid}"),
        )
    elif status == "stopped":
        b.row(InlineKeyboardButton(text="🔄 Restart", callback_data=f"camp_restart:{cid}"))
    # Item 5: preview message + edit intervals
    b.row(
        InlineKeyboardButton(text="👁 Preview", callback_data=f"camp_preview:{cid}"),
        InlineKeyboardButton(text="✏️ Edit",    callback_data=f"camp_edit:{cid}"),
    )
    b.row(
        InlineKeyboardButton(text="🗑️ Delete", callback_data=f"camp_delete:{cid}"),
        InlineKeyboardButton(text="📋 Logs",   callback_data=f"camp_logs:{cid}"),
    )
    b.row(
        InlineKeyboardButton(text="◀️ Campaigns", callback_data="menu_campaigns"),
        back_to_main(),
    )
    return b.as_markup()

def account_picker_keyboard(accounts, selected) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for acc in accounts:
        phone = acc.get("phone", "unknown")
        uname = acc.get("username", "")
        tick  = "✅" if phone in selected else "☑️"
        label = f"{tick} {phone}" + (f" (@{uname})" if uname and uname != "unknown" else "")
        b.row(InlineKeyboardButton(text=label, callback_data=f"acc_toggle:{phone}"))
    b.row(
        InlineKeyboardButton(text="✅ Use ALL", callback_data="acc_all"),
        InlineKeyboardButton(text="✔️ Confirm", callback_data="acc_confirm"),
    )
    return b.as_markup()

def parse_buttons(raw: str) -> list[dict]:
    buttons = []
    for line in raw.strip().splitlines():
        line = line.strip()
        if not line or line.lower() == "skip":
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 2:
            continue
        text  = parts[0]
        url   = parts[1] if parts[1].startswith("http") else f"https://{parts[1]}"
        color = parts[2].lower() if len(parts) >= 3 else "blue"
        if color not in ("blue", "green", "red", "orange"):
            color = "blue"
        buttons.append({"text": text, "url": url, "color": color})
    return buttons

def build_inline_url_keyboard(buttons: list[dict]) -> InlineKeyboardMarkup | None:
    """Preview keyboard — uses aiogram (no styled colors, for preview only)."""
    if not buttons:
        return None
    b = InlineKeyboardBuilder()
    color_emoji = {"blue": "🔵", "green": "🟢", "red": "🔴", "orange": "🟠"}
    for btn in buttons:
        ce = color_emoji.get(btn.get("color", "blue"), "🔵")
        b.row(InlineKeyboardButton(text=raw(f"{ce} {btn['text']}"), url=btn["url"]))
    return b.as_markup()

BUTTON_INSTRUCTIONS = (
    "🔗 <b>Add URL Buttons</b> (optional)\n\n"
    "Format — one per line:\n"
    "<code>Button Text | https://url</code>\n\n"
    "Example:\n"
    "<code>Join Channel | https://t.me/mychan</code>\n"
    "<code>Visit Site   | https://example.com</code>\n\n"
    "Send <code>skip</code> to add no buttons."
)

async def safe_answer(call, text="", alert=False):
    try: await call.answer(text, show_alert=alert)
    except Exception: pass

async def _get_campaign_limit(uid):
    """Campaign slots for the user (plan-aware). Unlimited -> 999."""
    limits = await get_user_limits(uid)
    return 999 if limits["campaigns"] is None else limits["campaigns"]

def _slots(limit: int) -> str:
    """999 is the internal stand-in for 'unlimited' — show it as ∞."""
    return "∞" if limit >= 999 else str(limit)

async def _check_name(msg, state, raw_name: str, uid: int) -> str | None:
    """Validate a campaign name. Returns the clean name or None (and tells the user why)."""
    name = (raw_name or "").strip()
    if not name:
        await msg.answer("⚠️ Name can't be empty."); return None
    if len(name) > 60:
        await msg.answer("⚠️ Name is too long (max 60 characters)."); return None
    if name.startswith("/"):
        await msg.answer("⚠️ A name can't start with “/” (that looks like a command). "
                         "Enter a campaign name, or send /cancel to stop."); return None
    if await campaign_name_exists(uid, name):
        await msg.answer(f"⚠️ You already have a campaign named <b>{name}</b>.\nChoose a different name:")
        return None
    return name

async def _check_delay(msg, uid: int, value: int) -> bool:
    limits = await get_user_limits(uid)
    floor = limits.get("min_delay") or 0
    if value < floor:
        await msg.answer(f"⚠️ Your plan requires at least <b>{floor}s</b> between groups. Enter {floor} or more:")
        return False
    return True

@router.message(Command("cancel"))
async def cancel_wizard(msg: types.Message, state: FSMContext):
    cur = await state.get_state()
    if wizard_guard.is_wizard_state(cur):
        await state.clear()
        wizard_guard.reset_user(msg.from_user.id)
        await msg.answer("❌ Campaign creation cancelled. Nothing was saved.")
    elif cur:
        await state.clear()
        await msg.answer("❌ Cancelled.")
    else:
        await msg.answer("Nothing to cancel.")

# ── /new_campaign ─────────────────────────────────────────────────────────────

@router.message(Command("new_campaign"))
async def new_campaign_cmd(msg: types.Message, state: FSMContext, uid_override: int = None):
    uid   = uid_override or msg.from_user.id
    # Item 13: check accounts first
    accounts = await get_user_accounts(uid)
    if not accounts:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="👤 Add Account", callback_data="menu_accounts"))
        b.row(InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"))
        return await msg.answer(
            "❌ <b>No accounts linked!</b>\n\nPlease add a Telegram account first before creating a campaign.",
            reply_markup=b.as_markup()
        )
    count = await count_user_campaigns(uid)
    limit = await _get_campaign_limit(uid)
    if count >= limit:
        return await msg.answer(
            f"❌ <b>Campaign limit reached ({count}/{_slots(limit)})!</b>\n\nUpgrade to Premium."
        )
    await state.update_data(_uid=uid, selected_phones=[], all_accounts=accounts)
    await _ask_name(msg, state, intro="📣 <b>New Campaign</b>\n\n")

async def _ask_name(msg, state: FSMContext, intro: str = ""):
    await state.set_state(CampaignWizard.name)
    await msg.answer(f"{intro}Step 1 — Enter a <b>name</b> for this campaign:")

async def _ask_accounts(msg, state: FSMContext):
    """Step 5 - right before the groups: the groups are fetched from the accounts picked here."""
    data = await state.get_data()
    accounts = data.get("all_accounts") or await get_user_accounts(data.get("_uid") or msg.chat.id)
    await state.update_data(all_accounts=accounts, selected_phones=data.get("selected_phones") or [])
    await state.set_state(CampaignWizard.accounts)
    await msg.answer(
        "Step 5 — Choose the <b>accounts</b> this campaign will send from:\n"
        "<i>Groups are fetched from the accounts you pick.</i>",
        reply_markup=account_picker_keyboard(accounts, (data.get("selected_phones") or [])))

@router.message(CampaignWizard.name)
async def step_name(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    name = await _check_name(msg, state, msg.text, data.get("_uid") or msg.from_user.id)
    if not name: return
    await state.update_data(name=name)
    await state.set_state(CampaignWizard.text)
    await msg.answer(
        "Step 2 — Send the <b>message text</b> exactly as you want it posted.\n"
        "<i>Bold / italic / links and ✨ premium emojis are kept automatically — just send them, "
        "no codes needed.</i>")

@router.message(CampaignWizard.text)
async def step_text(msg: types.Message, state: FSMContext):
    text = capture_html(msg)
    if not text:
        await msg.answer("⚠️ Please send the message text."); return
    await state.update_data(text=text)
    await state.set_state(CampaignWizard.buttons)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⏭️ Skip Buttons", callback_data="buttons_skip"))
    await msg.answer(f"Step 3 — {BUTTON_INSTRUCTIONS}", reply_markup=b.as_markup())

@router.callback_query(F.data == "buttons_skip", CampaignWizard.buttons)
async def buttons_skip_cb(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    await state.update_data(buttons=[])
    await _ask_media(call.message, state)

@router.message(CampaignWizard.buttons)
async def step_buttons(msg: types.Message, state: FSMContext):
    raw_txt = (msg.text or "").strip()
    parsed = [] if raw_txt.lower() == "skip" else parse_buttons(raw_txt)
    if raw_txt.lower() != "skip" and not parsed:
        await msg.answer("⚠️ I couldn't read any button. Use <code>Button Text | https://url</code> "
                         "(one per line) or tap Skip."); return
    await state.update_data(buttons=parsed)
    if parsed:
        await msg.answer(f"✅ {len(parsed)} button(s) saved.")
    await _ask_media(msg, state)

async def _ask_media(msg, state):
    await state.set_state(CampaignWizard.media)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⏭️ Skip Media", callback_data="media_skip"))
    await msg.answer("Step 4 — Attach <b>photo / video / sticker / GIF</b> or tap Skip:", reply_markup=b.as_markup())

@router.callback_query(F.data == "media_skip", CampaignWizard.media)
async def media_skip(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    await state.update_data(media=None, media_type=None)
    await _ask_accounts(call.message, state)

MAX_MEDIA_BYTES = 1_572_864  # 1.5 MB

@router.message(CampaignWizard.media)
async def step_media(msg: types.Message, state: FSMContext):
    fid = mtype = file_size = None
    if msg.photo:
        fid, mtype = msg.photo[-1].file_id, "photo"
        file_size = msg.photo[-1].file_size
    elif msg.video:
        fid, mtype, file_size = msg.video.file_id, "video", msg.video.file_size
    elif msg.animation:
        fid, mtype, file_size = msg.animation.file_id, "animation", msg.animation.file_size
    elif msg.sticker:
        fid, mtype, file_size = msg.sticker.file_id, "sticker", (msg.sticker.file_size or 0)
    elif msg.audio:
        fid, mtype, file_size = msg.audio.file_id, "audio", msg.audio.file_size
    elif msg.voice:
        fid, mtype, file_size = msg.voice.file_id, "voice", msg.voice.file_size
    elif msg.document:
        fid, mtype, file_size = msg.document.file_id, "document", msg.document.file_size
    else:
        await msg.answer("⚠️ Unsupported media. Send photo/video/sticker/GIF/audio or tap Skip.")
        return
    # Item 8: 1.5 MB size limit
    if file_size and file_size > MAX_MEDIA_BYTES:
        size_mb = file_size / (1024 * 1024)
        await msg.answer(
            f"❌ <b>File too large ({size_mb:.1f} MB)</b>\n\n"
            f"Maximum allowed size is <b>1.5 MB</b>.\n"
            f"Please compress your file and try again, or tap <b>Skip Media</b>."
        )
        return
    await state.update_data(media=fid, media_type=mtype)
    await msg.answer(f"✅ {mtype} saved.")
    await _ask_accounts(msg, state)

async def _ask_groups(msg, state):
    """Item 6: Group type picker — public only / private only / both / custom links."""
    await state.set_state(CampaignWizard.group_type)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🌐 All Public Groups",  callback_data="gtype_public"))
    b.row(InlineKeyboardButton(text="🔒 All Private Groups", callback_data="gtype_private"))
    b.row(InlineKeyboardButton(text="🔀 Both Public & Private", callback_data="gtype_both"))
    b.row(InlineKeyboardButton(text="✏️ Enter Links Manually",  callback_data="gtype_custom"))
    await msg.answer(
        "Step 6 — <b>Which groups should this campaign target?</b>\n\n"
        "• <b>Public</b> — groups with a public @username\n"
        "• <b>Private</b> — invite-link groups (no public username)\n"
        "• <b>Both</b> — all groups your accounts have joined\n"
        "• <b>Manual</b> — paste links/usernames separated by commas",
        reply_markup=b.as_markup()
    )

@router.callback_query(F.data.startswith("gtype_"), CampaignWizard.group_type)
async def cb_group_type(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    gtype = call.data.split("_", 1)[1]   # "public" | "private" | "both" | "custom"
    await state.update_data(group_type=gtype)

    if gtype == "custom":
        await state.set_state(CampaignWizard.groups)
        try:
            await call.message.edit_text(
                "Step 6b — Enter group usernames or links (comma/newline):\n"
                "<code>@group1, @group2, https://t.me/+HASH</code>"
            )
        except Exception:
            await call.message.answer(
                "Step 6b — Enter group usernames or links (comma/newline):\n"
                "<code>@group1, @group2, https://t.me/+HASH</code>"
            )
        return

    # Auto-fetch based on type
    data     = await state.get_data()
    uid      = data.get("_uid") or call.from_user.id
    all_accs = await get_user_accounts(uid)
    if not all_accs:
        await call.message.answer("❌ No accounts linked."); await state.clear(); return
    chosen   = set(data.get("selected_phones") or [])
    accounts = [a for a in all_accs if not chosen or a["phone"] in chosen]   # accounts picked at step 1

    inc_pub  = gtype in ("public",  "both")
    inc_priv = gtype in ("private", "both")
    await state.update_data(group_type=gtype, all_accounts=all_accs)
    # Delegate to _fetch_per_account_groups which writes per_account_groups to state
    await _fetch_per_account_groups(
        call.message, state, accounts,
        include_public=inc_pub,
        include_private=inc_priv,
        flow="wizard",
    )
    # After fetch, check we have groups
    data2 = await state.get_data()
    all_groups = data2.get("groups", [])
    if not all_groups:
        await call.message.answer(
            "⚠️ No groups found. Your accounts may not have joined any groups yet.\n"
            "Enter them manually (comma-separated @usernames or invite links):"
        )
        await state.set_state(CampaignWizard.groups)
        return
    count = len(all_groups)
    await call.message.answer(f"✅ <b>{count} groups found.</b>")
    await _ask_exclude_groups(call.message, state)


@router.message(CampaignWizard.groups)
async def step_groups(msg: types.Message, state: FSMContext):
    # Manual group entry (gtype == custom OR fallback)
    groups, rejected = normalize_group_list(msg.text)
    if not groups:
        await msg.answer("⚠️ No valid group found. Send @usernames, t.me links or invite links."); return
    if rejected:
        await msg.answer("⚠️ Ignored (not valid): " + ", ".join(f"<code>{r[:30]}</code>" for r in rejected[:5]))
    data     = await state.get_data()
    uid      = data.get("_uid") or msg.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        await msg.answer("❌ No accounts linked."); await state.clear(); return
    phones = data.get("selected_phones") or [a["phone"] for a in accounts]
    await state.update_data(groups=groups, all_accounts=accounts,
                            per_account_groups={p: groups for p in phones})
    await _ask_exclude_groups(msg, state)


# Item 7: exclude groups step
async def _ask_exclude_groups(msg, state: FSMContext):
    from database import get_setting
    admin_enabled = await get_setting("exclude_groups_enabled", True)
    if not admin_enabled:
        # Admin has disabled exclude feature — skip straight to the delays
        await _proceed_to_delays(msg, state)
        return

    await state.set_state(CampaignWizard.exclude_groups)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⏭️ Skip — No Exclusions", callback_data="exclude_skip"))
    await msg.answer(
        "Step 6c — <b>Exclude Groups</b> (optional)\n\n"
        "Send the usernames or links of groups to <b>exclude</b> from this campaign, "
        "separated by commas:\n"
        "<code>@group1, https://t.me/group2</code>\n\n"
        "Or tap <b>Skip</b> to target all fetched groups.",
        reply_markup=b.as_markup()
    )

@router.callback_query(F.data == "exclude_skip", CampaignWizard.exclude_groups)
async def cb_exclude_skip(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    await _proceed_to_delays(call.message, state)

@router.message(CampaignWizard.exclude_groups)
async def step_exclude_groups(msg: types.Message, state: FSMContext):
    excl_list, _bad = normalize_group_list(msg.text)
    excludes = {group_key(g) for g in excl_list}
    data   = await state.get_data()
    groups = data.get("groups", [])
    filtered = [g for g in groups if group_key(g) not in excludes]
    per_ag = data.get("per_account_groups", {})
    await state.update_data(per_account_groups={
        p: [g for g in gs if group_key(g) not in excludes] for p, gs in per_ag.items()})
    removed = len(groups) - len(filtered)
    await state.update_data(groups=filtered)
    await msg.answer(f"✅ {removed} group(s) excluded. {len(filtered)} remaining.")
    await _proceed_to_delays(msg, state)

async def _proceed_to_delays(msg, state: FSMContext):
    await state.set_state(CampaignWizard.delay_groups)
    await msg.answer("Step 7 — Delay between groups (seconds):")

# groups_all callback removed — replaced by gtype_ picker in _ask_groups above (Item 6)

@router.callback_query(F.data.startswith("acc_toggle:"), CampaignWizard.accounts)
async def acc_toggle(call: types.CallbackQuery, state: FSMContext):
    phone = call.data.split(":")[1]
    data  = await state.get_data()
    sel   = data.get("selected_phones", [])
    if phone in sel: sel.remove(phone)
    else: sel.append(phone)
    await state.update_data(selected_phones=sel)
    try: await call.message.edit_reply_markup(reply_markup=account_picker_keyboard(data.get("all_accounts", []), sel))
    except Exception: pass
    await safe_answer(call)

@router.callback_query(F.data == "acc_all", CampaignWizard.accounts)
async def acc_all(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call, "✅ All accounts selected")
    data = await state.get_data()
    await state.update_data(accounts_used="/all", selected_phones=[a["phone"] for a in data.get("all_accounts", [])])
    await _ask_groups(call.message, state)

@router.callback_query(F.data == "acc_confirm", CampaignWizard.accounts)
async def acc_confirm(call: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    sel  = data.get("selected_phones", [])
    if not sel:
        await safe_answer(call, "⚠️ Select at least one or tap Use ALL.", alert=True); return
    await safe_answer(call, f"✅ {len(sel)} account(s) confirmed")
    await state.update_data(accounts_used=",".join(sel))
    await _ask_groups(call.message, state)

@router.message(CampaignWizard.delay_groups)
async def step_delay_groups(msg: types.Message, state: FSMContext):
    try: val = int(msg.text)
    except ValueError: await msg.answer("⚠️ Enter a number:"); return
    if val < 0: await msg.answer("⚠️ Enter 0 or more:"); return
    data = await state.get_data()
    if not await _check_delay(msg, data.get("_uid") or msg.from_user.id, val): return
    await state.update_data(delay_groups=val)
    await state.set_state(CampaignWizard.delay_messages)
    await msg.answer("Step 8 — Delay between messages per group (seconds):")

@router.message(CampaignWizard.delay_messages)
async def step_delay_messages(msg: types.Message, state: FSMContext):
    try: val = int(msg.text)
    except ValueError: await msg.answer("⚠️ Enter a number:"); return
    if val < 0: await msg.answer("⚠️ Enter 0 or more:"); return
    await state.update_data(delay_messages=val)
    await state.set_state(CampaignWizard.repeat_interval)
    await msg.answer(
        "Step 9 — <b>Repeat interval</b> (seconds):\n"
        "<code>3600</code> = every hour | <code>0</code> = run once"
    )

@router.message(CampaignWizard.repeat_interval)
async def step_repeat_interval(msg: types.Message, state: FSMContext):
    try:
        ri = int(msg.text)
        if ri < 0: raise ValueError
    except ValueError:
        await msg.answer("⚠️ Enter 0 or more:"); return
    await state.update_data(repeat_interval=ri)
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    # Issue 5: auto-reply is a premium-only feature
    is_premium = (await get_user_limits(uid))["auto_reply"]
    if not is_premium:
        # Skip auto-reply step when the plan doesn't include it
        await state.update_data(auto_reply_message="", auto_reply_enabled=False)
        await _finish_campaign(msg, state)
        return
    await state.set_state(CampaignWizard.auto_reply)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⏭️ Skip — No Auto-Reply", callback_data="auto_reply_skip"))
    await msg.answer(
        "Step 10 — 💎 <b>Auto-Reply</b> (Premium Feature)\n\n"
        "When other users <b>reply to your campaign message</b> in a group, "
        "this account will automatically reply to them with your set text.\n\n"
        "Send your auto-reply text (premium emojis are kept), or tap <b>Skip</b>:",
        reply_markup=b.as_markup()
    )

@router.callback_query(F.data == "auto_reply_skip", CampaignWizard.auto_reply)
async def auto_reply_skip_cb(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    await state.update_data(auto_reply_message="", auto_reply_enabled=False)
    await _finish_campaign(call.message, state)

@router.message(CampaignWizard.auto_reply)
async def step_auto_reply(msg: types.Message, state: FSMContext):
    text = capture_html(msg)
    if not text:
        await msg.answer("⚠️ Send the auto-reply text, or tap Skip."); return
    await state.update_data(auto_reply_message=text, auto_reply_enabled=True)
    await msg.answer("✅ Auto-reply message saved!")
    await _finish_campaign(msg, state)

def finish_safe(fn):
    """
    Wrap a wizard's final step. If saving blows up, the user is told and the double-submit
    flag is cleared — otherwise `_finishing` would stay set and every later tap on the last
    step would be ignored silently until the 5-minute timeout.
    """
    @functools.wraps(fn)
    async def wrapper(msg, state: FSMContext, *a, **kw):
        try:
            return await fn(msg, state, *a, **kw)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"campaign finish failed ({fn.__name__}): {e}", exc_info=True)
            try: await state.update_data(_finishing=False)
            except Exception: pass
            try:
                await msg.answer("⚠️ Something went wrong while saving the campaign — nothing was created.\n"
                                 "Please try the last step again, or send /cancel.")
            except Exception: pass
    return wrapper

async def _begin_finish(msg, state: FSMContext, uid: int, name: str) -> bool:
    """Double-submit guard shared by all wizards. False => caller must stop."""
    data = await state.get_data()
    if data.get("_finishing"):
        return False
    await state.update_data(_finishing=True)
    if await recent_duplicate_campaign(uid, name):
        await msg.answer(f"⚠️ A campaign named <b>{name}</b> was just created — not creating a duplicate.")
        await state.clear()
        return False
    count = await count_user_campaigns(uid)
    limit = await _get_campaign_limit(uid)
    if count >= limit:
        await msg.answer(f"❌ <b>Campaign limit reached ({count}/{_slots(limit)})!</b>")
        await state.clear()
        return False
    return True

async def _apply_group_cap(msg, uid: int, groups: list, per_account: dict):
    """Enforce the plan's max groups per campaign."""
    cap = (await get_user_limits(uid))["max_groups"]
    if cap is None or len(groups) <= cap:
        return groups, per_account
    keep = set(groups[:cap])
    await msg.answer(f"⚠️ Your plan allows <b>{cap}</b> groups per campaign — using the first {cap} "
                     f"(dropped {len(groups) - cap}).")
    return groups[:cap], {p: [g for g in gs if g in keep] for p, gs in per_account.items()}

@finish_safe
async def _finish_campaign(msg, state: FSMContext):
    data         = await state.get_data()
    uid          = data.get("_uid") or msg.from_user.id
    if not await _begin_finish(msg, state, uid, data["name"]):
        return
    data["groups"], data["per_account_groups"] = await _apply_group_cap(
        msg, uid, data["groups"], data.get("per_account_groups", {}))
    buttons_data = data.get("buttons", [])
    ri           = data.get("repeat_interval", 0)

    # Fetch watermark settings
    bot_wm     = await get_setting("watermark_bot_username", "")
    updates_wm = await get_setting("watermark_updates_channel", "")

    campaign_id = await save_campaign(
        owner_id=uid,
        name=data["name"],
        text=data.get("text", ""),
        media_path=data.get("media"),
        target_groups=data["groups"],
        accounts_used=data.get("accounts_used", "/all"),
        delay_group=data.get("delay_groups", 10),
        delay_msg=data.get("delay_messages", 15),
        repeat_interval=ri,
        media_type=data.get("media_type"),
        buttons=buttons_data,
        auto_reply_message=data.get("auto_reply_message", ""),
        auto_reply_enabled=data.get("auto_reply_enabled", False),
        watermark_bot_username=bot_wm,
        watermark_updates_channel=updates_wm,
        per_account_groups=data.get("per_account_groups", {}),
    )
    count   = await count_user_campaigns(uid)
    limit   = await _get_campaign_limit(uid)
    acc_lbl = "All accounts" if data.get("accounts_used", "/all") == "/all" else f"{len(data.get('accounts_used','').split(','))} account(s)"
    ri_lbl  = "once" if ri == 0 else f"every {ri}s"
    ar_lbl  = "✅ ON" if data.get("auto_reply_enabled") else "❌ OFF"

    preview_kb = build_inline_url_keyboard(buttons_data)
    if preview_kb:
        await msg.answer("🎨 Button preview:", reply_markup=preview_kb)

    await msg.answer(
        f"✅ <b>Campaign '{raw(ui.esc(data['name']))}' launched!</b>\n\n"
        f"📋 {acc_lbl} | {len(data['groups'])} groups | {ri_lbl}\n"
        f"💬 Auto-reply: {ar_lbl}\n"
        f"📊 Slots: {count}/{_slots(limit)}",
        reply_markup=launched_keyboard(campaign_id),
    )
    task = asyncio.create_task(schedule_campaign(str(campaign_id)))
    task_registry.register(str(campaign_id), task)
    await state.clear()
    wizard_guard.reset_user(uid)

# ── /forward_post — Item 11: forward as-is, no button adding step ──────────────

@router.message(Command("forward_post"))
async def new_campaign_from_link(msg: types.Message, state: FSMContext, uid_override: int = None):
    uid = uid_override or msg.from_user.id
    # Item 13: check accounts first
    accounts = await get_user_accounts(uid)
    if not accounts:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="👤 Add Account", callback_data="menu_accounts"))
        b.row(InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"))
        return await msg.answer(
            "❌ <b>No accounts linked!</b>\n\nPlease add a Telegram account first before creating a campaign.",
            reply_markup=b.as_markup()
        )
    count = await count_user_campaigns(uid)
    limit = await _get_campaign_limit(uid)
    if count >= limit:
        return await msg.answer(f"❌ Campaign limit reached ({count}/{_slots(limit)}).")
    if not (await get_user_limits(uid))["forward_post"]:
        return await msg.answer("🔒 Forward-post campaigns aren't included in your plan.")
    await state.update_data(_uid=uid, selected_phones=[], all_accounts=accounts)
    await state.set_state(LinkImportState.waiting_name)
    await msg.answer(
        "🔗 <b>Forward Post Campaign</b>\n\n"
        "Step 1 — Enter a <b>name</b> for this campaign:")

async def _ask_link_accounts(msg, state: FSMContext):
    """Step 3 - right before the groups."""
    data = await state.get_data()
    accounts = data.get("all_accounts") or await get_user_accounts(data.get("_uid") or msg.chat.id)
    await state.update_data(all_accounts=accounts)
    await state.set_state(LinkImportState.waiting_accounts)
    await msg.answer(
        "Step 3 — Choose the <b>accounts</b> to send from:\n"
        "<i>The post is sent from them; groups are fetched per account.</i>",
        reply_markup=account_picker_keyboard(accounts, data.get("selected_phones") or []))

async def _ask_link_url(msg, state: FSMContext):
    await state.set_state(LinkImportState.waiting_link)
    await msg.answer(
        "Step 2 — Send the <b>post link</b>:\n"
        "• <code>https://t.me/channel/123</code>\n"
        "• <code>https://t.me/c/1234567890/55</code> (private channel — one of your chosen accounts must be a member)\n\n"
        "The post is read with <b>your own Telegram account</b> — the bot doesn't need to be an admin "
        "anywhere. It will be forwarded as-is to your target groups.\n"
        "<i>Send /cancel to stop. This setup expires after 5 minutes of inactivity.</i>"
    )

@router.message(LinkImportState.waiting_link)
async def link_step(msg: types.Message, state: FSMContext):
    from services.post_fetcher import fetch_post
    ref = parse_post_link(msg.text or "")
    if not ref:
        await msg.answer("❌ Invalid link. It must look like <code>https://t.me/channel/123</code>"); return
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    all_accs = await get_user_accounts(uid)
    if not all_accs:
        await msg.answer("❌ No accounts linked."); await state.clear(); return
    chosen   = set(data.get("selected_phones") or [])
    accounts = [a for a in all_accs if not chosen or a["phone"] in chosen]
    wait = await msg.answer("⏳ Fetching the post with your account…")
    try:
        post = await fetch_post(accounts, ref)
    except Exception as e:
        try: await wait.delete()
        except Exception: pass
        hint = ("\n\nFor private channels, one of your linked accounts must be a member."
                if ref.private else "")
        await msg.answer(f"❌ <b>Could not fetch the post.</b>\n<i>{str(e)[:300]}</i>{hint}\n\nSend another link or /cancel.")
        return
    try: await wait.delete()
    except Exception: pass
    await state.update_data(
        forwarded_from=post["chat"],
        forwarded_msg_id=post["msg_id"],
        forward_file_id=None,
        forward_media_type=post["media_type"],
        forward_caption=post["text"],
        forward_private=post["private"],
        forward_noforwards=post["noforwards"],
        forward_account=post.get("account"),
    )
    # show the post the way it really looks (formatting + its own premium emojis); it is user content,
    # so it is protected from emoji conversion / translation
    snippet = ui.trim_html(post["text"] or "", 400) or "(no text)"
    extra = "\n⚠️ This channel restricts forwarding — the post will be re-sent as a copy." if post["noforwards"] else ""
    await msg.answer(
        f"✅ <b>Post fetched</b> from <b>{raw(ui.esc(post['title']))}</b> via <code>{post['account']}</code>\n"
        f"📎 Type: <b>{post['media_type']}</b>\n\n{raw(snippet)}{extra}"
    )
    await _ask_link_accounts(msg, state)

def _extract_file_id(m):
    if m.photo:     return m.photo[-1].file_id
    if m.video:     return m.video.file_id
    if m.sticker:   return m.sticker.file_id
    if m.animation: return m.animation.file_id
    if m.document:  return m.document.file_id
    return None

def _extract_media_type(m):
    if m.photo:     return "photo"
    if m.video:     return "video"
    if m.animation: return "animation"
    if m.sticker:   return "sticker"
    if m.document:  return "document"
    return "text"

@router.message(LinkImportState.waiting_name)
async def link_name_step(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    name = await _check_name(msg, state, msg.text, uid)
    if not name: return
    await state.update_data(name=name)
    await _ask_link_url(msg, state)

async def _ask_link_groups(msg, state):
    """Fix 5d: Forward campaign now uses same group_type picker as regular campaigns."""
    await state.set_state(LinkImportState.waiting_group_type)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🌐 All Public Groups",     callback_data="lgt_public"))
    b.row(InlineKeyboardButton(text="🔒 All Private Groups",    callback_data="lgt_private"))
    b.row(InlineKeyboardButton(text="🔀 Both Public & Private", callback_data="lgt_both"))
    b.row(InlineKeyboardButton(text="✏️ Enter Links Manually",  callback_data="lgt_custom"))
    await msg.answer(
        "Step 4 — <b>Which groups should this campaign target?</b>\n\n"
        "• <b>Public</b> — groups with a public @username\n"
        "• <b>Private</b> — invite-link groups\n"
        "• <b>Both</b> — all groups your accounts have joined\n"
        "• <b>Manual</b> — paste links/usernames separated by commas",
        reply_markup=b.as_markup()
    )

# Manual group entry fallback for forward campaign

async def _ask_exclude_groups_link(msg, state: FSMContext):
    """Fix 5d: exclude groups step for forward campaign."""
    from database import get_setting
    enabled = await get_setting("exclude_groups_enabled", True)
    if not enabled:
        await state.set_state(LinkImportState.waiting_delay_groups)
        await msg.answer("Step 5 — Delay between groups (seconds):")
        return
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⏭️ Skip — No Exclusions", callback_data="lgt_exclude_skip"))
    await state.set_state(LinkImportState.waiting_exclude)
    await msg.answer(
        "Step 4b — <b>Exclude Groups</b> (optional)\n\n"
        "Send usernames/links to exclude, separated by commas.\n"
        "Or tap <b>Skip</b>:",
        reply_markup=b.as_markup()
    )

@router.callback_query(F.data == "lgt_exclude_skip", LinkImportState.waiting_exclude)
async def cb_lgt_exclude_skip(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    await state.set_state(LinkImportState.waiting_delay_groups)
    await call.message.answer("Step 5 — Delay between groups (seconds):")

@router.message(LinkImportState.waiting_exclude)
async def step_link_exclude(msg: types.Message, state: FSMContext):
    excl_list, _bad = normalize_group_list(msg.text)
    excludes = {group_key(g) for g in excl_list}
    data   = await state.get_data()
    groups = data.get("groups", [])
    per_ag = data.get("per_account_groups", {})
    def _keep(g):
        return group_key(g) not in excludes
    filtered = [g for g in groups if _keep(g)]
    filtered_per = {p: [g for g in gs if _keep(g)] for p, gs in per_ag.items()}
    removed = len(groups) - len(filtered)
    await state.update_data(groups=filtered, per_account_groups=filtered_per)
    await msg.answer(f"✅ {removed} group(s) excluded. {len(filtered)} remaining.")
    await state.set_state(LinkImportState.waiting_delay_groups)
    await msg.answer("Step 5 — Delay between groups (seconds):")

@router.callback_query(F.data.startswith("lgt_"), LinkImportState.waiting_group_type)
async def link_group_type_cb(call: types.CallbackQuery, state: FSMContext):
    """Fix 5d: group type picker for forward campaign."""
    await safe_answer(call)
    gtype = call.data.split("_", 1)[1]   # public | private | both | custom
    data     = await state.get_data()
    chosen   = set(data.get("selected_phones", []))
    accounts = [a for a in data.get("all_accounts", []) if not chosen or a["phone"] in chosen]

    if gtype == "custom":
        await state.set_state(LinkImportState.waiting_groups)
        try:
            await call.message.edit_text(
                "Enter group usernames or links (comma/newline):\n"
                "<code>@group1, @group2, https://t.me/+HASH</code>"
            )
        except Exception:
            await call.message.answer(
                "Enter group usernames or links (comma/newline):\n"
                "<code>@group1, @group2, https://t.me/+HASH</code>"
            )
        return

    inc_pub  = gtype in ("public",  "both")
    inc_priv = gtype in ("private", "both")
    # flow="link" → _fetch_per_account_groups handles empty check + exclude groups step itself
    await _fetch_per_account_groups(
        call.message, state, accounts,
        include_public=inc_pub,
        include_private=inc_priv,
        flow="link",
    )

@router.message(LinkImportState.waiting_groups)
async def link_groups_step(msg: types.Message, state: FSMContext):
    groups, rejected = normalize_group_list(msg.text)
    if not groups: await msg.answer("⚠️ No valid group found. Send @usernames, t.me links or invite links."); return
    if rejected:
        await msg.answer("⚠️ Ignored (not valid): " + ", ".join(f"<code>{r[:30]}</code>" for r in rejected[:5]))
    # Manual entry: use same groups for all selected accounts
    data   = await state.get_data()
    phones = data.get("selected_phones") or []
    per_account_groups = {p: groups for p in phones} if phones else {}
    await state.update_data(groups=groups, per_account_groups=per_account_groups)
    await state.set_state(LinkImportState.waiting_delay_groups)
    await msg.answer("Step 4 — Delay between groups (seconds):")

@router.callback_query(F.data == "acc_all", LinkImportState.waiting_accounts)
async def link_acc_all(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call, "✅ All accounts selected")
    data     = await state.get_data()
    accounts = data.get("all_accounts", [])
    all_phones = [a["phone"] for a in accounts]
    await state.update_data(accounts_used="/all", selected_phones=all_phones)
    await _ask_link_groups(call.message, state)

@router.callback_query(F.data == "acc_confirm", LinkImportState.waiting_accounts)
async def link_acc_confirm(call: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    sel  = data.get("selected_phones", [])
    if not sel: await safe_answer(call, "⚠️ Select at least one.", alert=True); return
    await safe_answer(call, f"✅ {len(sel)} confirmed")
    await state.update_data(accounts_used=",".join(sel))
    if data.get("forward_private") and data.get("forward_account") and data["forward_account"] not in sel:
        await call.message.answer(
            "⚠️ This post is from a <b>private channel</b> that was read with "
            f"<code>{data['forward_account']}</code>, which you did not select. Accounts that are not "
            "members of that channel can't send the post.")
    await _ask_link_groups(call.message, state)

async def _fetch_per_account_groups(
    msg, state: FSMContext, accounts: list,
    include_public: bool = True, include_private: bool = False,
    flow: str = "link",   # "link" = forward campaign, "wizard" = CampaignWizard
):
    """
    Fetch joined groups per account. Writes groups + per_account_groups to state.
    flow="wizard" → only writes to state and returns; caller handles next step.
    flow="link"   → sets state to LinkImportState.waiting_delay_groups and sends prompt.
    """
    from services.group_scraper import fetch_joined_groups
    wait_msg = await msg.answer("⏳ <b>Fetching joined groups...</b>")
    per_account_groups: dict[str, list] = {}
    all_groups_flat: list[str] = []
    for acc in accounts:
        phone = acc.get("phone", str(acc.get("_id", "?")))
        try:
            gs = await fetch_joined_groups(
                acc["session_string"],
                include_public=include_public,
                include_private=include_private,
            )
            cleaned = [g["username"] for g in gs if g.get("username")]
            per_account_groups[phone] = cleaned
            all_groups_flat.extend(cleaned)
        except Exception as e:
            logger.warning(f"Group fetch failed for {phone}: {e}")
            per_account_groups[phone] = []
    try: await wait_msg.delete()
    except Exception: pass

    unique = list(dict.fromkeys(g for g in all_groups_flat if g))
    await state.update_data(groups=unique, per_account_groups=per_account_groups)

    if flow == "wizard":
        # Caller (cb_group_type) reads state.groups and handles next step
        return

    # link flow: forward campaign — handle empty + set next state here
    if not unique:
        await msg.answer(
            "⚠️ No joined groups found for your accounts. Enter them manually:"
        )
        await state.set_state(LinkImportState.waiting_groups)
        return

    summary = "\n".join(
        f"  📱 {phone}: {len(gs)} groups" for phone, gs in per_account_groups.items()
    )
    await msg.answer(
        f"✅ <b>Groups fetched!</b>\n\n{summary}"
    )
    await _ask_exclude_groups_link(msg, state)

@router.callback_query(F.data.startswith("acc_toggle:"), LinkImportState.waiting_accounts)
async def link_acc_toggle(call: types.CallbackQuery, state: FSMContext):
    phone = call.data.split(":")[1]
    data  = await state.get_data()
    sel   = data.get("selected_phones", [])
    if phone in sel: sel.remove(phone)
    else: sel.append(phone)
    await state.update_data(selected_phones=sel)
    try: await call.message.edit_reply_markup(reply_markup=account_picker_keyboard(data.get("all_accounts", []), sel))
    except Exception: pass
    await safe_answer(call)

@router.message(LinkImportState.waiting_delay_groups)
async def link_delay_g(msg: types.Message, state: FSMContext):
    try: val = int(msg.text)
    except ValueError: await msg.answer("⚠️ Number please:"); return
    if val < 0: await msg.answer("⚠️ Enter 0 or more:"); return
    data = await state.get_data()
    if not await _check_delay(msg, data.get("_uid") or msg.from_user.id, val): return
    await state.update_data(delay_groups=val)
    await state.set_state(LinkImportState.waiting_delay_messages)
    await msg.answer("Step 5 — Delay between messages per group (seconds):")

@router.message(LinkImportState.waiting_delay_messages)
async def link_delay_m(msg: types.Message, state: FSMContext):
    try: val = int(msg.text)
    except ValueError: await msg.answer("⚠️ Number please:"); return
    if val < 0: await msg.answer("⚠️ Enter 0 or more:"); return
    await state.update_data(delay_messages=val)
    await state.set_state(LinkImportState.waiting_repeat)
    await msg.answer("Step 6 — Repeat interval seconds (0 = run once):")

@router.message(LinkImportState.waiting_repeat)
async def link_repeat(msg: types.Message, state: FSMContext):
    try:
        ri = int(msg.text)
        assert ri >= 0
    except Exception:
        await msg.answer("⚠️ Enter 0 or more:"); return
    await state.update_data(repeat_interval=ri)
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    is_premium = (await get_user_limits(uid))["auto_reply"]
    if not is_premium:
        await state.update_data(auto_reply_message="", auto_reply_enabled=False)
        await _finish_link_campaign(msg, state)
        return
    await state.set_state(LinkImportState.waiting_auto_reply)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⏭️ Skip — No Auto-Reply", callback_data="link_auto_reply_skip"))
    await msg.answer(
        "Step 7 — 💎 <b>Auto-Reply</b> (Premium Feature)\n\n"
        "When other users <b>reply to your forwarded post</b> in a group, "
        "this account will automatically reply to them.\n\n"
        "Send your auto-reply text, or tap <b>Skip</b>:",
        reply_markup=b.as_markup()
    )

@router.callback_query(F.data == "link_auto_reply_skip", LinkImportState.waiting_auto_reply)
async def link_auto_reply_skip(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    await state.update_data(auto_reply_message="", auto_reply_enabled=False)
    await _finish_link_campaign(call.message, state)

@router.message(LinkImportState.waiting_auto_reply)
async def link_auto_reply_step(msg: types.Message, state: FSMContext):
    text = capture_html(msg)
    if not text:
        await msg.answer("⚠️ Send the auto-reply text, or tap Skip."); return
    await state.update_data(auto_reply_message=text, auto_reply_enabled=True)
    await msg.answer("✅ Auto-reply saved!")
    await _finish_link_campaign(msg, state)

@finish_safe
async def _finish_link_campaign(msg, state: FSMContext):
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    if not await _begin_finish(msg, state, uid, data["name"]):
        return
    ri   = data.get("repeat_interval", 0)
    data["groups"], data["per_account_groups"] = await _apply_group_cap(
        msg, uid, data["groups"], data.get("per_account_groups", {}))

    bot_wm     = await get_setting("watermark_bot_username", "")
    updates_wm = await get_setting("watermark_updates_channel", "")

    campaign_id = await save_campaign(
        owner_id=uid,
        name=data["name"],
        text=data.get("forward_caption", ""),
        media_path=data.get("forward_file_id"),
        target_groups=data["groups"],
        accounts_used=data.get("accounts_used", "/all"),
        delay_group=data.get("delay_groups", 10),
        delay_msg=data.get("delay_messages", 15),
        repeat_interval=ri,
        forwarded_from=data.get("forwarded_from"),
        forwarded_msg_id=data.get("forwarded_msg_id"),
        media_type=data.get("forward_media_type"),
        buttons=[],  # no buttons on forward campaigns
        auto_reply_message=data.get("auto_reply_message", ""),
        auto_reply_enabled=data.get("auto_reply_enabled", False),
        watermark_bot_username=bot_wm,
        watermark_updates_channel=updates_wm,
        per_account_groups=data.get("per_account_groups", {}),
        campaign_type="forward",
        forward_text=data.get("forward_caption", ""),
        forward_private=data.get("forward_private", False),
    )
    ar_lbl = "✅ ON" if data.get("auto_reply_enabled") else "❌ OFF"
    await msg.answer(
        f"✅ <b>Forward Campaign '{raw(ui.esc(data['name']))}' launched!</b>\n\n"
        f"📋 {len(data['groups'])} groups | {'once' if ri == 0 else f'every {ri}s'}\n"
        f"💬 Auto-reply: {ar_lbl}",
        reply_markup=launched_keyboard(campaign_id),
    )
    task = asyncio.create_task(schedule_campaign(str(campaign_id)))
    task_registry.register(str(campaign_id), task)
    await state.clear()
    wizard_guard.reset_user(uid)

# ── /my_campaigns ─────────────────────────────────────────────────────────────

@router.message(Command("my_campaigns"))
async def my_campaigns(msg: types.Message):
    await _send_campaigns_list(msg.from_user.id, msg)

async def my_campaigns_inline(call: types.CallbackQuery):
    await _send_campaigns_list(call.from_user.id, call.message)

async def _send_campaigns_list(uid, msg):
    campaigns = await get_user_campaigns(uid)
    limit     = await _get_campaign_limit(uid)
    if not campaigns:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="📣 New Campaign", callback_data="camp_new_msg"))
        b.row(InlineKeyboardButton(text="🏠 Main Menu",    callback_data="menu_main"))
        return await msg.answer("No campaigns yet.", reply_markup=b.as_markup())
    await msg.answer(f"📣 <b>Your Campaigns ({len(campaigns)}/{_slots(limit)})</b>")
    for c in campaigns:
        cid    = str(c["_id"])
        status = c.get("status", "stopped")
        groups = c.get("target_groups", [])
        ri     = int(c.get("repeat_interval", 0))
        dg     = int(c.get("interval_between_groups",   c.get("delay_group",  10)))
        dm     = int(c.get("interval_between_messages", c.get("delay_msg",    15)))
        ri_lbl = "once" if ri == 0 else f"every {ri}s"
        btns   = c.get("buttons", [])
        ar     = "💬" if c.get("auto_reply_enabled") else ""
        btn_tag = f" [{len(btns)} btns]" if btns else ""
        ctype   = c.get("campaign_type")
        if ctype == "multi":   btn_tag += f" 🎲 {len(c.get('messages', []))} msgs"
        elif ctype == "forward": btn_tag += " 🔗 forward"
        # Item 5: show intervals in the listing
        intervals_line = (
            f"⏱ Groups: {dg}s | Msgs: {dm}s | Repeat: {ri_lbl}"
        )
        await msg.answer(
            f"{status_icon(status)} <b>{raw(ui.esc(c['name']))}</b>{btn_tag} {ar}\n"
            f"<code>{status}</code> | {len(groups)} groups\n"
            f"{intervals_line}",
            reply_markup=campaign_keyboard(cid, status)
        )

# ── Control callbacks ─────────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("camp_pause:"))
async def cb_pause(call: types.CallbackQuery):
    await safe_answer(call, "Pausing...")
    cid = call.data.split(":")[1]; task_registry.cancel(cid); await _set_status(cid, "paused")
    try: await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "paused"))
    except Exception: pass

@router.callback_query(F.data.startswith("camp_stop:"))
async def cb_stop(call: types.CallbackQuery):
    await safe_answer(call, "Stopping...")
    cid = call.data.split(":")[1]; task_registry.cancel(cid); await _set_status(cid, "stopped")
    try: await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "stopped"))
    except Exception: pass

@router.callback_query(F.data.startswith("camp_resume:"))
async def cb_resume(call: types.CallbackQuery):
    await safe_answer(call, "Resuming...")
    cid = call.data.split(":")[1]; await _set_status(cid, "active")
    task = asyncio.create_task(schedule_campaign(cid)); task_registry.register(cid, task)
    try: await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "active"))
    except Exception: pass

@router.callback_query(F.data.startswith("camp_restart:"))
async def cb_restart(call: types.CallbackQuery):
    await safe_answer(call, "Restarting...")
    cid = call.data.split(":")[1]; task_registry.cancel(cid); await _set_status(cid, "active")
    task = asyncio.create_task(schedule_campaign(cid)); task_registry.register(cid, task)
    try: await call.message.edit_reply_markup(reply_markup=campaign_keyboard(cid, "active"))
    except Exception: pass

@router.callback_query(F.data.startswith("camp_delete:"))
async def cb_delete(call: types.CallbackQuery):
    await safe_answer(call, "Deleting...")
    cid = call.data.split(":")[1]; task_registry.cancel(cid); await delete_campaign(cid)
    count = await count_user_campaigns(call.from_user.id)
    limit = await _get_campaign_limit(call.from_user.id)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📣 New Campaign", callback_data="camp_new_msg"))
    b.row(InlineKeyboardButton(text="🏠 Main Menu",    callback_data="menu_main"))
    try: await call.message.edit_text(f"🗑️ Deleted. Slots: {count}/{_slots(limit)}", reply_markup=b.as_markup())
    except Exception: pass

@router.callback_query(F.data.startswith("camp_logs:"))
async def cb_logs(call: types.CallbackQuery):
    await safe_answer(call, "Loading...")
    asyncio.create_task(_send_logs(call))

# ── Preview ───────────────────────────────────────────────────────────────────
# The campaign text is USER content: it is wrapped in raw() so the bot shows it exactly as it will be
# posted - its own formatting and premium emojis - without the bot's own emoji style / translation.

PREVIEW_CAPTION_LIMIT = 1024      # Telegram's caption limit (visible characters)
PREVIEW_CHUNK = 3500              # HTML characters per text message (limit is 4096 visible)


async def _answer_full_text(target, text, kb=None):
    """Send the COMPLETE text, split over several messages when it is longer than one message.
    The keyboard goes under the last part."""
    from utils.html_entities import split_html
    parts = split_html(text or "", PREVIEW_CHUNK)
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        await target.answer(raw(part), parse_mode="HTML", reply_markup=kb if last else None)


async def _send_preview_message(target, text, media_id, media_type, kb):
    """
    Show the campaign exactly as it will be posted - the WHOLE text, never a cut-off version.
    A media caption can hold only 1024 characters: a longer text is shown in full in the
    message(s) right under the media instead of being dropped or shortened.
    """
    from utils.html_entities import plain_len
    text = text or ""
    senders = {
        "photo": target.answer_photo, "video": target.answer_video,
        "animation": target.answer_animation, "document": target.answer_document,
        "audio": target.answer_audio, "voice": target.answer_voice,
    }
    if media_id and media_type == "sticker":
        await target.answer_sticker(media_id)
        if text:
            await _answer_full_text(target, text, kb)
        return
    send = senders.get(media_type) if media_id else None
    if send:
        if text and plain_len(text) <= PREVIEW_CAPTION_LIMIT:
            await send(media_id, caption=raw(text), parse_mode="HTML", reply_markup=kb)
            return
        # text too long for a caption (or none): media first, then the full text below it
        await send(media_id, reply_markup=None if text else kb)
        if text:
            await _answer_full_text(target, text, kb)
        return
    if text:
        await _answer_full_text(target, text, kb)
    else:
        await target.answer("(no text or media in this campaign)", reply_markup=kb)


@router.callback_query(F.data.startswith("camp_preview:"))
async def cb_preview(call: types.CallbackQuery):
    await safe_answer(call, "Loading preview...")
    from database import db
    cid = call.data.split(":")[1]
    try:
        campaign = await db.campaigns.find_one({"_id": ObjectId(cid)})
        if not campaign:
            await call.message.answer("❌ Campaign not found."); return
        name       = ui.esc(campaign.get("name", "?"))
        text       = campaign.get("text", "") or ""
        media_id   = campaign.get("media_path")
        media_type = campaign.get("media_type")
        preview_kb = build_inline_url_keyboard(campaign.get("buttons", []))

        if campaign.get("campaign_type") == "multi":
            await call.message.answer(
                f"👁 <b>Preview: {raw(name)}</b> — {len(campaign.get('messages', []))} messages (sent in random order)")
            for i, m in enumerate(campaign.get("messages", []), 1):
                await _preview_one(call.message, m.get("text", ""), m.get("media_path"), m.get("media_type"), preview_kb, f"#{i}")
            return
        if campaign.get("campaign_type") == "forward":
            await _preview_forward(call, campaign, name)
            return
        await call.message.answer(f"👁 <b>Preview: {raw(name)}</b>")
        try:
            await _send_preview_message(call.message, text, media_id, media_type, preview_kb)
        except Exception as _pe:
            await call.message.answer(f"⚠️ Media preview error: {ui.esc(str(_pe)[:200])}")
            if text:
                await _answer_full_text(call.message, text, preview_kb)
    except Exception as e:
        try: await call.message.answer(f"⚠️ Preview error: {ui.esc(str(e)[:200])}")
        except Exception: pass


async def _preview_forward(call: types.CallbackQuery, campaign: dict, name: str):
    """
    Forward campaign preview = the ORIGINAL post, complete (media + full text, its own formatting
    and premium emoji), under the "Forwarded from <source link>" label the groups will show.
    The post is read live with the campaign's own accounts; if that fails the saved text is shown.
    """
    from aiogram.types import BufferedInputFile
    from services.post_fetcher import fetch_post, post_link
    from utils.link_parser import PostRef

    chat, mid = campaign.get("forwarded_from"), campaign.get("forwarded_msg_id")
    if isinstance(chat, str) and chat.lstrip("-").isdigit():
        chat = int(chat)
    link = post_link(chat, mid)
    await call.message.answer(f"👁 <b>Preview: {raw(name)}</b>\n<i>Loading the original post…</i>")

    post, err = None, ""
    try:
        used = campaign.get("accounts_used", "/all")
        accs = await get_user_accounts(campaign["owner_id"])
        if used and used != "/all":
            wanted = set(str(used).split(","))
            accs = [a for a in accs if a.get("phone") in wanted] or accs
        ref = PostRef(chat=chat, msg_id=int(mid), private=bool(campaign.get("forward_private")))
        post = await fetch_post(accs, ref, with_media=True)
    except Exception as e:
        err = str(e)[:200]

    title = (post or {}).get("title") or str(chat)
    header = (f"↪️ <b>Forwarded from</b> "
              f'<a href="{ui.esc(link)}">{raw(ui.esc(title))}</a>')
    await call.message.answer(header, disable_web_page_preview=True)

    text = (post or {}).get("text") if post else campaign.get("forward_text") or ""
    mtype = (post or {}).get("media_type") or campaign.get("media_type")
    media = None
    if post and post.get("media_bytes"):
        media = BufferedInputFile(post["media_bytes"], filename=post.get("filename") or "media")
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🔗 Open original post", url=link)]])
    if not post:
        await call.message.answer(f"⚠️ Couldn't load the original post right now (<i>{ui.esc(err)}</i>). "
                                  "Showing the text saved with the campaign.")
    elif mtype not in ("text", None) and not media:
        await call.message.answer(f"ℹ️ The post's {ui.esc(mtype)} is not shown in the preview "
                                  "(too large or not previewable) - it is still forwarded as is.")
    try:
        await _send_preview_message(call.message, text, media, mtype if media else "text", kb)
    except Exception as e:
        await call.message.answer(f"⚠️ Preview error: {ui.esc(str(e)[:200])}")
        if text:
            await _answer_full_text(call.message, text, kb)


# ── Edit menu (separate buttons per option) ──────────────────────────────────

def _edit_menu(campaign) -> tuple[str, InlineKeyboardMarkup]:
    cid   = str(campaign["_id"])
    ctype = campaign.get("campaign_type")
    dg = int(campaign.get("interval_between_groups",   campaign.get("delay_group",  10)))
    dm = int(campaign.get("interval_between_messages", campaign.get("delay_msg",    15)))
    ri = int(campaign.get("repeat_interval", 0))
    status = campaign.get("status", "stopped")
    lines = [
        ui.header("✏️", "Edit Campaign", raw(ui.esc(campaign.get("name", "?")))),
        "",
        ui.kv("Status", f"{status_icon(status)} <code>{status}</code>"),
        ui.kv("Groups", f"<b>{len(campaign.get('target_groups', []))}</b>"),
        ui.kv("Delays", f"groups <code>{dg}s</code> · messages <code>{dm}s</code> · repeat "
                        f"<code>{'once' if ri == 0 else str(ri) + 's'}</code>"),
        ui.kv("Auto-reply", "🟢 <b>ON</b>" if campaign.get("auto_reply_enabled") else "🔴 <b>OFF</b>"),
        "",
        "<i>Pick what you want to change. Changes apply from the next sending cycle.</i>",
    ]
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="✏️ Name", callback_data=f"cedit:name:{cid}"))
    if ctype not in ("forward", "multi"):
        b.row(
            InlineKeyboardButton(text="📝 Text",    callback_data=f"cedit:text:{cid}"),
            InlineKeyboardButton(text="🖼 Media",   callback_data=f"cedit:media:{cid}"),
        )
    if ctype != "forward":
        b.row(InlineKeyboardButton(text="🔗 URL Buttons", callback_data=f"cedit:buttons:{cid}"))
    b.row(InlineKeyboardButton(text="👥 Target Groups", callback_data=f"cedit:groups:{cid}"))
    b.row(
        InlineKeyboardButton(text="⏱ Delay: Groups",   callback_data=f"cedit:dgroups:{cid}"),
        InlineKeyboardButton(text="⏱ Delay: Messages", callback_data=f"cedit:dmsgs:{cid}"),
    )
    b.row(
        InlineKeyboardButton(text="🔁 Repeat Interval", callback_data=f"cedit:repeat:{cid}"),
        InlineKeyboardButton(text="💬 Auto-Reply",      callback_data=f"cedit:autoreply:{cid}"),
    )
    b.row(
        InlineKeyboardButton(text="👁 Preview", callback_data=f"camp_preview:{cid}"),
        InlineKeyboardButton(text="📋 My Campaigns", callback_data="camp_list"),
    )
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    return "\n".join(lines), b.as_markup()


async def _load_owned(call_or_msg, cid: str):
    """Campaign if it exists and belongs to the user (admins may edit any)."""
    from database import db
    uid = call_or_msg.from_user.id
    try:
        campaign = await db.campaigns.find_one({"_id": ObjectId(cid)})
    except Exception:
        campaign = None
    if not campaign:
        return None
    if campaign.get("owner_id") != uid and uid not in ADMINS:
        return None
    return campaign


async def _show_edit_menu(target, campaign, edit: bool = False):
    text, kb = _edit_menu(campaign)
    if edit:
        try:
            await target.edit_text(text, reply_markup=kb); return
        except Exception:
            pass
    await target.answer(text, reply_markup=kb)


async def _open_edit_menu(call: types.CallbackQuery, state: FSMContext, cid: str):
    await safe_answer(call)
    await state.clear()                                  # leaves any half-finished edit step
    campaign = await _load_owned(call, cid)
    if not campaign:
        await call.message.answer("❌ Campaign not found."); return
    await _show_edit_menu(call.message, campaign, edit=True)


@router.callback_query(F.data.startswith("camp_edit:"))
async def cb_edit_menu(call: types.CallbackQuery, state: FSMContext):
    await _open_edit_menu(call, state, call.data.split(":")[1])


@router.callback_query(F.data.startswith("camp_edit_intervals:"))
async def cb_edit_intervals_legacy(call: types.CallbackQuery, state: FSMContext):
    """Buttons on old messages: open the new edit menu."""
    await _open_edit_menu(call, state, call.data.split(":")[1])


_EDIT_PROMPTS = {
    "name":      "✏️ <b>Edit name</b>\n\nSend the new campaign name:",
    "text":      "📝 <b>Edit text</b>\n\nSend the new message text.\n<i>Formatting and ✨ premium emojis are kept automatically.</i>",
    "media":     "🖼 <b>Edit media</b>\n\nSend the new photo / video / GIF / sticker (max 1.5 MB), or tap Remove Media.",
    "buttons":   "🔗 <b>Edit URL buttons</b>\n\nOne per line:\n<code>Button Text | https://url</code>\n"
                 "Optional colour: <code>Text | https://url | green</code> (blue, green, red, orange).",
    "groups":    "👥 <b>Edit target groups</b>\n\nSend the new list of groups (@usernames or t.me links, comma/newline separated):\n"
                 "<code>@group1, @group2, https://t.me/+HASH</code>",
    "dgroups":   "⏱ <b>Delay between groups</b>\n\nSend the new value in seconds (a single number):",
    "dmsgs":     "⏱ <b>Delay between messages</b>\n\nSend the new value in seconds (a single number):",
    "repeat":    "🔁 <b>Repeat interval</b>\n\nSend seconds between runs (a single number).\n"
                 "<code>3600</code> = every hour · <code>0</code> = run once",
    "autoreply": "💬 <b>Auto-reply</b>\n\nSend the text that is sent automatically when someone replies to your post "
                 "(premium emojis kept), or tap Turn Off.",
}


@router.callback_query(F.data.startswith("cedit:"))
async def cb_edit_field(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    _, field, cid = call.data.split(":", 2)
    campaign = await _load_owned(call, cid)
    if not campaign or field not in _EDIT_PROMPTS:
        await call.message.answer("❌ Campaign not found."); return
    if field == "autoreply" and not (await get_user_limits(call.from_user.id))["auto_reply"]:
        await call.message.answer("🔒 Auto-reply isn't included in your plan."); return
    await state.set_state(EditCampaignState.value)
    await state.update_data(_edit_cid=cid, _edit_field=field)
    b = InlineKeyboardBuilder()
    if field == "media":
        b.row(InlineKeyboardButton(text="🗑 Remove Media", callback_data="cedit_clear"))
    if field == "buttons":
        b.row(InlineKeyboardButton(text="🗑 Remove All Buttons", callback_data="cedit_clear"))
    if field == "autoreply":
        b.row(InlineKeyboardButton(text="🔴 Turn Off", callback_data="cedit_clear"))
    b.row(InlineKeyboardButton(text="◀️ Back", callback_data=f"camp_edit:{cid}"))
    await call.message.answer(_EDIT_PROMPTS[field] + "\n\n<i>/cancel to stop · expires after 5 minutes</i>",
                              reply_markup=b.as_markup())


async def _save_edit(target, state: FSMContext, cid: str, changes: dict, note: str):
    from database import db
    await db.campaigns.update_one({"_id": ObjectId(cid)}, {"$set": changes})
    await state.clear()
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="✏️ Edit More", callback_data=f"camp_edit:{cid}"),
        InlineKeyboardButton(text="👁 Preview",   callback_data=f"camp_preview:{cid}"),
    )
    b.row(InlineKeyboardButton(text="📋 My Campaigns", callback_data="camp_list"))
    await target.answer(f"✅ <b>Saved</b> — {note}\n<i>Applies from the next sending cycle.</i>", reply_markup=b.as_markup())


@router.callback_query(F.data == "cedit_clear", EditCampaignState.value)
async def cb_edit_clear(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    data = await state.get_data()
    cid, field = data.get("_edit_cid"), data.get("_edit_field")
    if not cid or not await _load_owned(call, cid):
        await state.clear(); await call.message.answer("⚠️ Session expired."); return
    if field == "media":
        await _save_edit(call.message, state, cid, {"media_path": None, "media_type": None}, "media removed")
    elif field == "buttons":
        await _save_edit(call.message, state, cid, {"buttons": []}, "buttons removed")
    elif field == "autoreply":
        await _save_edit(call.message, state, cid, {"auto_reply_enabled": False, "auto_reply_message": ""}, "auto-reply turned off")


def _media_of(msg):
    """(file_id, type, size) of the media in a message, or (None, None, 0)."""
    for attr in ("photo", "video", "animation", "sticker", "audio", "voice", "document"):
        obj = getattr(msg, attr, None)
        if obj:
            if isinstance(obj, list):
                obj = obj[-1]
            return obj.file_id, attr, getattr(obj, "file_size", 0) or 0
    return None, None, 0


@router.message(EditCampaignState.value)
async def step_edit_value(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    cid, field = data.get("_edit_cid"), data.get("_edit_field")
    campaign = await _load_owned(msg, cid) if cid else None
    if not campaign or not field:
        await state.clear(); await msg.answer("⚠️ Session expired."); return
    uid = campaign.get("owner_id", msg.from_user.id)
    txt = (msg.text or "").strip()

    if field == "media":
        fid, mtype, size = _media_of(msg)
        if not fid:
            await msg.answer("⚠️ Send a photo / video / GIF / sticker, or tap Remove Media."); return
        if size > MAX_MEDIA_BYTES:
            await msg.answer(f"❌ File too large ({size / 1048576:.1f} MB). Max is 1.5 MB."); return
        return await _save_edit(msg, state, cid, {"media_path": fid, "media_type": mtype}, f"{mtype} updated")

    if field in ("text", "autoreply"):
        text = capture_html(msg)
        if not text:
            await msg.answer("⚠️ Please send text."); return
        if field == "text":
            return await _save_edit(msg, state, cid, {"text": text}, "text updated")
        return await _save_edit(msg, state, cid, {"auto_reply_message": text, "auto_reply_enabled": True}, "auto-reply updated")

    if not txt:
        await msg.answer("⚠️ Please send text."); return

    if field == "name":
        if txt == campaign.get("name"):
            await state.clear(); await msg.answer("Nothing changed."); return
        name = await _check_name(msg, state, txt, uid)
        if not name: return
        return await _save_edit(msg, state, cid, {"name": name}, f"renamed to <b>{raw(ui.esc(name))}</b>")

    if field == "buttons":
        parsed = parse_buttons(txt)
        if not parsed:
            await msg.answer("⚠️ I couldn't read any button. Use <code>Button Text | https://url</code>, one per line."); return
        return await _save_edit(msg, state, cid, {"buttons": parsed}, f"{len(parsed)} button(s) saved")

    if field == "groups":
        groups, rejected = normalize_group_list(txt)
        if not groups:
            await msg.answer("⚠️ No valid group found. Send @usernames, t.me links or invite links."); return
        cap = (await get_user_limits(uid))["max_groups"]
        note_cap = ""
        if cap is not None and len(groups) > cap:
            note_cap = f" (plan limit {cap}: kept the first {cap})"
            groups = groups[:cap]
        used = campaign.get("accounts_used", "/all")
        if used == "/all":
            phones = [a["phone"] for a in await get_user_accounts(uid)]
        else:
            phones = [p for p in used.split(",") if p]
        return await _save_edit(msg, state, cid, {"target_groups": groups,
                                                  "per_account_groups": {p: groups for p in phones}},
                                f"{len(groups)} group(s){note_cap}")

    # numbers: delays / repeat
    try:
        val = int(txt)
        if val < 0:
            raise ValueError
    except ValueError:
        await msg.answer("⚠️ Send a single number (0 or more), e.g. <code>30</code>."); return
    if field == "dgroups":
        if not await _check_delay(msg, uid, val): return
        return await _save_edit(msg, state, cid, {"interval_between_groups": val}, f"delay between groups = <code>{val}s</code>")
    if field == "dmsgs":
        return await _save_edit(msg, state, cid, {"interval_between_messages": val}, f"delay between messages = <code>{val}s</code>")
    if field == "repeat":
        lbl = "run once" if val == 0 else f"every <code>{val}s</code>"
        return await _save_edit(msg, state, cid, {"repeat_interval": val}, f"repeat: {lbl}")


async def _send_logs(call):
    from database import db
    try:
        cid      = call.data.split(":")[1]
        campaign = await db.campaigns.find_one({"_id": ObjectId(cid)})
        if not campaign: await call.message.answer("❌ Campaign not found."); return
        logs = await db.logs.find(
            {"campaign": campaign["name"], "account_owner": call.from_user.id}
        ).sort("timestamp", -1).to_list(10)
        if not logs: await call.message.answer(f"No logs yet for <b>{campaign['name']}</b>."); return
        sent   = sum(1 for l in logs if l["status"] == "success")
        failed = sum(1 for l in logs if l["status"] != "success")
        text   = f"📊 <b>Last 10 logs — {campaign['name']}</b>\n✅{sent}  ❌{failed}\n\n"
        for l in logs:
            ts    = l["timestamp"].strftime("%m-%d %H:%M") if "timestamp" in l else "?"
            text += f"{'✅' if l['status']=='success' else '❌'} @{l['group']} — {ts}\n"
        await call.message.answer(text)
    except Exception as e:
        try: await call.message.answer(f"⚠️ Error: {e}")
        except Exception: pass

async def _set_status(cid, status):
    from database import db
    await db.campaigns.update_one({"_id": ObjectId(cid)}, {"$set": {"status": status}})


async def _preview_one(target, text, media_id, media_type, kb, label=""):
    """Preview a single message of a multi-message campaign."""
    try:
        if label:
            await target.answer(f"<b>Message {label}</b>")
        await _send_preview_message(target, text, media_id, media_type, kb)
    except Exception as e:
        await target.answer(f"⚠️ Preview error: {ui.esc(str(e)[:200])}")
