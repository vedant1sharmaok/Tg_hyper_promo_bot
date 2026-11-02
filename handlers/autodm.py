"""
handlers/autodm.py — 💬 Auto DM (main menu).

Users set ONE reply message; every selected account of theirs sends it automatically
the first time a new person starts a private chat with that account.
The listening itself is done by services/autodm.py.
"""
import asyncio
import html
import logging
import re

from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State

from database import get_autodm, save_autodm, get_user_limits, accounts_col
from services.autodm import autodm_manager
from utils.styled_buttons import SB_ROW

logger = logging.getLogger("handlers.autodm")
router = Router()

MAX_LEN = 1000


class AutoDMStates(StatesGroup):
    waiting_message = State()


def _plain_preview(html_text: str, n: int = 180) -> str:
    t = re.sub(r"<[^>]+>", "", html_text or "")
    t = html.unescape(t).strip().replace("\n", " ")
    t = (t[:n] + "…") if len(t) > n else t
    return html.escape(t)


async def _send_sub(call_or_msg, title, rows):
    from handlers.user import _send_sub as user_send_sub     # late import → no circular import at load time
    await user_send_sub(call_or_msg, title, rows)


async def _render(call_or_msg, uid: int):
    cfg     = await get_autodm(uid)
    limits  = await get_user_limits(uid)
    accs    = await accounts_col.find({"owner_id": uid}).to_list(200)

    if not limits["auto_dm"]:
        rows = [
            [SB_ROW("💎 Get Premium", callback_data="menu_premium", style="success")],
            [SB_ROW("🏠 Main Menu",   callback_data="menu_main",    style="primary")],
        ]
        return await _send_sub(
            call_or_msg,
            "💬 <b>Auto DM</b>\n\n🔒 Auto DM isn't included in your current plan.\n"
            "Upgrade to a plan that includes it.", rows)

    if not accs:
        rows = [
            [SB_ROW("👤 Add Account", callback_data="menu_accounts", style="success")],
            [SB_ROW("🏠 Main Menu",   callback_data="menu_main",     style="primary")],
        ]
        return await _send_sub(
            call_or_msg,
            "💬 <b>Auto DM</b>\n\n❌ Link a Telegram account first — Auto DM replies from your accounts.", rows)

    enabled   = bool(cfg.get("enabled"))
    message   = (cfg.get("message") or "").strip()
    chosen    = cfg.get("accounts") or []
    n_active  = sum(1 for a in accs if a.get("active", True) is not False)
    acc_line  = (f"All accounts ({n_active} active)" if not chosen
                 else f"{len(chosen)} selected of {len(accs)}")
    listening = autodm_manager.listening_accounts(uid)
    live_line = f"🟢 listening on {len(listening)} account(s)" if (enabled and listening) else \
                ("🟡 starting…" if enabled and message else "⚪ not running")

    txt = (
        "💬 <b>Auto DM</b>\n\n"
        "When someone messages your account <b>for the first time</b> (a new chat), "
        "it replies automatically with your message — once per person.\n\n"
        f"Status: {'🟢 <b>ON</b>' if enabled else '🔴 <b>OFF</b>'}  ({live_line})\n"
        f"Accounts: <b>{acc_line}</b>\n"
        f"Replies sent: <b>{cfg.get('replies_total', 0)}</b>\n\n"
        f"📝 Reply message:\n<blockquote>{_plain_preview(message) if message else 'not set yet'}</blockquote>"
    )
    rows = [
        [SB_ROW("✏️ Set / Edit Message" if message else "✏️ Set Reply Message",
                callback_data="autodm_set", style="success")],
    ]
    if message:
        rows.append([
            SB_ROW("👁 Preview", callback_data="autodm_preview", style="primary"),
            SB_ROW("🔴 Turn OFF" if enabled else "🟢 Turn ON", callback_data="autodm_toggle",
                   style="danger" if enabled else "success"),
        ])
    rows.append([
        SB_ROW("📱 Choose Accounts", callback_data="autodm_accounts", style="primary"),
        SB_ROW("🗑 Remove Message",  callback_data="autodm_clear",    style="danger"),
    ] if message else [SB_ROW("📱 Choose Accounts", callback_data="autodm_accounts", style="primary")])
    rows.append([SB_ROW("🏠 Main Menu", callback_data="menu_main", style="primary")])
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


# ── set message ───────────────────────────────────────────────────────────────

@router.callback_query(F.data == "autodm_set")
async def cb_set(call: types.CallbackQuery, state: FSMContext):
    await call.answer()
    limits = await get_user_limits(call.from_user.id)
    if not limits["auto_dm"]:
        return await _render(call, call.from_user.id)
    await state.set_state(AutoDMStates.waiting_message)
    await call.message.answer(
        "✏️ <b>Send your auto-reply message</b>\n\n"
        "This is sent to anyone who starts a new chat with your account.\n"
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
    await save_autodm(uid, message=text)
    await state.clear()
    asyncio.create_task(autodm_manager.refresh_user(uid))
    await msg.answer("✅ Reply message saved.")
    await _render(msg, uid)


# ── toggle / preview / clear ──────────────────────────────────────────────────

@router.callback_query(F.data == "autodm_toggle")
async def cb_toggle(call: types.CallbackQuery):
    uid = call.from_user.id
    limits = await get_user_limits(uid)
    if not limits["auto_dm"]:
        await call.answer("🔒 Not included in your plan.", show_alert=True); return
    cfg = await get_autodm(uid)
    if not (cfg.get("message") or "").strip():
        await call.answer("Set a reply message first.", show_alert=True); return
    new = not cfg.get("enabled")
    await save_autodm(uid, enabled=new)
    await call.answer("🟢 Auto DM is ON" if new else "🔴 Auto DM is OFF")
    # make the change effective now, then redraw (give the connection a moment to come up)
    await autodm_manager.refresh_user(uid)
    await _render(call, uid)


@router.callback_query(F.data == "autodm_preview")
async def cb_preview(call: types.CallbackQuery):
    await call.answer()
    cfg = await get_autodm(call.from_user.id)
    text = (cfg.get("message") or "").strip()
    if not text:
        return
    await call.message.answer("👁 <b>This is what new chats will receive:</b>")
    try:
        await call.message.answer(text, parse_mode="HTML")
    except Exception as e:
        await call.message.answer(f"⚠️ Preview error: {html.escape(str(e))}")


@router.callback_query(F.data == "autodm_clear")
async def cb_clear(call: types.CallbackQuery):
    uid = call.from_user.id
    await save_autodm(uid, message="", enabled=False)
    await call.answer("🗑 Removed — Auto DM turned OFF")
    await autodm_manager.refresh_user(uid)
    await _render(call, uid)


# ── account selection ─────────────────────────────────────────────────────────

async def _accounts_kb(uid: int):
    from aiogram.utils.keyboard import InlineKeyboardBuilder
    from aiogram.types import InlineKeyboardButton
    cfg  = await get_autodm(uid)
    accs = await accounts_col.find({"owner_id": uid}).to_list(200)
    chosen = set(cfg.get("accounts") or [])
    b = InlineKeyboardBuilder()
    for a in accs:
        ph   = a.get("phone", "?")
        on   = (not chosen) or ph in chosen
        dead = "" if a.get("active", True) is not False else " ⚠️"
        un   = f" (@{a['username']})" if a.get("username") and a["username"] != "unknown" else ""
        b.row(InlineKeyboardButton(text=f"{'✅' if on else '☑️'} {ph}{un}{dead}",
                                   callback_data=f"autodm_acc:{ph}"))
    b.row(InlineKeyboardButton(text="✅ All accounts", callback_data="autodm_acc_all"))
    b.row(InlineKeyboardButton(text="◀️ Back", callback_data="menu_autodm"))
    return b.as_markup()


@router.callback_query(F.data == "autodm_accounts")
async def cb_accounts(call: types.CallbackQuery):
    await call.answer()
    kb = await _accounts_kb(call.from_user.id)
    txt = ("📱 <b>Auto DM — accounts</b>\n\nTap to choose which accounts reply automatically.\n"
           "<i>“All accounts” = every active account, including ones you add later.</i>")
    try:
        await call.message.edit_text(txt, reply_markup=kb)
    except Exception:
        await call.message.answer(txt, reply_markup=kb)


@router.callback_query(F.data.startswith("autodm_acc:"))
async def cb_acc_toggle(call: types.CallbackQuery):
    uid = call.from_user.id
    phone = call.data.split(":", 1)[1]
    cfg   = await get_autodm(uid)
    accs  = await accounts_col.find({"owner_id": uid}).to_list(200)
    all_phones = [a["phone"] for a in accs]
    chosen = list(cfg.get("accounts") or all_phones)          # empty list means "all"
    if phone in chosen:
        if len(chosen) == 1:
            await call.answer("Keep at least one account selected.", show_alert=True); return
        chosen.remove(phone)
    else:
        chosen.append(phone)
    if set(chosen) == set(all_phones):
        chosen = []
    await save_autodm(uid, accounts=chosen)
    await call.answer()
    asyncio.create_task(autodm_manager.refresh_user(uid))
    try: await call.message.edit_reply_markup(reply_markup=await _accounts_kb(uid))
    except Exception: pass


@router.callback_query(F.data == "autodm_acc_all")
async def cb_acc_all(call: types.CallbackQuery):
    uid = call.from_user.id
    await save_autodm(uid, accounts=[])
    await call.answer("✅ All accounts")
    asyncio.create_task(autodm_manager.refresh_user(uid))
    try: await call.message.edit_reply_markup(reply_markup=await _accounts_kb(uid))
    except Exception: pass
