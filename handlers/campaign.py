import asyncio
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
)
from services.accounts import get_user_accounts
from handlers.message import schedule_campaign
from campaign_tasks import task_registry
from config import ADMINS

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

# ── Helpers ───────────────────────────────────────────────────────────────────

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
        InlineKeyboardButton(text="👁 Preview",        callback_data=f"camp_preview:{cid}"),
        InlineKeyboardButton(text="⏱ Edit Intervals",  callback_data=f"camp_edit_intervals:{cid}"),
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
        b.row(InlineKeyboardButton(text=f"{ce} {btn['text']}", url=btn["url"]))
    return b.as_markup()

BUTTON_INSTRUCTIONS = (
    "🔗 <b>Add URL Buttons</b> (optional)\n\n"
    "Format — one per line:\n"
    "<code>Button Text | https://url</code>\n\n"
    "Example:\n"
    "<code>Join Channel | https://t.me/mychan</code>\n"
    "<code>Visit Site   | https://example.com</code>\n\n"
    "Send <b>skip</b> to add no buttons."
)

async def safe_answer(call, text="", alert=False):
    try: await call.answer(text, show_alert=alert)
    except Exception: pass

async def _get_campaign_limit(uid):
    user = await users_col.find_one({"telegram_id": uid})
    if uid in ADMINS:
        return 999
    if user and user.get("is_premium"):
        prem = await get_premium_limits()
        return 999 if prem["campaigns"] == 0 else prem["campaigns"]
    lims = await get_free_limits()
    return lims["campaigns"]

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
            f"❌ <b>Campaign limit reached ({count}/{limit})!</b>\n\nUpgrade to Premium."
        )
    await state.update_data(_uid=uid)
    await state.set_state(CampaignWizard.name)
    await msg.answer("📣 <b>New Campaign</b>\n\nStep 1 — Enter a name for this campaign:")

@router.message(CampaignWizard.name)
async def step_name(msg: types.Message, state: FSMContext):
    await state.update_data(name=msg.text.strip())
    await state.set_state(CampaignWizard.text)
    await msg.answer("Step 2 — Enter the <b>message text</b>:\n(HTML: <b>bold</b>, <i>italic</i>, <code>code</code>)")

@router.message(CampaignWizard.text)
async def step_text(msg: types.Message, state: FSMContext):
    # Fix 9: use html_text to preserve bold, italic, tg-emoji tags exactly as typed
    await state.update_data(text=msg.html_text or msg.text or "")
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
    raw = msg.text.strip()
    parsed = [] if raw.lower() == "skip" else parse_buttons(raw)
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
    await _ask_groups(call.message, state)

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
    await _ask_groups(msg, state)

async def _ask_groups(msg, state):
    """Item 6: Group type picker — public only / private only / both / custom links."""
    await state.set_state(CampaignWizard.group_type)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🌐 All Public Groups",  callback_data="gtype_public"))
    b.row(InlineKeyboardButton(text="🔒 All Private Groups", callback_data="gtype_private"))
    b.row(InlineKeyboardButton(text="🔀 Both Public & Private", callback_data="gtype_both"))
    b.row(InlineKeyboardButton(text="✏️ Enter Links Manually",  callback_data="gtype_custom"))
    await msg.answer(
        "Step 5 — <b>Which groups should this campaign target?</b>\n\n"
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
                "Step 5b — Enter group usernames or links (comma/newline):\n"
                "<code>@group1, @group2, https://t.me/+HASH</code>"
            )
        except Exception:
            await call.message.answer(
                "Step 5b — Enter group usernames or links (comma/newline):\n"
                "<code>@group1, @group2, https://t.me/+HASH</code>"
            )
        return

    # Auto-fetch based on type
    data     = await state.get_data()
    uid      = data.get("_uid") or call.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        await call.message.answer("❌ No accounts linked."); await state.clear(); return

    inc_pub  = gtype in ("public",  "both")
    inc_priv = gtype in ("private", "both")
    # Store group_type so _fetch_per_account_groups can use it
    await state.update_data(
        group_type=gtype,
        selected_phones=[a["phone"] for a in accounts],
        all_accounts=accounts,
    )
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
    raw    = msg.text.replace("\n", ",")
    groups = [g.strip().lstrip("@") for g in raw.split(",") if g.strip()]
    if not groups:
        await msg.answer("⚠️ Enter at least one group."); return
    data     = await state.get_data()
    uid      = data.get("_uid") or msg.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        await msg.answer("❌ No accounts linked."); await state.clear(); return
    await state.update_data(groups=groups, selected_phones=[], all_accounts=accounts)
    await _ask_exclude_groups(msg, state)


# Item 7: exclude groups step
async def _ask_exclude_groups(msg, state: FSMContext):
    from database import get_setting
    admin_enabled = await get_setting("exclude_groups_enabled", True)
    if not admin_enabled:
        # Admin has disabled exclude feature — skip straight to account picker
        await _proceed_to_accounts(msg, state)
        return

    await state.set_state(CampaignWizard.exclude_groups)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⏭️ Skip — No Exclusions", callback_data="exclude_skip"))
    await msg.answer(
        "Step 5c — <b>Exclude Groups</b> (optional)\n\n"
        "Send the usernames or links of groups to <b>exclude</b> from this campaign, "
        "separated by commas:\n"
        "<code>@group1, https://t.me/group2</code>\n\n"
        "Or tap <b>Skip</b> to target all fetched groups.",
        reply_markup=b.as_markup()
    )

@router.callback_query(F.data == "exclude_skip", CampaignWizard.exclude_groups)
async def cb_exclude_skip(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    await _proceed_to_accounts(call.message, state)

@router.message(CampaignWizard.exclude_groups)
async def step_exclude_groups(msg: types.Message, state: FSMContext):
    raw      = msg.text.replace("\n", ",")
    excludes = set(
        g.strip().lstrip("@").replace("https://t.me/", "").replace("http://t.me/", "")
        for g in raw.split(",") if g.strip()
    )
    data   = await state.get_data()
    groups = data.get("groups", [])
    # Filter out excluded groups (match by username portion)
    filtered = [
        g for g in groups
        if g.lstrip("@").replace("https://t.me/", "") not in excludes
    ]
    removed = len(groups) - len(filtered)
    await state.update_data(groups=filtered)
    await msg.answer(f"✅ {removed} group(s) excluded. {len(filtered)} remaining.")
    await _proceed_to_accounts(msg, state)

async def _proceed_to_accounts(msg, state: FSMContext):
    data     = await state.get_data()
    accounts = data.get("all_accounts") or await get_user_accounts(
        data.get("_uid") or 0
    )
    await state.update_data(selected_phones=[], all_accounts=accounts)
    await state.set_state(CampaignWizard.accounts)
    await msg.answer("Step 6 — Choose accounts to send from:",
                     reply_markup=account_picker_keyboard(accounts, []))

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
    await state.update_data(accounts_used="/all")
    await state.set_state(CampaignWizard.delay_groups)
    try: await call.message.edit_text("Step 7 — Delay between groups (seconds):")
    except Exception: pass

@router.callback_query(F.data == "acc_confirm", CampaignWizard.accounts)
async def acc_confirm(call: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    sel  = data.get("selected_phones", [])
    if not sel:
        await safe_answer(call, "⚠️ Select at least one or tap Use ALL.", alert=True); return
    await safe_answer(call, f"✅ {len(sel)} account(s) confirmed")
    await state.update_data(accounts_used=",".join(sel))
    await state.set_state(CampaignWizard.delay_groups)
    try: await call.message.edit_text("Step 7 — Delay between groups (seconds):")
    except Exception: pass

@router.message(CampaignWizard.delay_groups)
async def step_delay_groups(msg: types.Message, state: FSMContext):
    try: await state.update_data(delay_groups=int(msg.text))
    except ValueError: await msg.answer("⚠️ Enter a number:"); return
    await state.set_state(CampaignWizard.delay_messages)
    await msg.answer("Step 8 — Delay between messages per group (seconds):")

@router.message(CampaignWizard.delay_messages)
async def step_delay_messages(msg: types.Message, state: FSMContext):
    try: await state.update_data(delay_messages=int(msg.text))
    except ValueError: await msg.answer("⚠️ Enter a number:"); return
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
    user = await users_col.find_one({"telegram_id": uid})
    is_premium = bool(user and user.get("is_premium")) or uid in ADMINS
    if not is_premium:
        # Skip auto-reply step for free users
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
        "Send your auto-reply text, or tap <b>Skip</b>:",
        reply_markup=b.as_markup()
    )

@router.callback_query(F.data == "auto_reply_skip", CampaignWizard.auto_reply)
async def auto_reply_skip_cb(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    await state.update_data(auto_reply_message="", auto_reply_enabled=False)
    await _finish_campaign(call.message, state)

@router.message(CampaignWizard.auto_reply)
async def step_auto_reply(msg: types.Message, state: FSMContext):
    await state.update_data(auto_reply_message=msg.text.strip(), auto_reply_enabled=True)
    await msg.answer("✅ Auto-reply message saved!")
    await _finish_campaign(msg, state)

async def _finish_campaign(msg, state: FSMContext):
    data         = await state.get_data()
    uid          = data.get("_uid") or msg.from_user.id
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
        f"✅ <b>Campaign '{data['name']}' launched!</b>\n\n"
        f"📋 {acc_lbl} | {len(data['groups'])} groups | {ri_lbl}\n"
        f"💬 Auto-reply: {ar_lbl}\n"
        f"📊 Slots: {count}/{limit}"
    )
    task = asyncio.create_task(schedule_campaign(str(campaign_id)))
    task_registry.register(str(campaign_id), task)
    await state.clear()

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
        return await msg.answer(f"❌ Campaign limit reached ({count}/{limit}).")
    await state.update_data(_uid=uid)
    await state.set_state(LinkImportState.waiting_link)
    await msg.answer(
        "🔗 <b>Forward Post Campaign</b>\n\n"
        "Send a public post link:\n<code>https://t.me/channel/123</code>\n\n"
        "The post will be forwarded as-is to all target groups."
    )

@router.message(LinkImportState.waiting_link)
async def link_step(msg: types.Message, state: FSMContext):
    link  = msg.text.strip()
    match = re.match(r"https?://t\.me/([^/]+)/(\d+)", link)
    if not match:
        await msg.answer("❌ Invalid format. Must be like: https://t.me/channel/123"); return
    chat_id = match.group(1)
    msg_id  = int(match.group(2))
    data    = await state.get_data()
    uid     = data.get("_uid") or msg.from_user.id
    try:
        fwd = await msg.bot.forward_message(uid, f"@{chat_id}", msg_id)
        await state.update_data(
            forwarded_from=chat_id,
            forwarded_msg_id=msg_id,
            forward_file_id=_extract_file_id(fwd),
            forward_media_type=_extract_media_type(fwd),
            forward_caption=fwd.caption or fwd.text or "",
        )
        await msg.answer("✅ Post fetched!\n\nStep 2 — Enter a name for this campaign:")
        await state.set_state(LinkImportState.waiting_name)
    except Exception as e:
        await msg.answer(f"❌ Could not fetch post: {e}")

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
    await state.update_data(name=msg.text.strip())
    # Item 8: Ask accounts FIRST, then fetch groups per account
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        b = InlineKeyboardBuilder()
        b.row(InlineKeyboardButton(text="👤 Add Account", callback_data="menu_accounts"))
        await msg.answer("❌ No accounts linked. Add one first.", reply_markup=b.as_markup())
        await state.clear(); return
    await state.update_data(selected_phones=[], all_accounts=accounts)
    await state.set_state(LinkImportState.waiting_accounts)
    await msg.answer(
        "Step 3 — Choose <b>accounts</b> to use for this campaign:\n"
        "<i>Groups will be fetched per-account separately.</i>",
        reply_markup=account_picker_keyboard(accounts, [])
    )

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
    raw      = msg.text.replace("\n", ",")
    excludes = {
        g.strip().lstrip("@").replace("https://t.me/", "")
        for g in raw.split(",") if g.strip()
    }
    data   = await state.get_data()
    groups = data.get("groups", [])
    per_ag = data.get("per_account_groups", {})
    def _keep(g):
        return g.lstrip("@").replace("https://t.me/", "") not in excludes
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
    accounts = data.get("all_accounts", [])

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
    raw    = msg.text.replace("\n", ",")
    groups = [g.strip().lstrip("@") for g in raw.split(",") if g.strip()]
    if not groups: await msg.answer("⚠️ Enter at least one group."); return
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
    await _fetch_per_account_groups(call.message, state, accounts, flow="link")

@router.callback_query(F.data == "acc_confirm", LinkImportState.waiting_accounts)
async def link_acc_confirm(call: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    sel  = data.get("selected_phones", [])
    if not sel: await safe_answer(call, "⚠️ Select at least one.", alert=True); return
    await safe_answer(call, f"✅ {len(sel)} confirmed")
    await state.update_data(accounts_used=",".join(sel))
    accounts = [a for a in data.get("all_accounts", []) if a["phone"] in sel]
    await _fetch_per_account_groups(call.message, state, accounts, flow="link")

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
    try: await state.update_data(delay_groups=int(msg.text))
    except ValueError: await msg.answer("⚠️ Number please:"); return
    await state.set_state(LinkImportState.waiting_delay_messages)
    await msg.answer("Step 5 — Delay between messages per group (seconds):")

@router.message(LinkImportState.waiting_delay_messages)
async def link_delay_m(msg: types.Message, state: FSMContext):
    try: await state.update_data(delay_messages=int(msg.text))
    except ValueError: await msg.answer("⚠️ Number please:"); return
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
    user = await users_col.find_one({"telegram_id": uid})
    is_premium = bool(user and user.get("is_premium")) or uid in ADMINS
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
    await state.update_data(auto_reply_message=msg.text.strip(), auto_reply_enabled=True)
    await msg.answer("✅ Auto-reply saved!")
    await _finish_link_campaign(msg, state)

async def _finish_link_campaign(msg, state: FSMContext):
    data = await state.get_data()
    uid  = data.get("_uid") or msg.from_user.id
    ri   = data.get("repeat_interval", 0)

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
        per_account_groups=data.get("per_account_groups", {}),  # Item 8
    )
    ar_lbl = "✅ ON" if data.get("auto_reply_enabled") else "❌ OFF"
    await msg.answer(
        f"✅ <b>Forward Campaign '{data['name']}' launched!</b>\n\n"
        f"📋 {len(data['groups'])} groups | {'once' if ri == 0 else f'every {ri}s'}\n"
        f"💬 Auto-reply: {ar_lbl}"
    )
    task = asyncio.create_task(schedule_campaign(str(campaign_id)))
    task_registry.register(str(campaign_id), task)
    await state.clear()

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
    await msg.answer(f"📣 <b>Your Campaigns ({len(campaigns)}/{limit})</b>")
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
        # Item 5: show intervals in the listing
        intervals_line = (
            f"⏱ Groups: {dg}s | Msgs: {dm}s | Repeat: {ri_lbl}"
        )
        await msg.answer(
            f"{status_icon(status)} <b>{c['name']}</b>{btn_tag} {ar}\n"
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
    try: await call.message.edit_text(f"🗑️ Deleted. Slots: {count}/{limit}", reply_markup=b.as_markup())
    except Exception: pass

@router.callback_query(F.data.startswith("camp_logs:"))
async def cb_logs(call: types.CallbackQuery):
    await safe_answer(call, "Loading...")
    asyncio.create_task(_send_logs(call))

# ── Item 5: Preview message ───────────────────────────────────────────────────

@router.callback_query(F.data.startswith("camp_preview:"))
async def cb_preview(call: types.CallbackQuery):
    await safe_answer(call, "Loading preview...")
    from database import db
    cid = call.data.split(":")[1]
    try:
        campaign = await db.campaigns.find_one({"_id": ObjectId(cid)})
        if not campaign:
            await call.message.answer("❌ Campaign not found."); return
        name       = campaign.get("name", "?")
        text       = campaign.get("text", "") or ""
        media_id   = campaign.get("media_path")
        media_type = campaign.get("media_type")
        buttons    = campaign.get("buttons", [])
        preview_kb = build_inline_url_keyboard(buttons)

        # Fix 9: send header separately so the campaign message itself is
        # rendered exactly as it will appear — full HTML, premium emojis intact.
        await call.message.answer(f"👁 <b>Preview: {name}</b>")

        if media_id and media_type:
            try:
                if media_type == "photo":
                    await call.message.answer_photo(
                        media_id, caption=text or None,
                        parse_mode="HTML", reply_markup=preview_kb
                    )
                elif media_type == "video":
                    await call.message.answer_video(
                        media_id, caption=text or None,
                        parse_mode="HTML", reply_markup=preview_kb
                    )
                elif media_type == "animation":
                    await call.message.answer_animation(
                        media_id, caption=text or None,
                        parse_mode="HTML", reply_markup=preview_kb
                    )
                elif media_type == "sticker":
                    await call.message.answer_sticker(media_id)
                    if text:
                        await call.message.answer(
                            text, parse_mode="HTML", reply_markup=preview_kb
                        )
                else:
                    await call.message.answer(
                        text or "(media only)", parse_mode="HTML", reply_markup=preview_kb
                    )
            except Exception as _pe:
                await call.message.answer(
                    f"⚠️ Media preview error: {_pe}\n\n{text}",
                    parse_mode="HTML", reply_markup=preview_kb
                )
        elif text:
            await call.message.answer(text, parse_mode="HTML", reply_markup=preview_kb)
        else:
            await call.message.answer("(no text or media in this campaign)")
    except Exception as e:
        try: await call.message.answer(f"⚠️ Preview error: {e}")
        except Exception: pass

# ── Item 5: Edit intervals ────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("camp_edit_intervals:"))
async def cb_edit_intervals(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    cid = call.data.split(":")[1]
    from database import db
    campaign = await db.campaigns.find_one({"_id": ObjectId(cid)})
    if not campaign:
        await call.message.answer("❌ Campaign not found."); return
    status = campaign.get("status", "stopped")
    # Warn if not stopped
    warn = ""
    if status != "stopped":
        warn = "\n\n⚠️ <b>Stop the campaign before editing intervals</b> — restart it after saving."
    await state.update_data(_edit_cid=cid)
    await state.set_state(EditIntervalState.waiting_values)
    dg = int(campaign.get("interval_between_groups",   campaign.get("delay_group",  10)))
    dm = int(campaign.get("interval_between_messages", campaign.get("delay_msg",    15)))
    ri = int(campaign.get("repeat_interval", 0))
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="❌ Cancel", callback_data="menu_campaigns"))
    await call.message.answer(
        f"⏱ <b>Edit Intervals for «{campaign['name']}»</b>{warn}\n\n"
        f"Current:\n"
        f"  • Between groups: <code>{dg}s</code>\n"
        f"  • Between messages: <code>{dm}s</code>\n"
        f"  • Repeat interval: <code>{ri}s</code> ({'once' if ri == 0 else f'every {ri}s'})\n\n"
        f"Send new values as three numbers separated by spaces:\n"
        f"<code>delay_groups delay_messages repeat_interval</code>\n"
        f"Example: <code>30 20 3600</code>",
        reply_markup=b.as_markup()
    )

@router.message(EditIntervalState.waiting_values)
async def step_edit_intervals(msg: types.Message, state: FSMContext):
    parts = msg.text.strip().split()
    if len(parts) != 3:
        await msg.answer("⚠️ Send exactly 3 numbers: delay_groups delay_messages repeat_interval"); return
    try:
        dg, dm, ri = int(parts[0]), int(parts[1]), int(parts[2])
        if dg < 0 or dm < 0 or ri < 0: raise ValueError
    except ValueError:
        await msg.answer("⚠️ All three must be non-negative integers."); return
    data = await state.get_data()
    cid  = data.get("_edit_cid")
    if not cid:
        await msg.answer("⚠️ Session expired."); await state.clear(); return
    from database import db
    await db.campaigns.update_one(
        {"_id": ObjectId(cid)},
        {"$set": {
            "interval_between_groups":   dg,
            "interval_between_messages": dm,
            "repeat_interval":           ri,
        }}
    )
    await state.clear()
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="◀️ My Campaigns", callback_data="menu_campaigns"))
    await msg.answer(
        f"✅ <b>Intervals updated!</b>\n\n"
        f"⏱ Groups: <code>{dg}s</code>\n"
        f"💬 Messages: <code>{dm}s</code>\n"
        f"🔁 Repeat: <code>{'once' if ri == 0 else f'every {ri}s'}</code>\n\n"
        f"Restart the campaign to apply.",
        reply_markup=b.as_markup()
    )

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
