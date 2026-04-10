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
    groups          = State()
    accounts        = State()
    delay_groups    = State()
    delay_messages  = State()
    repeat_interval = State()
    auto_reply      = State()   # Item 8: optional auto-reply to campaign messages

class LinkImportState(StatesGroup):
    waiting_link           = State()
    waiting_name           = State()
    waiting_buttons        = State()
    waiting_groups         = State()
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
    "🎨 <b>Add Coloured URL Buttons</b> (optional)\n\n"
    "Format — one per line:\n"
    "<code>Button Text | https://url | color</code>\n\n"
    "Colors: <b>blue</b>  <b>green</b>  <b>red</b>\n\n"
    "Example:\n"
    "<code>Join Channel | https://t.me/mychan | green</code>\n"
    "<code>Visit Site   | https://example.com | blue</code>\n"
    "<code>Remove Me    | https://example.com | red</code>\n\n"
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
    await state.update_data(text=msg.text)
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

@router.message(CampaignWizard.media)
async def step_media(msg: types.Message, state: FSMContext):
    fid = mtype = None
    if msg.photo:       fid, mtype = msg.photo[-1].file_id, "photo"
    elif msg.video:     fid, mtype = msg.video.file_id,     "video"
    elif msg.animation: fid, mtype = msg.animation.file_id, "animation"
    elif msg.sticker:   fid, mtype = msg.sticker.file_id,   "sticker"
    elif msg.audio:     fid, mtype = msg.audio.file_id,     "audio"
    elif msg.voice:     fid, mtype = msg.voice.file_id,     "voice"
    elif msg.document:  fid, mtype = msg.document.file_id,  "document"
    else:
        await msg.answer("⚠️ Unsupported media. Send photo/video/sticker/GIF/audio or tap Skip.")
        return
    await state.update_data(media=fid, media_type=mtype)
    await msg.answer(f"✅ {mtype} saved.")
    await _ask_groups(msg, state)

async def _ask_groups(msg, state):
    await state.set_state(CampaignWizard.groups)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📋 All Joined Groups", callback_data="groups_all"))
    await msg.answer(
        "Step 5 — Enter <b>target group usernames</b> (comma/newline):\n"
        "<code>@group1, @group2</code>\n\n"
        "Or tap <b>All Joined Groups</b>:",
        reply_markup=b.as_markup()
    )

# Item 12: send "fetching" message immediately, delete after done
@router.callback_query(F.data == "groups_all", CampaignWizard.groups)
async def groups_all(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    wait_msg = await call.message.answer(
        "⏳ <b>Fetching your joined groups...</b>\n\nPlease wait, this may take a few seconds."
    )
    from services.group_scraper import fetch_joined_public_groups
    data     = await state.get_data()
    uid      = data.get("_uid") or call.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        try: await wait_msg.delete()
        except Exception: pass
        await call.message.answer("❌ No accounts linked. Add one from the main menu.")
        await state.clear(); return
    all_groups = []
    for acc in accounts:
        try:
            gs = await fetch_joined_public_groups(acc["session_string"])
            all_groups.extend(gs)
        except Exception:
            pass
    all_groups = list(dict.fromkeys(g.lstrip("@") for g in all_groups if g))
    try: await wait_msg.delete()
    except Exception: pass
    if not all_groups:
        await call.message.answer("⚠️ No joined groups found. Please enter them manually."); return
    await state.update_data(groups=all_groups, selected_phones=[], all_accounts=accounts)
    await state.set_state(CampaignWizard.accounts)
    await call.message.answer(
        f"✅ <b>{len(all_groups)} joined groups found!</b>\n\nStep 6 — Choose accounts to send from:",
        reply_markup=account_picker_keyboard(accounts, [])
    )

@router.message(CampaignWizard.groups)
async def step_groups(msg: types.Message, state: FSMContext):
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
    await state.set_state(CampaignWizard.accounts)
    await msg.answer("Step 6 — Choose accounts to send from:", reply_markup=account_picker_keyboard(accounts, []))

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
    # Item 8: ask auto-reply
    await state.set_state(CampaignWizard.auto_reply)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⏭️ Skip — No Auto-Reply", callback_data="auto_reply_skip"))
    await msg.answer(
        "Step 10 — <b>Auto-Reply</b> (optional)\n\n"
        "When someone replies to your campaign message in a group, "
        "the bot will automatically send this reply.\n\n"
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
    # Item 11: NO button step for forward campaigns — go straight to groups
    await _ask_link_groups(msg, state)

async def _ask_link_groups(msg, state):
    await state.set_state(LinkImportState.waiting_groups)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📋 All Joined Groups", callback_data="groups_all"))
    await msg.answer(
        "Step 3 — Enter group usernames (comma/newline):\n<code>@group1, @group2</code>\n\nOr tap All Joined Groups:",
        reply_markup=b.as_markup()
    )

# Item 12: "fetching" wait message for forward campaign groups_all too
@router.callback_query(F.data == "groups_all", LinkImportState.waiting_groups)
async def link_groups_all(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call)
    wait_msg = await call.message.answer(
        "⏳ <b>Fetching your joined groups...</b>\n\nPlease wait, this may take a few seconds."
    )
    from services.group_scraper import fetch_joined_public_groups
    data     = await state.get_data()
    uid      = data.get("_uid") or call.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts:
        try: await wait_msg.delete()
        except Exception: pass
        await call.message.answer("❌ No accounts linked."); await state.clear(); return
    all_groups = []
    for acc in accounts:
        try:
            gs = await fetch_joined_public_groups(acc["session_string"])
            all_groups.extend(gs)
        except Exception:
            pass
    all_groups = list(dict.fromkeys(g.lstrip("@") for g in all_groups if g))
    try: await wait_msg.delete()
    except Exception: pass
    if not all_groups:
        await call.message.answer("⚠️ No joined groups found. Enter manually."); return
    await state.update_data(groups=all_groups, selected_phones=[], all_accounts=accounts)
    await state.set_state(LinkImportState.waiting_accounts)
    await call.message.answer(
        f"✅ <b>{len(all_groups)} joined groups found!</b>\n\nChoose accounts to send from:",
        reply_markup=account_picker_keyboard(accounts, [])
    )

@router.message(LinkImportState.waiting_groups)
async def link_groups_step(msg: types.Message, state: FSMContext):
    raw    = msg.text.replace("\n", ",")
    groups = [g.strip().lstrip("@") for g in raw.split(",") if g.strip()]
    if not groups: await msg.answer("⚠️ Enter at least one group."); return
    data     = await state.get_data()
    uid      = data.get("_uid") or msg.from_user.id
    accounts = await get_user_accounts(uid)
    if not accounts: await msg.answer("❌ No accounts linked."); await state.clear(); return
    await state.update_data(groups=groups, selected_phones=[], all_accounts=accounts)
    await state.set_state(LinkImportState.waiting_accounts)
    await msg.answer("Choose accounts:", reply_markup=account_picker_keyboard(accounts, []))

@router.callback_query(F.data == "acc_all", LinkImportState.waiting_accounts)
async def link_acc_all(call: types.CallbackQuery, state: FSMContext):
    await safe_answer(call, "✅ All accounts selected")
    await state.update_data(accounts_used="/all")
    await state.set_state(LinkImportState.waiting_delay_groups)
    try: await call.message.edit_text("Step 4 — Delay between groups (seconds):")
    except Exception: pass

@router.callback_query(F.data == "acc_confirm", LinkImportState.waiting_accounts)
async def link_acc_confirm(call: types.CallbackQuery, state: FSMContext):
    data = await state.get_data()
    sel  = data.get("selected_phones", [])
    if not sel: await safe_answer(call, "⚠️ Select at least one.", alert=True); return
    await safe_answer(call, f"✅ {len(sel)} confirmed")
    await state.update_data(accounts_used=",".join(sel))
    await state.set_state(LinkImportState.waiting_delay_groups)
    try: await call.message.edit_text("Step 4 — Delay between groups (seconds):")
    except Exception: pass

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
    # Item 8: ask auto-reply for forward campaigns too
    await state.set_state(LinkImportState.waiting_auto_reply)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="⏭️ Skip — No Auto-Reply", callback_data="link_auto_reply_skip"))
    await msg.answer(
        "Step 7 — <b>Auto-Reply</b> (optional)\n\n"
        "When someone replies to your forwarded post in a group, "
        "the bot will automatically send this reply.\n\n"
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
        buttons=[],  # Item 11: no buttons on forward campaigns
        auto_reply_message=data.get("auto_reply_message", ""),
        auto_reply_enabled=data.get("auto_reply_enabled", False),
        watermark_bot_username=bot_wm,
        watermark_updates_channel=updates_wm,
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
        ri_lbl = "once" if ri == 0 else f"every {ri}s"
        btns   = c.get("buttons", [])
        ar     = "💬" if c.get("auto_reply_enabled") else ""
        btn_tag = f" [{len(btns)} btns]" if btns else ""
        await msg.answer(
            f"{status_icon(status)} <b>{c['name']}</b>{btn_tag} {ar}\n"
            f"<code>{status}</code> | {ri_lbl} | {len(groups)} groups",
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
