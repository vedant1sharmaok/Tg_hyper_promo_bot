"""
handlers/multi_campaign.py — 🎲 Multi-Message campaign.

One campaign holds 2..10 messages (text + optional media each). While running, every
group gets one of the messages picked at random (shuffled "bag" so all messages are used
evenly and the same text is not posted to consecutive groups). Everything else — group
type picker, exclusions, accounts, delays, repeat, auto-reply — works like the normal
campaign wizard.

Wizard is covered by utils/wizard_guard (5-min inactivity timeout + spam protection).
"""
import asyncio
import logging

from aiogram import Router, types, F
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton

from database import get_setting, get_user_limits, MULTI_MESSAGE_HARD_CAP
from services.accounts import get_user_accounts
from services.campaigns import save_campaign, count_user_campaigns
from handlers.message import schedule_campaign
from campaign_tasks import task_registry
from utils.link_parser import normalize_group_list, group_key
from utils import wizard_guard
from handlers import campaign as base          # reuse helpers of the normal wizard
from utils.raw_zone import raw
from utils import ui

logger = logging.getLogger("handlers.multi_campaign")
router = Router()


class MultiCampaignWizard(StatesGroup):
    name            = State()
    msg_text        = State()
    msg_media       = State()
    more            = State()
    buttons         = State()
    group_type      = State()
    groups          = State()
    exclude_groups  = State()
    accounts        = State()
    delay_groups    = State()
    delay_messages  = State()
    repeat_interval = State()
    auto_reply      = State()


# ── /cancel and stray commands ────────────────────────────────────────────────
# This router is registered BEFORE campaign_router, whose generic /cancel therefore never saw
# messages sent during these wizards: the step handlers below swallowed "/cancel" as input
# (it became the campaign name / a message text). These two handlers must stay FIRST.
_ANY_CAMPAIGN_WIZARD = StateFilter(MultiCampaignWizard, base.CampaignWizard, base.LinkImportState)


@router.message(Command("cancel"), _ANY_CAMPAIGN_WIZARD)
async def cancel_any_campaign_wizard(msg: types.Message, state: FSMContext):
    await state.clear()
    wizard_guard.reset_user(msg.from_user.id)
    await msg.answer("❌ Campaign creation cancelled. Nothing was saved.",
                     reply_markup=_kb([("🏠 Main Menu", "menu_main")]))


@router.message(F.text.startswith("/"), _ANY_CAMPAIGN_WIZARD)
async def stray_command_in_wizard(msg: types.Message):
    await msg.answer("⚠️ You're in the middle of creating a campaign — that command wasn't saved as input.\n"
                     "Continue with the current step, or send /cancel to stop.")


def _kb(*rows):
    b = InlineKeyboardBuilder()
    for r in rows:
        b.row(*[InlineKeyboardButton(text=t, callback_data=c) for t, c in r])
    return b.as_markup()


# ── entry ─────────────────────────────────────────────────────────────────────

async def start_multi(msg: types.Message, state: FSMContext, uid: int):
    accounts = await get_user_accounts(uid)
    if not accounts:
        return await msg.answer(
            "❌ <b>No accounts linked!</b>\n\nAdd a Telegram account first.",
            reply_markup=_kb([("👤 Add Account", "menu_accounts")], [("🏠 Main Menu", "menu_main")]))
    count = await count_user_campaigns(uid)
    limit = await base._get_campaign_limit(uid)
    if count >= limit:
        return await msg.answer(f"❌ <b>Campaign limit reached ({count}/{base._slots(limit)})!</b>\n\nUpgrade to Premium.")
    limits = await get_user_limits(uid)
    await state.clear()
    await state.update_data(_uid=uid, messages=[], max_msgs=limits["max_messages"],
                            selected_phones=[], all_accounts=accounts)
    await _ask_name(
        msg, state,
        intro="🎲 <b>Multi-Message Campaign</b>\n\n"
              f"Add up to <b>{limits['max_messages']}</b> different messages. Each group receives one of them "
              "<b>at random</b>, so your ads look different in every group.\n\n")


async def _ask_name(msg, state: FSMContext, intro: str = ""):
    await state.set_state(MultiCampaignWizard.name)
    await msg.answer(f"{intro}Step 1 — Enter a <b>name</b> for this campaign:\n"
                     "<i>/cancel to stop · expires after 5 minutes of inactivity</i>")


async def _ask_accounts(msg, state: FSMContext):
    """Right before the groups: the groups are fetched from the accounts picked here."""
    data = await state.get_data()
    await state.set_state(MultiCampaignWizard.accounts)
    await msg.answer(
        "Next — Choose the <b>accounts</b> to send from:\n"
        "<i>Groups are fetched from the accounts you pick.</i>",
        reply_markup=base.account_picker_keyboard(data.get("all_accounts", []), data.get("selected_phones") or []))


@router.callback_query(F.data == "camp_multi")
async def cb_multi(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await start_multi(call.message, state, call.from_user.id)


@router.message(Command("multi_campaign"))
async def cmd_multi(msg: types.Message, state: FSMContext):
    await start_multi(msg, state, msg.from_user.id)


@router.message(MultiCampaignWizard.name)
async def step_name(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    name = await base._check_name(msg, state, msg.text, data["_uid"])
    if not name:
        return
    await state.update_data(name=name)
    await _ask_text(msg, state)


# ── collecting messages ───────────────────────────────────────────────────────

async def _ask_text(msg, state: FSMContext):
    data = await state.get_data()
    n, cap = len(data["messages"]) + 1, data["max_msgs"]
    await state.set_state(MultiCampaignWizard.msg_text)
    await msg.answer(f"✉️ <b>Message {n}/{cap}</b> — send the text exactly as you want it posted:\n"
                     "<i>Formatting and ✨ premium emojis are kept automatically - no codes needed.</i>")


@router.message(MultiCampaignWizard.msg_text)
async def step_text(msg: types.Message, state: FSMContext):
    text = base.capture_html(msg)
    if not text:
        return await msg.answer("⚠️ Please send the message text.")
    await state.update_data(cur_text=text)
    await state.set_state(MultiCampaignWizard.msg_media)
    await msg.answer("Attach <b>photo / video / GIF / sticker</b> for this message, or skip:",
                     reply_markup=_kb([("⏭️ Skip Media", "mm_media_skip")]))


async def _store_message(msg, state: FSMContext, media=None, media_type=None):
    data = await state.get_data()
    text = data.get("cur_text", "")
    sig = (text.strip(), media)
    if any((m["text"].strip(), m.get("media_path")) == sig for m in data["messages"]):
        await msg.answer("⚠️ That message is identical to one you already added — skipped.")
    else:
        data["messages"].append({"text": text, "media_path": media, "media_type": media_type})
        await state.update_data(messages=data["messages"])
    await _after_message(msg, state)


async def _after_message(msg, state: FSMContext):
    data = await state.get_data()
    k, cap = len(data["messages"]), data["max_msgs"]
    if k >= cap:
        await msg.answer(f"✅ {k}/{cap} messages added (maximum reached).")
        return await _ask_buttons(msg, state)
    await state.set_state(MultiCampaignWizard.more)
    rows = [[(f"➕ Add message {k + 1}/{cap}", "mm_add")]]
    if k >= 1:
        rows.append([("✅ Done — continue", "mm_done")])
    if k == 1:
        await msg.answer("✅ Message 1 saved. Add at least one more for random rotation, or continue with just one.",
                         reply_markup=_kb(*rows))
    else:
        await msg.answer(f"✅ {k} messages saved.", reply_markup=_kb(*rows))


@router.callback_query(F.data == "mm_media_skip", MultiCampaignWizard.msg_media)
async def media_skip(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await _store_message(call.message, state)


@router.message(MultiCampaignWizard.msg_media)
async def step_media(msg: types.Message, state: FSMContext):
    fid = mtype = size = None
    for attr, name in (("photo", "photo"), ("video", "video"), ("animation", "animation"),
                       ("sticker", "sticker"), ("audio", "audio"), ("voice", "voice"),
                       ("document", "document")):
        obj = getattr(msg, attr, None)
        if obj:
            if isinstance(obj, list): obj = obj[-1]
            fid, mtype, size = obj.file_id, name, getattr(obj, "file_size", 0) or 0
            break
    if not fid:
        return await msg.answer("⚠️ Unsupported media. Send photo/video/GIF/sticker or tap Skip.")
    if size > base.MAX_MEDIA_BYTES:
        return await msg.answer(f"❌ File too large ({size / 1048576:.1f} MB). Max is 1.5 MB — compress it or Skip.")
    await msg.answer(f"✅ {mtype} saved.")
    await _store_message(msg, state, fid, mtype)


@router.callback_query(F.data == "mm_add", MultiCampaignWizard.more)
async def add_more(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await _ask_text(call.message, state)


@router.callback_query(F.data == "mm_done", MultiCampaignWizard.more)
async def done(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await _ask_buttons(call.message, state)


@router.message(MultiCampaignWizard.more)
async def more_text(msg: types.Message):
    await msg.answer("Use the buttons above: ➕ Add message or ✅ Done.")


# ── shared buttons ────────────────────────────────────────────────────────────

async def _ask_buttons(msg, state: FSMContext):
    await state.set_state(MultiCampaignWizard.buttons)
    await msg.answer("Next — " + base.BUTTON_INSTRUCTIONS + "\n<i>Buttons are added under every message.</i>",
                     reply_markup=_kb([("⏭️ Skip Buttons", "mm_btn_skip")]))


@router.callback_query(F.data == "mm_btn_skip", MultiCampaignWizard.buttons)
async def btn_skip(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await state.update_data(buttons=[])
    await _ask_accounts(call.message, state)


@router.message(MultiCampaignWizard.buttons)
async def step_buttons(msg: types.Message, state: FSMContext):
    raw_txt = (msg.text or "").strip()
    parsed = [] if raw_txt.lower() == "skip" else base.parse_buttons(raw_txt)
    if raw_txt.lower() != "skip" and not parsed:
        return await msg.answer("⚠️ I couldn't read any button. Use <code>Button Text | https://url</code> "
                                "(one per line) or tap Skip.")
    await state.update_data(buttons=parsed)
    if parsed:
        await msg.answer(f"✅ {len(parsed)} button(s) saved.")
    await _ask_accounts(msg, state)


# ── groups (same options as the normal wizard) ────────────────────────────────

async def _ask_groups(msg, state: FSMContext):
    await state.set_state(MultiCampaignWizard.group_type)
    await msg.answer(
        "<b>Which groups should this campaign target?</b>\n\n"
        "• <b>Public</b> — groups with a public @username\n"
        "• <b>Private</b> — invite-link groups\n"
        "• <b>Both</b> — all groups your accounts have joined\n"
        "• <b>Manual</b> — paste links/usernames",
        reply_markup=_kb([("🌐 All Public Groups", "mgt_public")], [("🔒 All Private Groups", "mgt_private")],
                         [("🔀 Both Public & Private", "mgt_both")], [("✏️ Enter Links Manually", "mgt_custom")]))


@router.callback_query(F.data.startswith("mgt_"), MultiCampaignWizard.group_type)
async def group_type(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    gtype = call.data.split("_", 1)[1]
    data = await state.get_data()
    uid = data["_uid"]
    all_accs = await get_user_accounts(uid)
    if not all_accs:
        await call.message.answer("❌ No accounts linked."); await state.clear(); return
    chosen = set(data.get("selected_phones") or [])
    accounts = [a for a in all_accs if not chosen or a["phone"] in chosen]      # accounts picked at step 1
    await state.update_data(group_type=gtype, all_accounts=all_accs)
    if gtype == "custom":
        await state.set_state(MultiCampaignWizard.groups)
        await call.message.answer("Enter group usernames or links (comma/newline):\n"
                                  "<code>@group1, https://t.me/group2, https://t.me/+HASH</code>")
        return
    await base._fetch_per_account_groups(
        call.message, state, accounts,
        include_public=gtype in ("public", "both"), include_private=gtype in ("private", "both"),
        flow="wizard")
    groups = (await state.get_data()).get("groups", [])
    if not groups:
        await call.message.answer("⚠️ No groups found. Enter them manually (@usernames or invite links):")
        await state.set_state(MultiCampaignWizard.groups)
        return
    await call.message.answer(f"✅ <b>{len(groups)} groups found.</b>")
    await _ask_exclude(call.message, state)


@router.message(MultiCampaignWizard.groups)
async def step_groups(msg: types.Message, state: FSMContext):
    groups, rejected = normalize_group_list(msg.text)
    if not groups:
        return await msg.answer("⚠️ No valid group found. Send @usernames, t.me links or invite links.")
    if rejected:
        await msg.answer("⚠️ Ignored: " + ", ".join(f"<code>{r[:30]}</code>" for r in rejected[:5]))
    data = await state.get_data()
    phones = data.get("selected_phones") or [a["phone"] for a in data.get("all_accounts", [])]
    await state.update_data(groups=groups, per_account_groups={p: groups for p in phones})
    await _ask_exclude(msg, state)


async def _ask_exclude(msg, state: FSMContext):
    if not await get_setting("exclude_groups_enabled", True):
        return await _ask_delays(msg, state)
    await state.set_state(MultiCampaignWizard.exclude_groups)
    await msg.answer("<b>Exclude groups</b> (optional) — send usernames/links to skip, or tap Skip:",
                     reply_markup=_kb([("⏭️ Skip — No Exclusions", "mm_ex_skip")]))


@router.callback_query(F.data == "mm_ex_skip", MultiCampaignWizard.exclude_groups)
async def ex_skip(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await _ask_delays(call.message, state)


@router.message(MultiCampaignWizard.exclude_groups)
async def step_exclude(msg: types.Message, state: FSMContext):
    excl, _ = normalize_group_list(msg.text)
    keys = {group_key(g) for g in excl}
    data = await state.get_data()
    groups = data.get("groups", [])
    kept = [g for g in groups if group_key(g) not in keys]
    per = {p: [g for g in gs if group_key(g) not in keys] for p, gs in data.get("per_account_groups", {}).items()}
    await state.update_data(groups=kept, per_account_groups=per)
    await msg.answer(f"✅ {len(groups) - len(kept)} excluded, {len(kept)} remaining.")
    await _ask_delays(msg, state)


async def _ask_delays(msg, state: FSMContext):
    await state.set_state(MultiCampaignWizard.delay_groups)
    await msg.answer("Delay between groups (seconds):")


@router.callback_query(F.data.startswith("acc_toggle:"), MultiCampaignWizard.accounts)
async def acc_toggle(call: types.CallbackQuery, state: FSMContext):
    phone = call.data.split(":", 1)[1]
    data = await state.get_data()
    sel = data.get("selected_phones", [])
    sel.remove(phone) if phone in sel else sel.append(phone)
    await state.update_data(selected_phones=sel)
    try: await call.message.edit_reply_markup(reply_markup=base.account_picker_keyboard(data.get("all_accounts", []), sel))
    except Exception: pass
    await call.answer()


async def _accounts_done(call, state, used: str):
    data = await state.get_data()
    update = {"accounts_used": used}
    if used == "/all":
        update["selected_phones"] = [a["phone"] for a in data.get("all_accounts", [])]
    await state.update_data(**update)
    await _ask_groups(call.message, state)


@router.callback_query(F.data == "acc_all", MultiCampaignWizard.accounts)
async def acc_all(call: types.CallbackQuery, state: FSMContext):
    await call.answer("✅ All accounts selected")
    await _accounts_done(call, state, "/all")


@router.callback_query(F.data == "acc_confirm", MultiCampaignWizard.accounts)
async def acc_confirm(call: types.CallbackQuery, state: FSMContext):
    sel = (await state.get_data()).get("selected_phones", [])
    if not sel:
        return await call.answer("⚠️ Select at least one or tap Use ALL.", show_alert=True)
    await call.answer(f"✅ {len(sel)} account(s) confirmed")
    await _accounts_done(call, state, ",".join(sel))


@router.message(MultiCampaignWizard.delay_groups)
async def delay_groups(msg: types.Message, state: FSMContext):
    try: v = int(msg.text)
    except ValueError: return await msg.answer("⚠️ Enter a number:")
    if v < 0: return await msg.answer("⚠️ Enter 0 or more:")
    if not await base._check_delay(msg, (await state.get_data())["_uid"], v): return
    await state.update_data(delay_groups=v)
    await state.set_state(MultiCampaignWizard.delay_messages)
    await msg.answer("Delay between messages per group (seconds):")


@router.message(MultiCampaignWizard.delay_messages)
async def delay_messages(msg: types.Message, state: FSMContext):
    try: v = int(msg.text)
    except ValueError: return await msg.answer("⚠️ Enter a number:")
    if v < 0: return await msg.answer("⚠️ Enter 0 or more:")
    await state.update_data(delay_messages=v)
    await state.set_state(MultiCampaignWizard.repeat_interval)
    await msg.answer("<b>Repeat interval</b> (seconds):\n<code>3600</code> = every hour | <code>0</code> = run once")


@router.message(MultiCampaignWizard.repeat_interval)
async def repeat(msg: types.Message, state: FSMContext):
    try:
        ri = int(msg.text)
        if ri < 0: raise ValueError
    except ValueError:
        return await msg.answer("⚠️ Enter 0 or more:")
    await state.update_data(repeat_interval=ri)
    uid = (await state.get_data())["_uid"]
    if not (await get_user_limits(uid))["auto_reply"]:
        await state.update_data(auto_reply_message="", auto_reply_enabled=False)
        return await _finish(msg, state)
    await state.set_state(MultiCampaignWizard.auto_reply)
    await msg.answer("💎 <b>Auto-Reply</b> (optional)\n\nText sent automatically when someone replies to your post in a group:",
                     reply_markup=_kb([("⏭️ Skip — No Auto-Reply", "mm_ar_skip")]))


@router.callback_query(F.data == "mm_ar_skip", MultiCampaignWizard.auto_reply)
async def ar_skip(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await state.update_data(auto_reply_message="", auto_reply_enabled=False)
    await _finish(call.message, state)


@router.message(MultiCampaignWizard.auto_reply)
async def ar_text(msg: types.Message, state: FSMContext):
    text = base.capture_html(msg)
    if not text:
        return await msg.answer("⚠️ Send the auto-reply text, or tap Skip.")
    await state.update_data(auto_reply_message=text, auto_reply_enabled=True)
    await msg.answer("✅ Auto-reply saved!")
    await _finish(msg, state)


@base.finish_safe
async def _finish(msg, state: FSMContext):
    data = await state.get_data()
    uid = data["_uid"]
    if not await base._begin_finish(msg, state, uid, data["name"]):
        return
    groups, per = await base._apply_group_cap(msg, uid, data["groups"], data.get("per_account_groups", {}))
    messages = data["messages"]
    ri = data.get("repeat_interval", 0)
    cid = await save_campaign(
        owner_id=uid, name=data["name"],
        text=messages[0]["text"], media_path=messages[0].get("media_path"),
        media_type=messages[0].get("media_type"),
        target_groups=groups, accounts_used=data.get("accounts_used", "/all"),
        delay_group=data.get("delay_groups", 10), delay_msg=data.get("delay_messages", 15),
        repeat_interval=ri, buttons=data.get("buttons", []),
        auto_reply_message=data.get("auto_reply_message", ""),
        auto_reply_enabled=data.get("auto_reply_enabled", False),
        watermark_bot_username=await get_setting("watermark_bot_username", ""),
        watermark_updates_channel=await get_setting("watermark_updates_channel", ""),
        per_account_groups=per, messages=messages, campaign_type="multi",
    )
    kb = base.build_inline_url_keyboard(data.get("buttons", []))
    if kb:
        await msg.answer("🎨 Button preview:", reply_markup=kb)
    await msg.answer(
        f"✅ <b>Multi-message campaign '{raw(ui.esc(data['name']))}' launched!</b>\n\n"
        f"🎲 {len(messages)} message(s) rotated randomly\n"
        f"📋 {len(groups)} groups | {'once' if ri == 0 else f'every {ri}s'}",
        reply_markup=base.launched_keyboard(cid))
    task = asyncio.create_task(schedule_campaign(str(cid)))
    task_registry.register(str(cid), task)
    await state.clear()
    wizard_guard.reset_user(uid)
