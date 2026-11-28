"""
Item 11: User profile/account status page.
Shows tier, accounts, campaigns, referral stats, points, reseller info.
"""
import logging
from utils.tg_connect import make_client
import datetime
import os
import httpx
from aiogram import Router, types, F
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton
from database import (
    users_col, accounts_col, campaigns_col, referrals_col,
    get_user_referral, get_free_limits, get_premium_limits, is_reseller, resellers_col
)
from config import ADMINS
from utils.styled_buttons import send_styled, SB_ROW, build_styled_keyboard
from utils import ui

async def _menu_edit_or_send(call_or_msg, text: str, rows: list):
    """
    Edit current message in-place with styled coloured buttons.
    Chain: editMessageText → editMessageCaption → deleteMessage+send.
    """
    import httpx as _httpx, os as _os
    from utils.styled_buttons import build_styled_keyboard, send_styled
    tok = _os.getenv("BOT_TOKEN")
    is_cb  = hasattr(call_or_msg, "message")
    msg    = call_or_msg.message if is_cb else call_or_msg
    chat_id    = msg.chat.id
    message_id = msg.message_id
    keyboard   = build_styled_keyboard(rows)
    reply_markup = {"inline_keyboard": keyboard}

    if tok:
        base = f"https://api.telegram.org/bot{tok}"
        async with _httpx.AsyncClient(timeout=15) as client:
            r = await client.post(f"{base}/editMessageText", json={
                "chat_id": chat_id, "message_id": message_id,
                "text": text, "parse_mode": "HTML",
                "reply_markup": reply_markup, "disable_web_page_preview": True,
            })
            if r.json().get("ok"): return
            r2 = await client.post(f"{base}/editMessageCaption", json={
                "chat_id": chat_id, "message_id": message_id,
                "caption": text, "parse_mode": "HTML", "reply_markup": reply_markup,
            })
            if r2.json().get("ok"): return
            try:
                await client.post(f"{base}/deleteMessage",
                    json={"chat_id": chat_id, "message_id": message_id})
            except Exception: pass
        await send_styled(chat_id=chat_id, text=text, rows=rows, bot_token=tok)
    else:
        from aiogram.utils.keyboard import InlineKeyboardBuilder
        from aiogram.types import InlineKeyboardButton
        b = InlineKeyboardBuilder()
        for row in rows:
            btns = row if isinstance(row, list) else [row]
            b.row(*[InlineKeyboardButton(
                text=btn["text"], callback_data=btn.get("callback_data"), url=btn.get("url")
            ) for btn in btns if btn.get("text")])
        kb = b.as_markup()
        try:
            await msg.edit_text(text, reply_markup=kb, parse_mode="HTML")
        except Exception:
            try:
                await msg.edit_caption(caption=text, reply_markup=kb, parse_mode="HTML")
            except Exception:
                await msg.answer(text, reply_markup=kb, parse_mode="HTML")


router = Router()
logger = logging.getLogger("handlers.profile")


async def _get_tier_label(uid: int, user: dict) -> str:
    is_res = await is_reseller(uid)
    if uid in ADMINS:
        base = "👑 Owner"
    elif user and user.get("is_premium"):
        base = "💎 Premium"
    else:
        base = "🆓 Free"
    if is_res:
        return f"{base} & 🤝 Reseller"
    return base


def _bar(used: int, total, width: int = 10) -> str:
    if not total:
        return "▰" * 0 + "∞"
    filled = min(width, int(round(width * used / total)))
    return "▰" * filled + "▱" * (width - filled)


def _lim(v) -> str:
    return "∞" if v is None else str(v)


async def _build_dashboard(uid: int, tg_user) -> tuple[str, list]:
    from database import (
        get_user_limits, get_user_free_usage, get_free_tier_settings, get_autodm, logs_col,
    )
    user    = await users_col.find_one({"telegram_id": uid}) or {}
    limits  = await get_user_limits(uid, user)
    now     = datetime.datetime.utcnow()
    is_prem = limits["tier"] == "premium"
    is_owner = limits["tier"] == "owner"

    # ── accounts ──
    accs        = await accounts_col.find({"owner_id": uid}, {"active": 1}).to_list(500)
    acc_total   = len(accs)
    acc_active  = sum(1 for a in accs if a.get("active", True) is not False)
    acc_inactive = acc_total - acc_active

    # ── campaigns ──
    camps = await campaigns_col.find(
        {"owner_id": uid}, {"status": 1, "campaign_type": 1, "target_groups": 1, "forwarded_from": 1, "messages": 1}
    ).to_list(1000)
    c_total   = len(camps)
    c_active  = sum(1 for c in camps if c.get("status") == "active")
    c_paused  = sum(1 for c in camps if c.get("status") == "paused")
    c_stopped = c_total - c_active - c_paused
    c_inactive = c_paused + c_stopped
    n_multi   = sum(1 for c in camps if c.get("campaign_type") == "multi")
    n_fwd     = sum(1 for c in camps if c.get("campaign_type") == "forward" or
                    (c.get("campaign_type") is None and c.get("forwarded_from")))
    n_text    = c_total - n_multi - n_fwd
    groups_targeted = sum(len(c.get("target_groups") or []) for c in camps)

    # ── activity (logs are kept 7 days) ──
    since7  = now - datetime.timedelta(days=7)
    since1  = now - datetime.timedelta(days=1)
    sent7   = await logs_col.count_documents({"account_owner": uid, "status": "success", "timestamp": {"$gte": since7}})
    fail7   = await logs_col.count_documents({"account_owner": uid, "status": {"$ne": "success"}, "timestamp": {"$gte": since7}})
    sent1   = await logs_col.count_documents({"account_owner": uid, "status": "success", "timestamp": {"$gte": since1}})
    rate    = f"{sent7 * 100 // (sent7 + fail7)}%" if (sent7 + fail7) else "—"

    # ── premium / free days ──
    if is_owner:
        status_line = "👑 <b>Owner</b> — unlimited"
        days_line   = ""
    elif is_prem:
        exp = user.get("premium_expiry")
        if isinstance(exp, datetime.datetime):
            secs = (exp - now).total_seconds()
            days_left = max(0, int(secs // 86400))
            hours = max(0, int((secs % 86400) // 3600))
            status_line = f"💎 <b>Premium — ACTIVE</b>  ({user.get('premium_plan', 'Premium')})"
            days_line = (f"⏳ Premium days remaining: <b>{days_left}d {hours}h</b>  "
                         f"(until {exp.strftime('%Y-%m-%d')})")
        else:
            status_line = f"💎 <b>Premium — ACTIVE</b>  ({user.get('premium_plan', 'Premium')})"
            days_line = "⏳ Premium days remaining: <b>no expiry set</b>"
    else:
        status_line = "🆓 <b>Free plan</b> — Premium: ❌ not active"
        fs = await get_free_tier_settings()
        if fs["enabled"]:
            usage = await get_user_free_usage(uid)
            used_min = usage["seconds_used"] // 60
            left_min = max(0, fs["monthly_minutes"] - used_min)
            # free allowance resets on the 1st of every month
            nxt = (now.replace(day=28) + datetime.timedelta(days=4)).replace(day=1, hour=0, minute=0, second=0)
            reset_days = max(0, (nxt - now).days)
            days_line = (f"🎁 Free days remaining: <b>{reset_days}d</b> until monthly reset\n"
                         f"⏱ Free time left this month: <b>{left_min // 60}h {left_min % 60}m</b> "
                         f"of {fs['monthly_minutes'] // 60}h {fs['monthly_minutes'] % 60}m  "
                         f"[{_bar(used_min, fs['monthly_minutes'])}]")
        else:
            days_line = "🎁 Free plan: <b>unlimited time</b>"

    # member since
    created = user.get("created_at")
    if not isinstance(created, datetime.datetime) and user.get("_id") is not None:
        try: created = user["_id"].generation_time.replace(tzinfo=None)
        except Exception: created = None
    since_txt = f"{created.strftime('%Y-%m-%d')} ({(now - created).days}d)" if created else "—"

    # referrals / auto-dm
    ref_doc   = await get_user_referral(uid)
    ref_pts   = ref_doc.get("points", 0)
    ref_count = len(ref_doc.get("referrals", []))
    adm       = await get_autodm(uid)
    from database import autodm_rules
    adm_state = "🟢 ON" if adm.get("enabled") and autodm_rules(adm) else "🔴 OFF"
    if not limits["auto_dm"]:
        adm_state = "🔒 not in plan"

    name = (tg_user.full_name if tg_user else "") or user.get("first_name") or "User"
    yn = lambda v: "✅" if v else "❌"
    Q = ui.quote
    tier_label = await _get_tier_label(uid, user)
    txt = (
        ui.header("📊", "Profile & Analytics", f"{ui.esc(name)} · <code>{uid}</code>") + "\n"
        f"▸ <b>Member since:</b> {since_txt}\n"
        f"▸ <b>Tier:</b> {tier_label}\n\n"
        f"<b>💎 Subscription</b>\n" + Q(f"{status_line}\n{days_line}") + "\n"
        f"<b>📱 Accounts</b>\n" + Q(
            f"<b>{acc_total}</b>/{_lim(limits['accounts'])} used  {ui.progress(acc_total, limits['accounts'])}\n"
            f"🟢 Active: <b>{acc_active}</b>  ·  🔴 Inactive: <b>{acc_inactive}</b>") + "\n"
        f"<b>📣 Campaigns</b>\n" + Q(
            f"<b>{c_total}</b>/{_lim(limits['campaigns'])} used  {ui.progress(c_total, limits['campaigns'])}\n"
            f"▶️ Active: <b>{c_active}</b>  ·  ⏸ Paused: <b>{c_paused}</b>  ·  ⏹ Stopped: <b>{c_stopped}</b>\n"
            f"✉️ Text <b>{n_text}</b>  ·  🔗 Forward <b>{n_fwd}</b>  ·  🎲 Multi <b>{n_multi}</b>\n"
            f"👥 Target groups: <b>{groups_targeted}</b>") + "\n"
        f"<b>📈 Activity (last 7 days)</b>\n" + Q(
            f"📨 Sent: <b>{sent7}</b> (24h: {sent1})  ·  ❌ Failed: <b>{fail7}</b>\n"
            f"✅ Success rate: <b>{rate}</b>") + "\n"
        f"<b>🎯 Your plan limits</b>\n" + Q(
            f"📱 Accounts: <b>{_lim(limits['accounts'])}</b>  ·  📣 Campaigns: <b>{_lim(limits['campaigns'])}</b>\n"
            f"👥 Groups/campaign: <b>{_lim(limits['max_groups'])}</b>  ·  🎲 Msgs/multi: <b>{limits['max_messages']}</b>\n"
            f"⏱ Min delay: <b>{limits['min_delay']}s</b>  ·  🤝 Auto-joins/day: <b>{_lim(limits['autojoin_daily'])}</b>\n"
            f"💬 Auto DM {yn(limits['auto_dm'])}  ·  ↩️ Auto-reply {yn(limits['auto_reply'])}  ·  🔗 Forward {yn(limits['forward_post'])}") + "\n"
        f"<b>✨ Extras</b>\n" + Q(
            f"💬 Auto DM: {adm_state}  ·  replies sent: <b>{adm.get('replies_total', 0)}</b>\n"
            f"👥 Referrals: <b>{ref_count}</b>  ·  🎯 Points: <b>{ref_pts}</b>")
    )

    res_doc = await resellers_col.find_one({"uid": uid})
    if res_doc:
        txt += (
            "\n<b>🤝 Reseller</b>\n" + ui.quote(
                f"Commission: <b>{res_doc.get('commission_pct', 0)}%</b>\n"
                f"💰 ₹{res_doc.get('earnings_inr', 0.0):.2f}  ·  ⭐ {res_doc.get('earnings_stars', 0)}  ·  "
                f"🪙 ${res_doc.get('earnings_crypto', 0.0):.4f}")
        )

    rows = [
        [
            SB_ROW("🔄 Refresh",         callback_data="menu_profile",      style="primary"),
            SB_ROW("🩺 Check Accounts",  callback_data="profile_check_acc", style="success"),
        ],
        [
            SB_ROW("📣 My Campaigns", callback_data="camp_list", style="success"),
            SB_ROW("📱 My Accounts",  callback_data="acc_list",  style="success"),
        ],
    ]
    if not is_owner:
        rows.append([SB_ROW("💎 Premium" if not is_prem else "💎 Renew / Upgrade",
                            callback_data="menu_premium", style="success")])
    if res_doc:
        rows += [
            [
                SB_ROW("💸 Withdraw INR",   callback_data="res_withdraw_inr",   style="success"),
                SB_ROW("⭐ Withdraw Stars", callback_data="res_withdraw_stars", style="success"),
            ],
            [SB_ROW("🪙 Withdraw Crypto",   callback_data="res_withdraw_crypto", style="success")],
            [SB_ROW("◀️ Reseller Panel",    callback_data="menu_reseller",       style="success")],
        ]
    rows.append([SB_ROW("🏠 Main Menu", callback_data="menu_main", style="primary")])
    return txt, rows


@router.callback_query(F.data == "menu_profile")
async def cb_menu_profile(call: types.CallbackQuery):
    await call.answer()
    txt, rows = await _build_dashboard(call.from_user.id, call.from_user)
    await _menu_edit_or_send(call, txt, rows)


@router.callback_query(F.data == "profile_check_acc")
async def cb_check_accounts(call: types.CallbackQuery):
    """Live health check: connect to each account, mark active/inactive accordingly."""
    import asyncio
    from telethon import TelegramClient
    from telethon.sessions import StringSession
    from config import API_ID, API_HASH
    from database import set_account_active
    uid  = call.from_user.id
    accs = await accounts_col.find({"owner_id": uid}).to_list(100)
    if not accs:
        await call.answer("No accounts linked.", show_alert=True); return
    await call.answer("🩺 Checking accounts… this takes a few seconds", show_alert=False)

    async def check(acc):
        client = make_client(acc.get("session_string", ""))
        try:
            await asyncio.wait_for(client.connect(), timeout=25)
            ok = await client.is_user_authorized()
            reason = "" if ok else "session expired"
        except Exception as e:
            ok, reason = False, f"{e.__class__.__name__}"
        finally:
            try: await client.disconnect()
            except Exception: pass
        # accounts frozen by plan expiry stay inactive until renewal
        if ok and acc.get("frozen"):
            return acc["phone"], False, "frozen (plan limit)", False
        await set_account_active(uid, acc["phone"], ok, reason)
        return acc["phone"], ok, reason, True

    results = await asyncio.gather(*[check(a) for a in accs])
    lines = [f"{'🟢' if ok else '🔴'} <code>{ph}</code>" + (f" — {why}" if why else "") for ph, ok, why, _ in results]
    await call.message.answer(ui.header("🩺", "Account health", "Live check of your accounts") + "\n\n" + ui.quote("\n".join(lines)))
    txt, rows = await _build_dashboard(uid, call.from_user)
    await _menu_edit_or_send(call, txt, rows)
