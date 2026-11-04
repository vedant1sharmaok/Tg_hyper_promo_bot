"""
handlers/autodm.py — 💬 Auto DM (main menu).

The user builds REPLY RULES. Every rule has
  • a mode      👋 First message  - answers only the first message of a brand-new chat (once per person)
                ⚡ Every message  - answers every incoming private message, instantly
  • a message   (formatting + premium emoji are kept)
  • accounts    all accounts, or only the selected ones

So different accounts can have different replies, several accounts can share one reply, and one
account can have a "first message" reply AND an "every message" reply at the same time
(first contact gets the first-message reply, everything after that the every-message reply).

The listening/sending itself is done by services/autodm.py.
"""
import asyncio
import html
import logging
import re
import uuid

from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State

from database import (
    get_autodm, save_autodm, get_user_limits, accounts_col,
    autodm_rules, AUTODM_MAX_RULES,
)
from services.autodm import autodm_manager
from utils.styled_buttons import SB_ROW
from utils.raw_zone import raw

logger = logging.getLogger("handlers.autodm")
router = Router()

MAX_LEN = 1000
MODE_ICON  = {"first": "👋", "every": "⚡"}
MODE_TITLE = {"first": "First message", "every": "Every message"}
MODE_HELP  = {
    "first": "answers only the <b>first message</b> of a new chat - once per person",
    "every": "answers <b>every message</b> a person sends - instantly",
}


class AutoDMStates(StatesGroup):
    waiting_message = State()


# ── helpers ───────────────────────────────────────────────────────────────────

def _plain(html_text: str, n: int = 40) -> str:
    t = re.sub(r"<[^>]+>", "", html_text or "")
    t = " ".join(html.unescape(t).split())
    t = (t[:n] + "…") if len(t) > n else t
    return html.escape(t)


def _rich_preview(html_text: str, n: int = 180) -> str:
    """Short preview that KEEPS premium emoji and inline formatting (user content -> raw zone)."""
    t = html_text or ""
    t = re.sub(r"</?(blockquote|pre)[^>]*>", "", t, flags=re.I)      # no nested quotes inside our quote
    t = re.sub(r"<(?!/?(?:b|strong|i|em|u|ins|s|strike|del|code|a|tg-emoji|tg-spoiler)\b)[^>]*>", "", t, flags=re.I)
    t = t.strip()
    if len(re.sub(r"<[^>]+>", "", t)) > n:
        from utils import ui
        t = ui.trim_html(t, n * 3)
    return raw(t)


async def _send_sub(call_or_msg, title, rows):
    from handlers.user import _send_sub as user_send_sub     # late import → no circular import at load time
    await user_send_sub(call_or_msg, title, rows)


async def _load(uid: int):
    """(settings doc, rules list - old single-message settings come back as one 'first' rule)."""
    cfg = await get_autodm(uid)
    return cfg, [dict(r) for r in autodm_rules(cfg)]


async def _store(uid: int, rules: list, **extra):
    await save_autodm(uid, rules=rules, **extra)
    asyncio.create_task(autodm_manager.refresh_user(uid))


def _find(rules: list, rid: str):
    return next((r for r in rules if str(r.get("id")) == rid), None)


def _accounts_text(rule: dict, accs: list) -> str:
    phones = [a.get("phone") for a in accs]
    chosen = [p for p in (rule.get("accounts") or []) if p in phones]
    if not rule.get("accounts"):
        return f"All accounts ({len(accs)})"
    if len(chosen) == 1:
        a = next(a for a in accs if a.get("phone") == chosen[0])
        un = f" @{a['username']}" if a.get("username") and a["username"] != "unknown" else ""
        return f"{chosen[0]}{un}"
    return f"{len(chosen)} of {len(accs)} accounts"


async def _gate(call_or_msg, uid: int):
    """Plan / accounts check. Returns (limits, accs) or None after showing the explanation."""
    limits = await get_user_limits(uid)
    if not limits["auto_dm"]:
        rows = [
            [SB_ROW("💎 Get Premium", callback_data="menu_premium", style="success")],
            [SB_ROW("🏠 Main Menu",   callback_data="menu_main",    style="primary")],
        ]
        await _send_sub(call_or_msg,
                        "💬 <b>Auto DM</b>\n\n🔒 Auto DM isn't included in your current plan.\n"
                        "Upgrade to a plan that includes it.", rows)
        return None
    accs = await accounts_col.find({"owner_id": uid}).to_list(200)
    if not accs:
        rows = [
            [SB_ROW("👤 Add Account", callback_data="menu_accounts", style="success")],
            [SB_ROW("🏠 Main Menu",   callback_data="menu_main",     style="primary")],
        ]
        await _send_sub(call_or_msg,
                        "💬 <b>Auto DM</b>\n\n❌ Link a Telegram account first — Auto DM replies from your accounts.", rows)
        return None
    return limits, accs


# ── main screen ───────────────────────────────────────────────────────────────

async def _render(call_or_msg, uid: int):
    g = await _gate(call_or_msg, uid)
    if not g:
        return
    _, accs = g
    cfg, rules = await _load(uid)
    enabled = bool(cfg.get("enabled")) and bool(rules)
    usable = [a for a in accs if not a.get("frozen") and a.get("session_string")]
    listening = autodm_manager.listening_accounts(uid)
    errors = autodm_manager.errors_for(uid)
    if enabled and listening:
        live = f"🟢 listening on {len(listening)} account(s)"
    elif enabled and errors:
        live = f"🔴 not listening: {html.escape(next(iter(errors.values())))}"
    elif enabled:
        live = "🟡 starting…"
    else:
        live = "⚪ not running"

    per_rule = cfg.get("per_rule") or {}
    lines = []
    for n, r in enumerate(rules, 1):
        cnt = per_rule.get(str(r.get("id")), 0)
        lines.append(f"<b>{n}.</b> {MODE_ICON[r['mode']]} {MODE_TITLE[r['mode']]} · "
                     f"{html.escape(_accounts_text(r, accs))} · <i>{cnt} sent</i>\n"
                     f"     <i>{_plain(r.get('message'))}</i>")
    body = "\n".join(lines) if lines else "<i>No reply set yet - add one below.</i>"

    txt = (
        "💬 <b>Auto DM</b>\n\n"
        f"{MODE_ICON['first']} <b>First message</b> - {MODE_HELP['first']}\n"
        f"{MODE_ICON['every']} <b>Every message</b> - {MODE_HELP['every']}\n"
        "<i>Each reply can use all accounts or only chosen ones, and one account can have both kinds.</i>\n\n"
        f"Status: {'🟢 <b>ON</b>' if enabled else '🔴 <b>OFF</b>'}  ({live})\n"
        f"Accounts linked: <b>{len(usable)}</b>\n"
        f"Replies sent: <b>{cfg.get('replies_total', 0)}</b>\n\n"
        f"<b>Your replies</b>\n{body}"
    )
    rows = []
    for n, r in enumerate(rules, 1):
        rows.append([SB_ROW(f"{n}. {MODE_ICON[r['mode']]} {MODE_TITLE[r['mode']]} · {_plain(r.get('message'), 14)}",
                            callback_data=f"autodm_rule:{r['id']}", style="primary")])
    if len(rules) < AUTODM_MAX_RULES:
        rows.append([
            SB_ROW("➕ First-message reply", callback_data="autodm_new:first", style="success"),
            SB_ROW("➕ Every-message reply", callback_data="autodm_new:every", style="success"),
        ])
    if rules:
        rows.append([SB_ROW("🔴 Turn OFF" if cfg.get("enabled") else "🟢 Turn ON",
                            callback_data="autodm_toggle",
                            style="danger" if cfg.get("enabled") else "success")])
    rows.append([SB_ROW("🏠 Main Menu", callback_data="menu_main", style="primary")])
    await _send_sub(call_or_msg, txt, rows)


async def _render_rule(call_or_msg, uid: int, rid: str):
    g = await _gate(call_or_msg, uid)
    if not g:
        return
    _, accs = g
    cfg, rules = await _load(uid)
    r = _find(rules, rid)
    if not r:
        return await _render(call_or_msg, uid)
    mode = r["mode"]
    others = [o for o in rules if o is not r and o["mode"] == mode]
    mine = set(r.get("accounts") or [a.get("phone") for a in accs])
    overlap = any(mine & set(o.get("accounts") or [a.get("phone") for a in accs]) for o in others)
    note = ("\n⚠️ <i>Another " + MODE_TITLE[mode].lower() + " reply covers some of these accounts - "
            "the one that names the account explicitly wins, then the oldest.</i>\n") if overlap else "\n"
    cnt = (cfg.get("per_rule") or {}).get(str(rid), 0)
    txt = (
        f"{MODE_ICON[mode]} <b>{MODE_TITLE[mode]} reply</b>\n"
        f"<i>{MODE_HELP[mode]}</i>\n\n"
        f"📱 Accounts: <b>{html.escape(_accounts_text(r, accs))}</b>\n"
        f"✉️ Replies sent by this rule: <b>{cnt}</b>{note}\n"
        f"📝 Message:\n<blockquote>{_rich_preview(r.get('message'))}</blockquote>"
    )
    rows = [
        [SB_ROW("✏️ Edit Message", callback_data=f"autodm_edit:{rid}", style="success")],
        [
            SB_ROW("📱 Choose Accounts", callback_data=f"autodm_racc:{rid}", style="primary"),
            SB_ROW("👁 Preview",         callback_data=f"autodm_prev:{rid}", style="primary"),
        ],
        [SB_ROW("🗑 Delete This Reply", callback_data=f"autodm_del:{rid}", style="danger")],
        [SB_ROW("◀️ Auto DM", callback_data="menu_autodm", style="primary")],
    ]
    await _send_sub(call_or_msg, txt, rows)


@router.callback_query(F.data == "menu_autodm")
async def cb_menu_autodm(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    await _render(call, call.from_user.id)


@router.message(Command("autodm"))
async def cmd_autodm(msg: types.Message, state: FSMContext):
    await state.clear()
    await _render(msg, msg.from_user.id)


@router.callback_query(F.data.startswith("autodm_rule:"))
async def cb_rule(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    await state.clear()
    await _render_rule(call, call.from_user.id, call.data.split(":", 1)[1])


# ── create / edit message ─────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("autodm_new:"))
async def cb_new(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    uid = call.from_user.id
    mode = call.data.split(":", 1)[1]
    if mode not in MODE_TITLE:
        return
    if not await _gate(call, uid):
        return
    _, rules = await _load(uid)
    if len(rules) >= AUTODM_MAX_RULES:
        await call.message.answer(f"⚠️ You can have up to {AUTODM_MAX_RULES} auto-replies. Delete one first.")
        return
    await state.set_state(AutoDMStates.waiting_message)
    await state.update_data(mode=mode, rid=None)
    await call.message.answer(
        f"{MODE_ICON[mode]} <b>New {MODE_TITLE[mode].lower()} reply</b>\n\n"
        f"It {MODE_HELP[mode]}.\n\n"
        "✏️ <b>Send the reply message now.</b>\n"
        "Formatting (bold, italic, links, premium emojis) is kept.\n"
        f"Max {MAX_LEN} characters. Send /cancel to abort."
    )


@router.callback_query(F.data.startswith("autodm_edit:"))
async def cb_edit(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    uid = call.from_user.id
    rid = call.data.split(":", 1)[1]
    _, rules = await _load(uid)
    r = _find(rules, rid)
    if not r:
        return await _render(call, uid)
    await state.set_state(AutoDMStates.waiting_message)
    await state.update_data(mode=r["mode"], rid=rid)
    await call.message.answer(
        f"✏️ <b>Send the new {MODE_TITLE[r['mode']].lower()} reply.</b>\n"
        "Formatting (bold, italic, links, premium emojis) is kept.\n"
        f"Max {MAX_LEN} characters. Send /cancel to abort."
    )


@router.message(Command("cancel"), AutoDMStates.waiting_message)
async def cancel_set(msg: types.Message, state: FSMContext):
    await state.clear()
    await msg.answer("❌ Cancelled.")
    await _render(msg, msg.from_user.id)


@router.message(AutoDMStates.waiting_message)
async def got_message(msg: types.Message, state: FSMContext):
    if not msg.text:
        await msg.answer("⚠️ Please send the reply as <b>text</b>.")
        return
    text = (msg.html_text or msg.text).strip()
    if not text:
        await msg.answer("⚠️ Message can't be empty.")
        return
    if len(msg.text) > MAX_LEN:
        await msg.answer(f"⚠️ Too long ({len(msg.text)}/{MAX_LEN}). Please shorten it.")
        return
    uid = msg.from_user.id
    data = await state.get_data()
    mode, rid = data.get("mode"), data.get("rid")
    cfg, rules = await _load(uid)
    await state.clear()

    if rid and _find(rules, rid):
        _find(rules, rid)["message"] = text
        await _store(uid, rules)
        await msg.answer("✅ Reply message updated.")
    else:
        if mode not in MODE_TITLE or len(rules) >= AUTODM_MAX_RULES:
            return await _render(msg, uid)
        rid = uuid.uuid4().hex[:6]
        had_rules = bool(rules)
        rules.append({"id": rid, "mode": mode, "message": text, "accounts": []})
        extra = {} if had_rules else {"enabled": True}          # very first reply switches Auto DM on
        await _store(uid, rules, **extra)
        await msg.answer(
            "✅ Reply saved" + ("" if had_rules else " - Auto DM is now <b>ON</b>") +
            ".\nIt uses <b>all accounts</b>; tap <b>📱 Choose Accounts</b> to limit it.")
    await _render_rule(msg, uid, rid)


# ── master switch / preview / delete ──────────────────────────────────────────

@router.callback_query(F.data == "autodm_toggle")
async def cb_toggle(call: types.CallbackQuery):
    uid = call.from_user.id
    limits = await get_user_limits(uid)
    if not limits["auto_dm"]:
        await call.answer("🔒 Not included in your plan.", show_alert=True); return
    cfg, rules = await _load(uid)
    if not rules:
        await call.answer("Add a reply first.", show_alert=True); return
    new = not cfg.get("enabled")
    await save_autodm(uid, enabled=new)
    await call.answer("🟢 Auto DM is ON" if new else "🔴 Auto DM is OFF")
    await autodm_manager.refresh_user(uid)
    await _render(call, uid)


@router.callback_query(F.data.startswith("autodm_prev:"))
async def cb_preview(call: types.CallbackQuery):
    await call.answer()
    rid = call.data.split(":", 1)[1]
    _, rules = await _load(call.from_user.id)
    r = _find(rules, rid)
    if not r:
        return
    await call.message.answer(f"👁 <b>{MODE_ICON[r['mode']]} This is what {'new chats' if r['mode'] == 'first' else 'every message'} will receive:</b>")
    try:
        await call.message.answer(raw(r["message"]), parse_mode="HTML")
    except Exception as e:
        await call.message.answer(f"⚠️ Preview error: {html.escape(str(e))}")


@router.callback_query(F.data.startswith("autodm_del:"))
async def cb_delete(call: types.CallbackQuery):
    uid = call.from_user.id
    rid = call.data.split(":", 1)[1]
    cfg, rules = await _load(uid)
    rules = [r for r in rules if str(r.get("id")) != rid]
    extra = {} if rules else {"enabled": False}
    await _store(uid, rules, **extra)
    await call.answer("🗑 Deleted")
    await _render(call, uid)


# ── account selection (per rule) ──────────────────────────────────────────────

async def _accounts_kb(uid: int, rid: str):
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from aiogram.types import InlineKeyboardButton
    _, rules = await _load(uid)
    r = _find(rules, rid) or {}
    accs = await accounts_col.find({"owner_id": uid}).to_list(200)
    chosen = set(r.get("accounts") or [])
    b = InlineKeyboardBuilder()
    for a in accs:
        ph   = a.get("phone", "?")
        on   = (not chosen) or ph in chosen
        dead = "" if a.get("active", True) is not False else " ⚠️"
        un   = f" (@{a['username']})" if a.get("username") and a["username"] != "unknown" else ""
        b.row(InlineKeyboardButton(text=f"{'✅' if on else '☑️'} {ph}{un}{dead}",
                                   callback_data=f"autodm_racct:{rid}:{ph}"))
    b.row(InlineKeyboardButton(text="✅ All accounts", callback_data=f"autodm_racca:{rid}"))
    b.row(InlineKeyboardButton(text="◀️ Back", callback_data=f"autodm_rule:{rid}"))
    return b.as_markup()


@router.callback_query(F.data.startswith("autodm_racc:"))
async def cb_accounts(call: types.CallbackQuery):
    await call.answer()
    rid = call.data.split(":", 1)[1]
    kb = await _accounts_kb(call.from_user.id, rid)
    txt = ("📱 <b>Auto DM — accounts for this reply</b>\n\nTap to choose which accounts use it.\n"
           "<i>“All accounts” = every account, including ones you add later.</i>")
    try:
        await call.message.edit_text(txt, reply_markup=kb)
    except Exception:
        await call.message.answer(txt, reply_markup=kb)


@router.callback_query(F.data.startswith("autodm_racct:"))
async def cb_acc_toggle(call: types.CallbackQuery):
    uid = call.from_user.id
    _, rid, phone = call.data.split(":", 2)
    cfg, rules = await _load(uid)
    r = _find(rules, rid)
    if not r:
        return await call.answer("Reply not found.", show_alert=True)
    accs = await accounts_col.find({"owner_id": uid}).to_list(200)
    all_phones = [a["phone"] for a in accs]
    chosen = list(r.get("accounts") or all_phones)            # empty list means "all"
    if phone in chosen:
        if len(chosen) == 1:
            await call.answer("Keep at least one account selected.", show_alert=True); return
        chosen.remove(phone)
    else:
        chosen.append(phone)
    r["accounts"] = [] if set(chosen) == set(all_phones) else chosen
    await _store(uid, rules)
    await call.answer()
    try: await call.message.edit_reply_markup(reply_markup=await _accounts_kb(uid, rid))
    except Exception: pass


@router.callback_query(F.data.startswith("autodm_racca:"))
async def cb_acc_all(call: types.CallbackQuery):
    uid = call.from_user.id
    rid = call.data.split(":", 1)[1]
    cfg, rules = await _load(uid)
    r = _find(rules, rid)
    if r:
        r["accounts"] = []
        await _store(uid, rules)
    await call.answer("✅ All accounts")
    try: await call.message.edit_reply_markup(reply_markup=await _accounts_kb(uid, rid))
    except Exception: pass
