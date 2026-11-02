"""
handlers/admin_backup.py — 🗃️ Backup & Logs screen of the admin panel.

  • DB backup channel (set / test), on-off, interval, include session strings, "Backup now"
  • local log files: retention (days), total size cap, "Clean now", current size
"""
import asyncio
import datetime
import html
import logging

from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton

from config import ADMINS
from database import get_setting, set_setting
from services import db_backup, log_maintenance

router = Router()
logger = logging.getLogger("handlers.admin_backup")


def _is_admin(uid: int) -> bool:
    return uid in ADMINS


class BackupStates(StatesGroup):
    channel = State()


def _ago(dt) -> str:
    if not isinstance(dt, datetime.datetime):
        return "never"
    s = int((datetime.datetime.utcnow() - dt).total_seconds())
    if s < 90: return "just now"
    if s < 5400: return f"{s // 60} min ago"
    if s < 172800: return f"{s // 3600} h ago"
    return f"{s // 86400} d ago"


def _mb(b: int) -> str:
    return f"{b / 1048576:.1f} MB"


async def _render(call_or_msg):
    cfg = await db_backup.get_config()
    days = int(await get_setting("log_retention_days", log_maintenance.DEFAULT_RETENTION) or 30)
    cap  = int(await get_setting("log_max_total_mb", log_maintenance.DEFAULT_MAX_MB) or 200)
    st   = await asyncio.to_thread(log_maintenance.log_stats)
    nxt = ""
    if cfg["enabled"] and cfg["channel"] and isinstance(cfg["last_ok_at"], datetime.datetime):
        left = cfg["last_ok_at"] + datetime.timedelta(hours=cfg["interval_hours"]) - datetime.datetime.utcnow()
        nxt = f"\n⏭ Next: in ~{max(0, int(left.total_seconds() // 60))} min" if left.total_seconds() > 0 else "\n⏭ Next: due now"
    txt = (
        "🗃️ <b>Backup &amp; Logs</b>\n\n"
        "<b>Database backup</b>\n"
        f"📡 Channel: <code>{html.escape(str(cfg['channel'])) if cfg['channel'] else 'not set'}</code>\n"
        f"⚙️ Auto backup: {'🟢 ON' if cfg['enabled'] else '🔴 OFF'} · every <b>{cfg['interval_hours']} h</b>\n"
        f"🔑 Account session strings in backup: {'✅ included' if cfg['include_sessions'] else '🔒 redacted'}\n"
        f"🕒 Last success: {_ago(cfg['last_ok_at'])}"
        + (f" ({_mb(cfg['last_size'])})" if cfg['last_size'] else "") + nxt + "\n"
        f"📝 Last result: {html.escape(cfg['last_status'] or '—')}\n\n"
        "<b>Local log files</b>\n"
        f"📁 {st['files']} file(s) · {_mb(st['total_bytes'])} (live bot.log: {_mb(st['active_bytes'])})\n"
        f"🗓 Delete logs not touched for <b>{days} days</b> · size cap <b>{cap} MB</b>\n"
        "<i>Cleanup runs automatically every 6 hours.</i>"
    )
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📡 Set Backup Channel", callback_data="adm_bk_channel"),
          InlineKeyboardButton(text="▶️ Backup Now", callback_data="adm_bk_now"))
    b.row(InlineKeyboardButton(text="🔴 Turn OFF" if cfg["enabled"] else "🟢 Turn ON", callback_data="adm_bk_toggle"),
          InlineKeyboardButton(text="🔑 Sessions: " + ("include" if cfg["include_sessions"] else "redact"),
                               callback_data="adm_bk_sessions"))
    b.row(*[InlineKeyboardButton(text=("✅ " if cfg["interval_hours"] == h else "") + f"{h}h",
                                 callback_data=f"adm_bk_int:{h}") for h in (6, 12, 24, 48)])
    b.row(*[InlineKeyboardButton(text=("✅ " if days == d else "") + f"{d}d",
                                 callback_data=f"adm_lg_days:{d}") for d in (7, 14, 30, 60)])
    b.row(InlineKeyboardButton(text="🧹 Clean Logs Now", callback_data="adm_lg_clean"),
          InlineKeyboardButton(text="🔄 Refresh", callback_data="adm_bklogs"))
    b.row(InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
          InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    msg = call_or_msg.message if hasattr(call_or_msg, "message") else call_or_msg
    try:
        await msg.edit_text(txt, reply_markup=b.as_markup())
    except Exception:
        await msg.answer(txt, reply_markup=b.as_markup())


@router.callback_query(F.data == "adm_bklogs")
async def cb_menu(call: types.CallbackQuery, state: FSMContext):
    if not _is_admin(call.from_user.id): return
    await call.answer()
    await state.clear()
    await _render(call)


@router.callback_query(F.data == "adm_bk_channel")
async def cb_channel(call: types.CallbackQuery, state: FSMContext):
    if not _is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(BackupStates.channel)
    await call.message.answer(
        "📡 Send the backup channel as <code>@username</code> or numeric ID (<code>-100…</code>).\n\n"
        "1️⃣ Create a <b>private</b> channel  2️⃣ add this bot as <b>admin</b> (post permission)  "
        "3️⃣ send the channel here. I'll post a test message to verify.\n/cancel to abort.")


@router.message(Command("cancel"), BackupStates.channel)
async def cancel_channel(msg: types.Message, state: FSMContext):
    await state.clear()
    await msg.answer("❌ Cancelled.")


@router.message(BackupStates.channel)
async def got_channel(msg: types.Message, state: FSMContext):
    if not _is_admin(msg.from_user.id): return
    raw = (msg.text or "").strip()
    if not raw:
        await msg.answer("⚠️ Send the channel @username or ID as text."); return
    chat = db_backup._chat_id(raw)
    try:
        info = await msg.bot.get_chat(chat)
        test = await msg.bot.send_message(chat, "✅ DB backup channel connected. Backups will be posted here.")
        try: await test.delete()
        except Exception: pass
    except Exception as e:
        await msg.answer(f"❌ Can't post there: <code>{html.escape(str(e)[:200])}</code>\n"
                         "Make sure the bot is an admin of that channel, then send it again (or /cancel).")
        return
    await set_setting("db_backup_channel", str(chat))
    await state.clear()
    await msg.answer(f"✅ Backup channel set: <b>{html.escape(info.title or str(chat))}</b>")
    await _render(msg)


@router.callback_query(F.data == "adm_bk_now")
async def cb_now(call: types.CallbackQuery):
    if not _is_admin(call.from_user.id): return
    cfg = await db_backup.get_config()
    if not cfg["channel"]:
        await call.answer("Set a backup channel first.", show_alert=True); return
    await call.answer("⏳ Backup started…")
    wait = await call.message.answer("⏳ Creating backup — this can take a minute for big databases…")

    async def job():
        ok, res = await db_backup.run_backup(call.bot, "manual")
        try: await wait.delete()
        except Exception: pass
        await call.message.answer(("✅ Backup sent: " if ok else "❌ Backup failed: ") + html.escape(res))
        await _render(call)
    asyncio.create_task(job())                       # don't block the update handler


@router.callback_query(F.data == "adm_bk_toggle")
async def cb_toggle(call: types.CallbackQuery):
    if not _is_admin(call.from_user.id): return
    cur = bool(await get_setting("db_backup_enabled", True))
    await set_setting("db_backup_enabled", not cur)
    await call.answer("Auto backup " + ("OFF" if cur else "ON"))
    await _render(call)


@router.callback_query(F.data == "adm_bk_sessions")
async def cb_sessions(call: types.CallbackQuery):
    if not _is_admin(call.from_user.id): return
    cur = bool(await get_setting("db_backup_include_sessions", True))
    await set_setting("db_backup_include_sessions", not cur)
    await call.answer("Session strings will be " + ("redacted" if cur else "included"), show_alert=True)
    await _render(call)


@router.callback_query(F.data.startswith("adm_bk_int:"))
async def cb_interval(call: types.CallbackQuery):
    if not _is_admin(call.from_user.id): return
    await set_setting("db_backup_interval_hours", int(call.data.split(":")[1]))
    await call.answer("Saved")
    await _render(call)


@router.callback_query(F.data.startswith("adm_lg_days:"))
async def cb_days(call: types.CallbackQuery):
    if not _is_admin(call.from_user.id): return
    await set_setting("log_retention_days", int(call.data.split(":")[1]))
    await call.answer("Saved")
    await _render(call)


@router.callback_query(F.data == "adm_lg_clean")
async def cb_clean(call: types.CallbackQuery):
    if not _is_admin(call.from_user.id): return
    res = await log_maintenance.clean_now()
    await call.answer(f"🧹 {res['removed']} file(s) removed, {_mb(res['freed_bytes'])} freed", show_alert=True)
    await _render(call)
