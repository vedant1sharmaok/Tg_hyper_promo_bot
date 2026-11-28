import asyncio
import html
import re
import logging
import datetime
from aiogram import Router, types, F
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import StatesGroup, State
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from database import (
    users_col, campaigns_col, accounts_col, logs_col,
    get_setting, set_setting,
    add_force_join_channel, remove_force_join_channel, get_force_join_channels,
    welcome_media_col, get_premium_limits, get_payment_maintenance,
    get_premium_plans, set_premium_plans, db_count, get_all_dbs,
    delete_welcome_media_all_dbs, delete_old_logs_all_dbs, ping_all_dbs,
    resellers_col, withdrawals_col,
)
from config import ADMINS

router = Router()
logger = logging.getLogger("handlers.admin_panel")

def is_admin(uid): return uid in ADMINS

def _back(cb="adm_back", label="🔙 Admin Panel"):
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text=label, callback_data=cb),
        InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"),
    )
    return b.as_markup()

def admin_panel_keyboard() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="📊 Statistics",       callback_data="adm_stats"),
        InlineKeyboardButton(text="👥 Users",             callback_data="adm_users"),
    )
    b.row(
        InlineKeyboardButton(text="💎 Premium Mgmt",     callback_data="adm_premium"),
        InlineKeyboardButton(text="🔒 Force Join",        callback_data="adm_forcejoin"),
    )
    b.row(
        InlineKeyboardButton(text="📢 Broadcast",         callback_data="adm_broadcast"),
        InlineKeyboardButton(text="🤖 Auto-Join Config",  callback_data="adm_autojoin"),
    )
    b.row(
        InlineKeyboardButton(text="🖼️ Pre-Dashboard",    callback_data="adm_predash_config"),
        InlineKeyboardButton(text="🏠 Main Page Media",   callback_data="adm_home_media"),
    )
    b.row(
        InlineKeyboardButton(text="💰 Payment Config",    callback_data="adm_payment"),
        InlineKeyboardButton(text="🚧 Maintenance Mode",  callback_data="adm_maintenance"),
    )
    b.row(
        InlineKeyboardButton(text="📏 User Limits",       callback_data="adm_limits"),
        InlineKeyboardButton(text="⚙️ Bot Settings",      callback_data="adm_settings"),
    )
    b.row(
        InlineKeyboardButton(text="📋 System Logs",       callback_data="adm_syslogs"),
        InlineKeyboardButton(text="🧹 Clean Old Logs",    callback_data="adm_cleanlogs"),
    )
    b.row(InlineKeyboardButton(text="🗃️ Backup & Logs",   callback_data="adm_bklogs"))
    b.row(
        InlineKeyboardButton(text="📣 All Campaigns",     callback_data="adm_all_campaigns"),
        InlineKeyboardButton(text="🔐 All Accounts",      callback_data="adm_all_accounts"),
    )
    b.row(
        InlineKeyboardButton(text="🚫 Ban User",          callback_data="adm_ban_user"),
        InlineKeyboardButton(text="✅ Unban User",         callback_data="adm_unban_user"),
    )
    b.row(
        InlineKeyboardButton(text="⏱️ Free Tier Config",  callback_data="adm_free_tier"),
        InlineKeyboardButton(text="🤝 Reseller Mgmt",     callback_data="adm_resellers"),
    )
    b.row(
        InlineKeyboardButton(text="📥 Bulk Join Channel", callback_data="adm_bulk_join"),
        InlineKeyboardButton(text="🤖 Bulk Start Bot",    callback_data="adm_bulk_start"),
    )
    b.row(InlineKeyboardButton(text="📜 Terms & Privacy",  callback_data="adm_tos"))
    b.row(InlineKeyboardButton(text="🏠 Main Menu",       callback_data="menu_main"))
    return b.as_markup()

class AdminStates(StatesGroup):
    broadcast          = State()
    give_premium_uid   = State()
    give_premium_days  = State()
    revoke_premium_uid = State()
    adjust_days_uid    = State()
    adjust_days_val    = State()
    add_force_ch       = State()
    set_limit_key      = State()
    set_limit_val      = State()
    setting_val        = State()
    add_auto_join      = State()
    welcome_media      = State()
    welcome_media_home = State()
    pay_val            = State()
    plan_add           = State()
    plan_edit          = State()
    find_user          = State()
    ai_config_val      = State()
    referral_val       = State()
    splash_media       = State()
    plan_desc          = State()
    ban_uid            = State()
    unban_uid          = State()
    splash_link_val    = State()
    predash_media      = State()
    free_tier_val      = State()
    cleanlogs_days     = State()
    reseller_add_uid   = State()
    reseller_edit      = State()
    bulk_join_link     = State()   # bulk join: waiting for channel/group link
    bulk_start_link    = State()   # bulk start: waiting for bot link
    tos_val            = State()   # terms & privacy: waiting for a link / the page text
    give_premium_plan   = State()   # Item 16: choose existing plan
    give_premium_custom = State()   # Item 16: enter custom plan

# ── /panel ────────────────────────────────────────────────────────────────────

@router.message(Command("panel"))
async def panel_main(msg: types.Message):
    if not is_admin(msg.from_user.id): return await msg.answer("🚫 Not authorized.")
    await msg.answer("🛠️ <b>Admin Panel</b>", reply_markup=admin_panel_keyboard())

@router.callback_query(F.data == "adm_back")
async def cb_adm_back(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.clear()          # "Cancel" on any admin prompt must also drop its waiting state
    try: await call.message.edit_text("🛠️ <b>Admin Panel</b>", reply_markup=admin_panel_keyboard())
    except Exception: await call.message.answer("🛠️ <b>Admin Panel</b>", reply_markup=admin_panel_keyboard())

# ── Statistics ────────────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_stats")
async def cb_stats(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    total_u  = await users_col.count_documents({})
    prem_u   = await users_col.count_documents({"is_premium": True})
    total_c  = await campaigns_col.count_documents({})
    active_c = await campaigns_col.count_documents({"status": "active"})
    paused_c = await campaigns_col.count_documents({"status": "paused"})
    total_a  = await accounts_col.count_documents({})
    total_l  = await logs_col.count_documents({})
    success_l = await logs_col.count_documents({"status": "success"})
    today    = datetime.datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    from bson import ObjectId
    today_u  = await users_col.count_documents({"_id": {"$gte": ObjectId.from_datetime(today)}})

    txt = (
        "📊 <b>System Statistics</b>\n\n"
        f"👤 Total Users: <b>{total_u}</b> (+{today_u} today)\n"
        f"💎 Premium Users: <b>{prem_u}</b>\n\n"
        f"📣 Campaigns: <b>{total_c}</b> (▶️{active_c} active, ⏸{paused_c} paused)\n"
        f"🔐 Accounts Linked: <b>{total_a}</b>\n\n"
        f"📋 Total Logs: <b>{total_l}</b> (✅{success_l} success)"
    )
    try: await call.message.edit_text(txt, reply_markup=_back())
    except Exception: await call.message.answer(txt, reply_markup=_back())

# ── Users ─────────────────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_users")
async def cb_adm_users(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="📋 Recent Users",  callback_data="adm_list_users"),
        InlineKeyboardButton(text="🔍 Find User",     callback_data="adm_find_user"),
    )
    b.row(InlineKeyboardButton(text="💎 Premium List", callback_data="adm_premium_list"))
    b.row(
        InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
        InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"),
    )
    try: await call.message.edit_text("👥 <b>User Management</b>", reply_markup=b.as_markup())
    except Exception: await call.message.answer("👥 <b>User Management</b>", reply_markup=b.as_markup())

@router.callback_query(F.data == "adm_list_users")
async def cb_list_users(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    users = await users_col.find({}).sort("_id", -1).to_list(25)
    txt = "👥 <b>Recent 25 Users</b>\n\n"
    for u in users:
        badge = "💎" if u.get("is_premium") else "🆓"
        txt += f"{badge} <code>{u['telegram_id']}</code> @{u.get('username','?')} - {u.get('first_name','')}\n"
    try: await call.message.edit_text(txt, reply_markup=_back("adm_users", "🔙 Users"))
    except Exception: await call.message.answer(txt, reply_markup=_back("adm_users", "🔙 Users"))

@router.callback_query(F.data == "adm_premium_list")
async def cb_premium_list(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    users = await users_col.find({"is_premium": True}).to_list(50)
    if not users:
        return await call.message.answer("No premium users.", reply_markup=_back("adm_users", "🔙 Users"))
    txt = "💎 <b>Premium Users</b>\n\n"
    for u in users:
        exp = u.get("premium_expiry")
        exp_txt = exp.strftime("%Y-%m-%d") if isinstance(exp, datetime.datetime) else "∞"
        txt += f"<code>{u['telegram_id']}</code> @{u.get('username','?')} - exp {exp_txt}\n"
    try: await call.message.edit_text(txt, reply_markup=_back("adm_users", "🔙 Users"))
    except Exception: await call.message.answer(txt, reply_markup=_back("adm_users", "🔙 Users"))

@router.callback_query(F.data == "adm_find_user")
async def cb_find_user(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.find_user)
    await call.message.answer("🔍 Send user ID or @username to look up:")

@router.message(AdminStates.find_user)
async def step_find_user(msg: types.Message, state: FSMContext):
    query = msg.text.strip().lstrip("@")
    try:
        user = await users_col.find_one({"telegram_id": int(query)})
    except ValueError:
        user = await users_col.find_one({"username": query})
    if not user:
        await msg.answer("❌ User not found.")
        await state.clear(); return
    is_prem = user.get("is_premium", False)
    exp     = user.get("premium_expiry")
    exp_txt = exp.strftime("%Y-%m-%d") if isinstance(exp, datetime.datetime) else "None"
    accs    = await accounts_col.count_documents({"owner_id": user["telegram_id"]})
    camps   = await campaigns_col.count_documents({"owner_id": user["telegram_id"]})
    txt = (
        f"👤 <b>User Info</b>\n\n"
        f"ID: <code>{user['telegram_id']}</code>\n"
        f"Username: @{user.get('username','?')}\n"
        f"Name: {user.get('first_name','?')}\n"
        f"Language: {user.get('language','en')}\n"
        f"Premium: {'💎 Yes' if is_prem else '🆓 No'}\n"
        f"Expiry: {exp_txt}\n"
        f"Accounts: {accs} | Campaigns: {camps}"
    )
    uid_str = str(user["telegram_id"])
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="💎 Give Premium",  callback_data=f"adm_qgive_{uid_str}"),
        InlineKeyboardButton(text="❌ Revoke Premium", callback_data=f"adm_qrevoke_{uid_str}"),
    )
    b.row(
        InlineKeyboardButton(text="🔙 Users",    callback_data="adm_users"),
        InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"),
    )
    await msg.answer(txt, reply_markup=b.as_markup())
    await state.clear()

@router.callback_query(F.data.startswith("adm_qgive_"))
async def cb_qgive(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    uid = int(call.data.replace("adm_qgive_", ""))
    await call.answer()
    await state.set_state(AdminStates.give_premium_days)
    await state.update_data(target_uid=uid, premium_action="give")
    await call.message.answer(f"📅 Days of premium to give to <code>{uid}</code>:")

@router.callback_query(F.data.startswith("adm_qrevoke_"))
async def cb_qrevoke(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    uid = int(call.data.replace("adm_qrevoke_", ""))
    await users_col.update_one({"telegram_id": uid}, {"$set": {"is_premium": False, "premium_expiry": None}})
    await call.answer(f"✅ Revoked premium from {uid}")
    try:
        await call.bot.send_message(uid, "⚠️ Your Premium has been revoked by admin.")
    except Exception: pass

# ── Premium Management ────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_premium")
async def cb_adm_premium(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="✅ Give Premium",   callback_data="adm_give_premium"),
        InlineKeyboardButton(text="❌ Revoke Premium", callback_data="adm_revoke_premium"),
    )
    b.row(
        InlineKeyboardButton(text="➕ Add Days",       callback_data="adm_add_days"),
        InlineKeyboardButton(text="➖ Remove Days",    callback_data="adm_remove_days"),
    )
    b.row(
        InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
        InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"),
    )
    try: await call.message.edit_text("💎 <b>Premium Management</b>", reply_markup=b.as_markup())
    except Exception: await call.message.answer("💎 <b>Premium Management</b>", reply_markup=b.as_markup())

async def _start_premium_action(call, state, action, prompt):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.give_premium_uid)
    await state.update_data(premium_action=action)
    await call.message.answer(prompt)

@router.callback_query(F.data == "adm_give_premium")
async def cb_give(call, state): await _start_premium_action(call, state, "give", "👤 Enter user ID to give premium:")
@router.callback_query(F.data == "adm_revoke_premium")
async def cb_revoke(call, state): await _start_premium_action(call, state, "revoke", "👤 Enter user ID to revoke premium:")
@router.callback_query(F.data == "adm_add_days")
async def cb_add(call, state): await _start_premium_action(call, state, "add", "👤 Enter user ID to add days to:")
@router.callback_query(F.data == "adm_remove_days")
async def cb_rmdays(call, state): await _start_premium_action(call, state, "remove", "👤 Enter user ID to remove days from:")

@router.message(AdminStates.give_premium_uid)
async def step_prem_uid(msg: types.Message, state: FSMContext):
    try: uid = int(msg.text.strip())
    except ValueError: await msg.answer("❌ Invalid ID:"); return
    data = await state.get_data()
    await state.update_data(target_uid=uid)
    action = data.get("premium_action", "give")
    if action == "revoke":
        await users_col.update_one({"telegram_id": uid}, {"$set": {"is_premium": False, "premium_expiry": None}})
        await msg.answer(f"✅ Premium revoked from <code>{uid}</code>.")
        try: await msg.bot.send_message(uid, "⚠️ Your Premium has been revoked by admin.")
        except Exception: pass
        await state.clear()
    elif action == "give":
        # Item 16: show plan picker instead of raw days entry
        plans = await get_premium_plans()
        b = InlineKeyboardBuilder()
        for p in plans:
            b.row(InlineKeyboardButton(
                text=f"📦 {p['name']} — {p.get('days', '?')}d",
                callback_data=f"adm_gp_plan:{p['id']}"
            ))
        b.row(InlineKeyboardButton(text="✏️ Make Custom Plan",  callback_data="adm_gp_custom_days"))
        b.row(InlineKeyboardButton(text="❌ Cancel", callback_data="adm_premium"))
        await state.set_state(AdminStates.give_premium_plan)
        await msg.answer(
            f"💎 <b>Choose a plan for <code>{uid}</code></b>:",
            reply_markup=b.as_markup()
        )
    else:
        await state.set_state(AdminStates.give_premium_days)
        lbl = {"add": "add", "remove": "remove"}.get(action, "adjust")
        await msg.answer(f"📅 How many days to {lbl}?")

@router.message(AdminStates.give_premium_days)
async def step_prem_days(msg: types.Message, state: FSMContext):
    try: days = int(msg.text.strip())
    except ValueError: await msg.answer("❌ Enter a number:"); return
    data   = await state.get_data()
    uid    = data["target_uid"]; action = data.get("premium_action", "give")
    now    = datetime.datetime.utcnow()
    user   = await users_col.find_one({"telegram_id": uid})

    if action == "give":
        exp = now + datetime.timedelta(days=days)
        await users_col.update_one({"telegram_id": uid}, {"$set": {"is_premium": True, "premium_expiry": exp},
                                                          "$unset": {"premium_limits": ""}}, upsert=True)
        from database import unfreeze_user_accounts
        await unfreeze_user_accounts(uid)
        await msg.answer(f"✅ Gave {days} days premium to <code>{uid}</code>. Expires {exp.strftime('%Y-%m-%d')}.")
        try: await msg.bot.send_message(uid, f"🎉 You received <b>{days} days</b> of Premium!")
        except Exception: pass
    elif action == "add":
        curr = user.get("premium_expiry", now) if user else now
        base = curr if isinstance(curr, datetime.datetime) and curr > now else now
        exp  = base + datetime.timedelta(days=days)
        was_prem = bool(user and user.get("is_premium"))
        upd = {"$set": {"is_premium": True, "premium_expiry": exp}}
        if not was_prem:
            upd["$unset"] = {"premium_limits": ""}
        await users_col.update_one({"telegram_id": uid}, upd, upsert=True)
        from database import unfreeze_user_accounts
        await unfreeze_user_accounts(uid)
        await msg.answer(f"✅ Added {days} days -> new expiry {exp.strftime('%Y-%m-%d')}.")
        try: await msg.bot.send_message(uid, f"🎁 <b>{days} days</b> added to your Premium! Expires {exp.strftime('%Y-%m-%d')}.")
        except Exception: pass
    elif action == "remove":
        curr = user.get("premium_expiry", now) if user else now
        if isinstance(curr, datetime.datetime):
            exp = curr - datetime.timedelta(days=days)
            if exp < now:
                await users_col.update_one({"telegram_id": uid}, {"$set": {"is_premium": False, "premium_expiry": None}})
                await msg.answer(f"❌ Premium expired (removed {days} days from <code>{uid}</code>).")
            else:
                await users_col.update_one({"telegram_id": uid}, {"$set": {"premium_expiry": exp}})
                await msg.answer(f"✅ Removed {days} days -> new expiry {exp.strftime('%Y-%m-%d')}.")
        else:
            await msg.answer("⚠️ No active expiry.")
    await state.clear()

# ── Force Join ────────────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_forcejoin")
async def cb_forcejoin(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    channels = await get_force_join_channels()
    ch_list  = "\n".join(f"• @{c}" for c in channels) or "None"
    doc = await welcome_media_col.find_one({"type": "force_join"})
    media_status = _media_type_label(doc)
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="➕ Add Channel",    callback_data="adm_fj_add"),
        InlineKeyboardButton(text="❌ Remove Channel", callback_data="adm_fj_rm"),
    )
    b.row(
        InlineKeyboardButton(text="🖼️ Set FJ Media",    callback_data="adm_fj_media"),
        InlineKeyboardButton(text="✏️ Set FJ Caption",  callback_data="adm_fj_caption"),
    )
    b.row(InlineKeyboardButton(text="🗑️ Clear FJ Media", callback_data="adm_fj_media_clear"))
    b.row(
        InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
        InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"),
    )
    txt = (
        f"🔒 <b>Force-Join Channels</b>\n\n"
        f"Channels:\n{ch_list}\n\n"
        f"Force-join message media: <b>{media_status}</b>"
    )
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data == "adm_fj_media")
async def cb_fj_media(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.welcome_media)
    await state.update_data(wm_target="force_join")
    await call.message.answer(
        "🖼️ <b>Set Force-Join Media</b>\n\n"
        "Send a photo or video (with optional caption) to show on the force-join screen.\n"
        "The caption will be used as the join prompt text."
    )

@router.callback_query(F.data == "adm_fj_caption")
async def cb_fj_caption(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.welcome_media)
    await state.update_data(wm_target="force_join_caption")
    await call.message.answer(
        "✏️ <b>Set Force-Join Caption</b>\n\nSend the text to show on the force-join screen:\n"
        "(HTML supported: <b>bold</b>, <i>italic</i>)"
    )

@router.callback_query(F.data == "adm_fj_media_clear")
async def cb_fj_media_clear(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await delete_welcome_media_all_dbs("force_join")
    await call.answer("✅ Force-join media cleared.")
    await cb_forcejoin(call)

@router.callback_query(F.data == "adm_fj_add")
async def cb_fj_add(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer(); await state.set_state(AdminStates.add_force_ch)
    await call.message.answer("📢 Send channel username(s) to add (comma-separated, e.g. @chan1, @chan2):")

@router.message(AdminStates.add_force_ch)
async def step_add_fj(msg: types.Message, state: FSMContext):
    chs   = [c.strip() for c in msg.text.replace(",", " ").split() if c.strip()]
    added = [ch for ch in chs if await add_force_join_channel(ch)]
    await msg.answer(f"✅ Added: {', '.join(added) or 'None (already exist)'}", reply_markup=_back())
    await state.clear()

@router.callback_query(F.data == "adm_fj_rm")
async def cb_fj_rm(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    chs = await get_force_join_channels()
    if not chs:
        await call.message.answer("No channels.", reply_markup=_back()); return
    b = InlineKeyboardBuilder()
    for ch in chs:
        b.row(InlineKeyboardButton(text=f"❌ @{ch}", callback_data=f"adm_fj_rmch_{ch}"))
    b.row(InlineKeyboardButton(text="🔙 Back", callback_data="adm_forcejoin"))
    await call.message.answer("Select channel to remove:", reply_markup=b.as_markup())

@router.callback_query(F.data.startswith("adm_fj_rmch_"))
async def cb_fj_rmch(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    ch = call.data.replace("adm_fj_rmch_", "")
    ok = await remove_force_join_channel(ch)
    await call.answer(f"{'✅ Removed' if ok else '❌ Not found'}: @{ch}")
    try: await call.message.delete()
    except Exception: pass

# ── Broadcast ─────────────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_broadcast")
async def cb_broadcast(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer(); await state.set_state(AdminStates.broadcast)
    await call.message.answer(
        "📢 <b>Broadcast</b>\n\nSend the message to broadcast (text/photo/video/sticker).\n"
        "It will be copied to ALL users."
    )

@router.message(AdminStates.broadcast)
async def step_broadcast(msg: types.Message, state: FSMContext):
    users = await users_col.find({}).to_list(10000)
    sent = failed = 0
    for u in users:
        try: await msg.copy_to(u["telegram_id"]); sent += 1
        except Exception: failed += 1
    await msg.answer(f"📢 Done! ✅ {sent} sent | ❌ {failed} failed", reply_markup=_back())
    await state.clear()

# ── Auto-Join Config ──────────────────────────────────────────────────────────

def _fmt_aj(c: str) -> str:
    return c if ("/" in c or c.startswith("@")) else f"@{c}"


@router.callback_query(F.data == "adm_autojoin")
async def cb_autojoin(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    from database import get_auto_join_channels
    chs = await get_auto_join_channels()
    ch_list = ", ".join(_fmt_aj(c) for c in chs) or "None"
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="➕ Add Channels", callback_data="adm_aj_add"),
        InlineKeyboardButton(text="🗑 Clear All",    callback_data="adm_aj_clear"),
    )
    b.row(
        InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
        InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"),
    )
    txt = f"🤖 <b>Auto-Join Channels</b>\n(Free users auto-join these when adding account)\n\n{ch_list}"
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data == "adm_aj_add")
async def cb_aj_add(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer(); await state.set_state(AdminStates.add_auto_join)
    await call.message.answer(
        "Send the channels/groups free users' accounts must join — any format, "
        "separated by commas / spaces / new lines:\n\n"
        "<code>@channel</code>, <code>https://t.me/channel</code>, "
        "<code>https://t.me/+AbCdEf...</code> (private invite), "
        "<code>t.me/joinchat/AbCdEf...</code>, <code>tg://join?invite=AbCdEf...</code>")

@router.message(AdminStates.add_auto_join)
async def step_aj_add(msg: types.Message, state: FSMContext):
    from database import get_auto_join_channels
    from utils.link_parser import extract_group_refs
    existing = await get_auto_join_channels()
    refs     = extract_group_refs(msg.text or "")
    good     = [r for r in refs if r.joinable]
    bad      = [r for r in refs if not r.joinable]
    if not good:
        await msg.answer("❌ No valid channel/group found. Send @usernames or t.me / invite links.")
        return
    # usernames stay as plain names (backwards compatible), invites as full https://t.me/+HASH links
    new_chs  = [r.value if r.kind == "username" else r.canonical for r in good]
    merged   = list(dict.fromkeys(existing + new_chs))
    await set_setting("auto_join_channels", merged)
    note = f"\n\n⚠️ Ignored: {', '.join(r.raw[:30] for r in bad[:5])}" if bad else ""
    await msg.answer(f"✅ Updated: {', '.join(_fmt_aj(c) for c in merged)}{note}", reply_markup=_back())
    await state.clear()

@router.callback_query(F.data == "adm_aj_clear")
async def cb_aj_clear(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await set_setting("auto_join_channels", [])
    await call.answer("✅ Cleared.")
    await cb_autojoin(call)

# ── Media helpers ─────────────────────────────────────────────────────────────

def _media_type_label(doc):
    if not doc: return "None"
    cap = (doc.get("caption") or "")[:50]
    return f"Type: <b>{doc['media_type']}</b>" + (f" - <i>{cap}</i>" if cap else "")

# ── Welcome Media (Start page) ────────────────────────────────────────────────

@router.callback_query(F.data == "adm_welcome_media")
async def cb_welcome_media(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    doc = await welcome_media_col.find_one({"type": "start"})
    cur = _media_type_label(doc)
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="📤 Set Media",        callback_data="adm_wm_set"),
        InlineKeyboardButton(text="✏️ Set Caption Only", callback_data="adm_wm_caption"),
    )
    b.row(InlineKeyboardButton(text="🗑 Remove", callback_data="adm_wm_clear"))
    b.row(
        InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
        InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"),
    )
    txt = f"🖼️ <b>Start Page Media</b>\n<i>Shown when user sends /start</i>\n\nCurrent: {cur}"
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data == "adm_wm_set")
async def cb_wm_set(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.update_data(wm_target="start")
    await state.set_state(AdminStates.welcome_media)
    await call.message.answer(
        "📤 <b>Set Start Page Media</b>\n\nSend a photo, video, or sticker.\n"
        "The caption of your message will be used as the start page text.\n\n"
        "<i>Tip: Send media with a caption for best results.</i>"
    )

@router.callback_query(F.data == "adm_wm_caption")
async def cb_wm_caption_only(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.welcome_media)
    await state.update_data(wm_target="start_caption_only")
    await call.message.answer(
        "✏️ <b>Set Start Page Caption/Text</b>\n\nSend the text you want to show on the /start page.\n"
        "HTML is supported: <b>bold</b>, <i>italic</i>, <code>code</code>\n\n"
        "<i>(This updates the caption/text only - media is kept as-is.)</i>"
    )

@router.message(AdminStates.welcome_media)
async def step_wm(msg: types.Message, state: FSMContext):
    data   = await state.get_data()
    target = data.get("wm_target", "start")

    # Caption-only updates
    if target in ("start_caption_only", "force_join_caption"):
        if not msg.text:
            await msg.answer("⚠️ Please send a text message for the caption."); return
        db_type = "start" if target == "start_caption_only" else "force_join"
        existing = await welcome_media_col.find_one({"type": db_type}) or {}
        existing["caption"] = msg.text
        existing["type"] = db_type
        if "media_type" not in existing:
            existing["media_type"] = "text"
            existing["file_id"] = None
        await welcome_media_col.replace_one({"type": db_type}, existing, upsert=True)
        label = "Start page" if db_type == "start" else "Force-join"
        await msg.answer(f"✅ {label} caption updated!", reply_markup=_back())
        await state.clear(); return

    # Media upload — target is the db type ("start", "force_join", etc.)
    db_type = target
    doc = {"type": db_type, "caption": msg.caption or ""}
    if msg.photo:
        doc.update({"media_type": "photo",    "file_id": msg.photo[-1].file_id})
    elif msg.video:
        doc.update({"media_type": "video",    "file_id": msg.video.file_id})
    elif msg.sticker:
        doc.update({"media_type": "sticker",  "file_id": msg.sticker.file_id})
    elif msg.text:
        doc.update({"media_type": "text",     "file_id": None, "caption": msg.text})
    elif msg.document:
        doc.update({"media_type": "document", "file_id": msg.document.file_id})
    else:
        await msg.answer("⚠️ Unsupported media type. Send photo, video, sticker, or text.")
        await state.clear(); return

    await welcome_media_col.replace_one({"type": db_type}, doc, upsert=True)
    label_map = {"start": "Start page", "force_join": "Force-join", "home": "Main menu"}
    label = label_map.get(db_type, db_type.replace("_", " ").title())
    await msg.answer(
        f"✅ {label} media set!\nType: <b>{doc['media_type']}</b>"
        + (f"\nCaption: {doc['caption'][:80]}" if doc["caption"] else ""),
        reply_markup=_back()
    )
    await state.clear()

@router.callback_query(F.data == "adm_wm_clear")
async def cb_wm_clear(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await delete_welcome_media_all_dbs("start")
    await call.answer("✅ Start page media removed.")
    await cb_welcome_media(call)

# ── Home / Main Page Media ─────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_home_media")
async def cb_home_media(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    doc = await welcome_media_col.find_one({"type": "home"})
    cur = _media_type_label(doc)
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="📤 Set Media",        callback_data="adm_hm_set"),
        InlineKeyboardButton(text="✏️ Set Caption Only", callback_data="adm_hm_caption"),
    )
    b.row(InlineKeyboardButton(text="🗑 Remove", callback_data="adm_hm_clear"))
    b.row(
        InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
        InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"),
    )
    txt = f"🏠 <b>Main Page Media</b>\n<i>Shown on the Main Menu (🏠 button)</i>\n\nCurrent: {cur}"
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data == "adm_hm_set")
async def cb_hm_set(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.update_data(wm_target="home")
    await state.set_state(AdminStates.welcome_media_home)
    await call.message.answer(
        "📤 <b>Set Main Page Media</b>\n\nSend a photo, video, or sticker.\n"
        "The caption of your message will be used as the main menu text.\n\n"
        "<i>Tip: Send media with a caption for best results.</i>"
    )

@router.callback_query(F.data == "adm_hm_caption")
async def cb_hm_caption_only(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.welcome_media_home)
    await state.update_data(wm_target="home_caption_only")
    await call.message.answer(
        "✏️ <b>Set Main Menu Caption/Text</b>\n\nSend the text you want to show on the main menu.\n"
        "HTML is supported: <b>bold</b>, <i>italic</i>, <code>code</code>\n\n"
        "<i>(This updates the caption/text only - media is kept as-is.)</i>"
    )

@router.message(AdminStates.welcome_media_home)
async def step_wm_home(msg: types.Message, state: FSMContext):
    data   = await state.get_data()
    target = data.get("wm_target", "home")

    if target == "home_caption_only":
        if not msg.text:
            await msg.answer("⚠️ Please send a text message for the caption."); return
        existing = await welcome_media_col.find_one({"type": "home"}) or {}
        existing["caption"] = msg.text
        existing["type"] = "home"
        if "media_type" not in existing:
            existing["media_type"] = "text"
            existing["file_id"] = None
        await welcome_media_col.replace_one({"type": "home"}, existing, upsert=True)
        await msg.answer("✅ Main page caption updated!", reply_markup=_back())
        await state.clear(); return

    doc = {"type": "home", "caption": msg.caption or ""}
    if msg.photo:
        doc.update({"media_type": "photo",    "file_id": msg.photo[-1].file_id})
    elif msg.video:
        doc.update({"media_type": "video",    "file_id": msg.video.file_id})
    elif msg.sticker:
        doc.update({"media_type": "sticker",  "file_id": msg.sticker.file_id})
    elif msg.text:
        doc.update({"media_type": "text",     "file_id": None, "caption": msg.text})
    elif msg.document:
        doc.update({"media_type": "document", "file_id": msg.document.file_id})
    else:
        await msg.answer("⚠️ Unsupported media type. Send photo, video, sticker, or text.")
        await state.clear(); return

    await welcome_media_col.replace_one({"type": "home"}, doc, upsert=True)
    await msg.answer(
        f"✅ Main page media set!\nType: <b>{doc['media_type']}</b>"
        + (f"\nCaption: {doc['caption'][:80]}" if doc["caption"] else ""),
        reply_markup=_back()
    )
    await state.clear()

@router.callback_query(F.data == "adm_hm_clear")
async def cb_hm_clear(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await delete_welcome_media_all_dbs("home")
    await call.answer("✅ Main page media removed.")
    await cb_home_media(call)

# ── Payment Maintenance ────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_maintenance")
async def cb_maintenance(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    is_maint = await get_payment_maintenance()
    status_txt = "🔴 <b>ON</b> (users see maintenance notice)" if is_maint else "🟢 <b>OFF</b> (payments working normally)"
    b = InlineKeyboardBuilder()
    toggle_lbl = "🟢 Turn OFF Maintenance" if is_maint else "🔴 Turn ON Maintenance"
    b.row(InlineKeyboardButton(text=toggle_lbl, callback_data="adm_maint_toggle"))
    b.row(
        InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
        InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"),
    )
    txt = f"🚧 <b>Payment Maintenance Mode</b>\n\nStatus: {status_txt}\n\nWhen ON, users tapping any payment button will see a maintenance notice instead."
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data == "adm_maint_toggle")
async def cb_maint_toggle(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    current = await get_payment_maintenance()
    await set_setting("payment_maintenance", not current)
    state_txt = "ENABLED 🔴" if not current else "DISABLED 🟢"
    await call.answer(f"✅ Maintenance {state_txt}", show_alert=True)
    await cb_maintenance(call)


# ── Premium Plans Management ───────────────────────────────────────────────────

_PLAN_INT_KEYS  = ("stars", "inr", "usd", "days", "accounts", "campaigns", "max_groups",
                   "max_messages", "min_delay", "autojoin_daily")
_PLAN_BOOL_KEYS = ("auto_dm", "auto_reply", "forward_post")

PLAN_TEMPLATE = (
    "<code>name: Pro Plan</code>\n"
    "<code>description: For serious advertisers</code>\n"
    "<code>stars: 500</code>\n"
    "<code>inr: 199</code>\n"
    "<code>usd: 3</code>\n"
    "<code>days: 30</code>\n"
    "<code>accounts: 10</code>   (max linked accounts, 0 = unlimited)\n"
    "<code>campaigns: 20</code>   (max campaigns, 0 = unlimited)\n"
    "<code>max_groups: 0</code>   (max groups per campaign, 0 = unlimited)\n"
    "<code>max_messages: 10</code>   (messages per multi-message campaign, 1-10)\n"
    "<code>min_delay: 0</code>   (lowest allowed delay between groups, seconds)\n"
    "<code>autojoin_daily: 0</code>   (auto-joins per day, 0 = unlimited)\n"
    "<code>auto_dm: yes</code>   (Auto DM feature)\n"
    "<code>auto_reply: yes</code>   (in-group auto-reply)\n"
    "<code>forward_post: yes</code>   (forward-post campaigns)"
)


def _plan_line(p: dict) -> str:
    z = lambda v: "∞" if not v else str(v)
    yn = lambda v: "✅" if v else "❌"
    return (
        f"• <b>{p['name']}</b> — ⭐{p['stars']} / ₹{p.get('inr', 0)} / ${p.get('usd', 0)} · {p['days']}d\n"
        f"   📱 {z(p.get('accounts'))} accounts · 📣 {z(p.get('campaigns'))} campaigns · "
        f"👥 {z(p.get('max_groups'))} groups/camp · 🎲 {p.get('max_messages', 10)} msgs\n"
        f"   ⏱ min delay {p.get('min_delay', 0)}s · 🤝 {z(p.get('autojoin_daily'))} joins/day · "
        f"💬 DM {yn(p.get('auto_dm', True))} · ↩️ Reply {yn(p.get('auto_reply', True))} · "
        f"🔗 Fwd {yn(p.get('forward_post', True))}\n"
    )


def _parse_plan_text(text: str) -> dict:
    """key: value lines -> typed dict. Raises ValueError with a readable message."""
    raw = {}
    for line in (text or "").strip().splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            raw[k.strip().lower()] = v.strip()
    out = {}
    if raw.get("name"):        out["name"] = raw["name"]
    if "description" in raw:   out["description"] = raw["description"]
    for k in _PLAN_INT_KEYS:
        if k in raw and raw[k] != "":
            try:
                out[k] = int(float(raw[k]))
            except ValueError:
                raise ValueError(f"<b>{k}</b> must be a number (got “{raw[k]}”)")
            if out[k] < 0:
                raise ValueError(f"<b>{k}</b> can't be negative")
    for k in _PLAN_BOOL_KEYS:
        if k in raw:
            v = raw[k].lower()
            if v in ("yes", "y", "true", "on", "1", "enabled"):   out[k] = True
            elif v in ("no", "n", "false", "off", "0", "disabled"): out[k] = False
            else: raise ValueError(f"<b>{k}</b> must be yes or no")
    if "max_messages" in out:
        out["max_messages"] = max(1, min(10, out["max_messages"] or 10))
    return out


@router.callback_query(F.data == "adm_plans")
async def cb_plans(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    plans = await get_premium_plans()
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="➕ Add New Plan", callback_data="adm_plan_add"))
    for p in plans:
        b.row(
            InlineKeyboardButton(text=f"✏️ {p['name']}", callback_data=f"adm_plan_edit_{p['id']}"),
            InlineKeyboardButton(text="🗑 Delete",        callback_data=f"adm_plan_del_{p['id']}"),
        )
    b.row(
        InlineKeyboardButton(text="🔙 Payment Config", callback_data="adm_payment"),
        InlineKeyboardButton(text="🏠 Main Menu",      callback_data="menu_main"),
    )
    txt = "💎 <b>Premium Plans</b>\n\n" + ("".join(_plan_line(p) + "\n" for p in plans) or "No plans yet. Add one!")
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data == "adm_plan_add")
async def cb_plan_add(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.plan_add)
    await call.message.answer(
        "➕ <b>Add New Premium Plan</b>\n\nSend plan details (one per line). "
        "Only <b>name</b> and <b>stars</b> are required — everything else has a default:\n\n"
        + PLAN_TEMPLATE)

@router.message(AdminStates.plan_add)
async def step_plan_add(msg: types.Message, state: FSMContext):
    import uuid, re
    from database import PLAN_DEFAULTS
    try:
        data = _parse_plan_text(msg.text)
    except ValueError as e:
        await msg.answer(f"❌ {e}"); return
    if not data.get("name") or data.get("stars") is None:
        await msg.answer("❌ Must include at least <b>name</b> and <b>stars</b>."); return
    plan = dict(PLAN_DEFAULTS)
    plan.update({"description": "", "inr": 0, "usd": 0, "days": 30})
    plan.update(data)
    plan["id"] = re.sub(r"[^a-z0-9_]", "_", plan["name"].lower())[:20] + "_" + uuid.uuid4().hex[:4]

    plans = await get_premium_plans()
    if len(plans) == 1 and plans[0].get("id") == "basic" and plans[0].get("name") == "Basic Premium":
        plans = []
    plans.append(plan)
    await set_premium_plans(plans)
    await msg.answer(f"✅ Plan added!\n\n{_plan_line(plan)}", reply_markup=_back("adm_plans", "🔙 Plans"))
    await state.clear()

@router.callback_query(F.data.startswith("adm_plan_del_"))
async def cb_plan_del(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    plan_id = call.data.replace("adm_plan_del_", "")
    plans   = await get_premium_plans()
    plans   = [p for p in plans if p["id"] != plan_id]
    await set_premium_plans(plans)
    await call.answer("✅ Plan deleted.")
    await cb_plans(call)

@router.callback_query(F.data.startswith("adm_plan_edit_"))
async def cb_plan_edit(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    plan_id = call.data.replace("adm_plan_edit_", "")
    plans   = await get_premium_plans()
    plan    = next((p for p in plans if p["id"] == plan_id), None)
    if not plan:
        await call.answer("❌ Not found"); return
    await call.answer()
    await state.set_state(AdminStates.plan_edit)
    await state.update_data(editing_plan_id=plan_id)
    yn = lambda v: "yes" if v else "no"
    cur = (
        f"name: {plan['name']}\ndescription: {plan.get('description', '')}\n"
        f"stars: {plan['stars']}\ninr: {plan.get('inr', 0)}\nusd: {plan.get('usd', 0)}\ndays: {plan['days']}\n"
        f"accounts: {plan.get('accounts', 0)}\ncampaigns: {plan.get('campaigns', 0)}\n"
        f"max_groups: {plan.get('max_groups', 0)}\nmax_messages: {plan.get('max_messages', 10)}\n"
        f"min_delay: {plan.get('min_delay', 0)}\nautojoin_daily: {plan.get('autojoin_daily', 0)}\n"
        f"auto_dm: {yn(plan.get('auto_dm', True))}\nauto_reply: {yn(plan.get('auto_reply', True))}\n"
        f"forward_post: {yn(plan.get('forward_post', True))}"
    )
    await call.message.answer(
        f"✏️ <b>Edit Plan: {plan['name']}</b>\n\nSend only the lines you want to change "
        f"(0 = unlimited for numeric limits). Current values:\n<code>{cur}</code>\n\n"
        "<i>Changes apply to new purchases/grants; existing subscribers keep the limits they bought.</i>")

@router.message(AdminStates.plan_edit)
async def step_plan_edit(msg: types.Message, state: FSMContext):
    data_st = await state.get_data()
    plan_id = data_st.get("editing_plan_id")
    plans   = await get_premium_plans()
    idx     = next((i for i, p in enumerate(plans) if p["id"] == plan_id), None)
    if idx is None:
        await msg.answer("❌ Plan not found."); await state.clear(); return
    try:
        changes = _parse_plan_text(msg.text)
    except ValueError as e:
        await msg.answer(f"❌ {e}"); return
    if not changes:
        await msg.answer("❌ Nothing to update — send lines like <code>accounts: 5</code>"); return
    plans[idx].update(changes)
    await set_premium_plans(plans)
    await msg.answer(f"✅ Plan updated!\n\n{_plan_line(plans[idx])}", reply_markup=_back("adm_plans", "🔙 Plans"))
    await state.clear()

# ── Limits Config ─────────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_limits")
async def cb_limits(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    from database import get_free_limits
    free = await get_free_limits()
    prem = await get_premium_limits()
    prem_acc  = "∞ Unlimited" if prem["accounts"]  == 0 else str(prem["accounts"])
    prem_camp = "∞ Unlimited" if prem["campaigns"] == 0 else str(prem["campaigns"])
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="📱 Free Account Limit",  callback_data="adm_lim_free_acc"),
        InlineKeyboardButton(text="📣 Free Campaign Limit", callback_data="adm_lim_free_camp"),
    )
    b.row(
        InlineKeyboardButton(text="💎 Prem Account Limit",  callback_data="adm_lim_prem_acc"),
        InlineKeyboardButton(text="💎 Prem Campaign Limit", callback_data="adm_lim_prem_camp"),
    )
    b.row(
        InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
        InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"),
    )
    txt = (
        f"📏 <b>User Limits</b>\n\n"
        f"<b>🆓 Free Users:</b>\n"
        f"📱 Max Accounts: <code>{free['accounts']}</code>\n"
        f"📣 Max Campaigns: <code>{free['campaigns']}</code>\n\n"
        f"<b>💎 Premium Users:</b>\n"
        f"📱 Max Accounts: <code>{prem_acc}</code>\n"
        f"📣 Max Campaigns: <code>{prem_camp}</code>\n"
        f"<i>(Set 0 for unlimited)</i>"
    )
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

_LIMIT_KEY_MAP = {
    "adm_lim_free_acc":  ("free_account_limit",     "🆓 Free account limit (number):"),
    "adm_lim_free_camp": ("free_campaign_limit",    "🆓 Free campaign limit (number):"),
    "adm_lim_prem_acc":  ("premium_account_limit",  "💎 Premium account limit (0 = unlimited):"),
    "adm_lim_prem_camp": ("premium_campaign_limit", "💎 Premium campaign limit (0 = unlimited):"),
}

@router.callback_query(F.data.startswith("adm_lim_"))
async def cb_set_limit(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    cfg = _LIMIT_KEY_MAP.get(call.data)
    if not cfg: return
    await state.set_state(AdminStates.set_limit_key)
    await state.update_data(limit_key=cfg[0])
    await call.message.answer(cfg[1])

@router.message(AdminStates.set_limit_key)
async def step_limit(msg: types.Message, state: FSMContext):
    try: val = int(msg.text.strip())
    except ValueError: await msg.answer("❌ Enter a number:"); return
    data = await state.get_data()
    await set_setting(data["limit_key"], val)
    lbl = "∞ Unlimited" if val == 0 else str(val)
    await msg.answer(f"✅ Limit updated to <code>{lbl}</code>", reply_markup=_back())
    await state.clear()

# ── Bot Settings ──────────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_settings")
async def cb_settings(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    try: await call.answer()          # may already be answered (called again after the premium toggle)
    except Exception: pass
    bot_u      = await get_setting("bot_username", "")
    contact    = await get_setting("admin_contact_username", "")
    wm_bot     = await get_setting("watermark_bot_username", "")
    wm_updates = await get_setting("watermark_updates_channel", "")
    from utils.premium_emoji import is_bot_premium
    is_premium = await is_bot_premium()          # effective state (admin toggle, else BOT_IS_PREMIUM env)
    prem_lbl   = "💎 Premium: ON  ✅" if is_premium else "💎 Premium: OFF ❌"
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="🤖 Bot Username",      callback_data="adm_set_botuser"),
        InlineKeyboardButton(text="📞 Admin Contact",     callback_data="adm_set_contact"),
    )
    b.row(
        InlineKeyboardButton(text="🔖 Watermark Username", callback_data="adm_set_wm_bot"),
        InlineKeyboardButton(text="📢 Watermark Channel",  callback_data="adm_set_wm_updates"),
    )
    # Item 17: admin can set custom bio text (replaces full bio) or clear bio entirely
    b.row(
        InlineKeyboardButton(text="✏️ Set Custom Bio",     callback_data="adm_set_custom_bio"),
        InlineKeyboardButton(text="🗑 Remove Bio Content", callback_data="adm_remove_bio"),
    )
    b.row(InlineKeyboardButton(text=prem_lbl, callback_data="adm_toggle_premium"))
    # Item 15: help guide editor
    b.row(InlineKeyboardButton(text="📖 Edit Help Guide", callback_data="adm_set_help_guide"))
    # Item 14: DB backup channel
    b.row(InlineKeyboardButton(text="🗃️ Set DB Backup Channel", callback_data="adm_set_backup_channel"))

    b.row(
        InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
        InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"),
    )
    txt = (
        f"⚙️ <b>Bot Settings</b>\n\n"
        f"🤖 Bot Username: @{bot_u or 'not set'}\n"
        f"📞 Admin Contact: @{contact or 'not set'}\n\n"
        f"<b>Watermark</b> (added to account bio during campaigns):\n"
        f"🔖 Bot tag: @{wm_bot or 'not set'}\n"
        f"📢 Updates channel: @{wm_updates or 'not set'}\n\n"
        f"<b>Premium Emoji:</b> {'Active — custom emoji render (needs the bot OWNER to have Telegram Premium)' if is_premium else 'Inactive — normal emoji are used everywhere'}"
    )
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())


@router.callback_query(F.data == "adm_toggle_premium")
async def cb_toggle_premium(call: types.CallbackQuery):
    """Bug 4 fix: Admin can toggle bot premium status to control emoji rendering."""
    if not is_admin(call.from_user.id): return
    from utils.premium_emoji import is_bot_premium
    current = await is_bot_premium()             # effective state, so the first tap really flips it
    new_val = not current
    await set_setting("bot_is_premium", "true" if new_val else "false")
    # Invalidate cache so next message renders correctly immediately
    from utils.premium_emoji import invalidate_premium_cache
    invalidate_premium_cache()
    status = "✅ Enabled" if new_val else "❌ Disabled"
    await call.answer(f"Premium emoji {status}", show_alert=True)
    await cb_settings(call)  # Refresh the settings page

@router.callback_query(F.data.startswith("adm_set_"))
async def cb_set_something(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    key_map = {
        "adm_set_botuser":    ("bot_username",              "🤖 New bot username (without @):"),
        "adm_set_contact":    ("admin_contact_username",    "📞 New admin contact username (without @):"),
        "adm_set_wm_bot":     ("watermark_bot_username",    "🔖 Bot username for username watermark (without @):\nIf the second name space runs out, it will be removed and watermark appended."),
        "adm_set_wm_updates": ("watermark_updates_channel", "📢 Updates channel username watermark (without @)."),
        "adm_set_custom_bio": ("watermark_custom_bio",      "✏️ Send the <b>custom bio text</b> to set on all non-premium accounts.\n\nThis fully replaces the existing bio. Premium emojis are supported if you have Telegram Premium — just paste them directly.\n\nPremium users and the owner are exempt from watermarking."),
        "adm_set_help_guide": ("bot_help_guide",            "📖 Send the new <b>Help Guide</b> text.\n\nThis will be shown to users when they tap Help. HTML formatting and premium emojis are supported."),

        "adm_set_backup_channel":    ("db_backup_channel",    "🗃️ Send the channel username or ID for <b>daily DB backups</b>:\nExample: @my_backup_channel or -1001234567890"),
    }
    cfg = key_map.get(call.data)
    if not cfg: return
    await state.set_state(AdminStates.setting_val)
    await state.update_data(setting_key=cfg[0])
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="❌ Cancel", callback_data="adm_settings"))
    await call.message.answer(cfg[1], reply_markup=b.as_markup())


# Item 17: remove bio — sets watermark_remove_bio=True, clears custom bio
@router.callback_query(F.data == "adm_remove_bio")
async def cb_remove_bio(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await set_setting("watermark_custom_bio", "")
    await set_setting("watermark_remove_bio", True)
    await call.message.answer(
        "🗑 <b>Bio removal enabled.</b>\n\nOn the next watermark cycle, all non-premium account bios will be cleared.",
        reply_markup=_back("adm_settings", "🔙 Bot Settings")
    )


@router.message(AdminStates.setting_val)
async def step_setting_val(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    key  = data.get("setting_key", "")
    rich_keys = {
        "watermark_custom_bio", "bot_help_guide",
        
    }
    val = msg.text.strip()
    if key not in rich_keys and val.startswith("@"):
        val = val.lstrip("@")
    await set_setting(key, val)
    # If it was the remove-bio flag, also clear it so custom bio takes precedence
    if key == "watermark_custom_bio" and val:
        await set_setting("watermark_remove_bio", False)
    await msg.answer(
        f"✅ <b>Saved!</b>\n<code>{val[:200]}</code>",
        reply_markup=_back("adm_settings", "🔙 Bot Settings")
    )
    await state.clear()

# ── System Logs ───────────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_syslogs")
async def cb_syslogs(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    try:
        from services.log_maintenance import tail_file
        import html as _h
        last = tail_file("bot.log", 6000)                 # reads only the end of the file
        await call.message.answer(f"<pre>{_h.escape(last[-3800:])}</pre>", reply_markup=_back())
    except Exception as e:
        await call.message.answer(f"⚠️ {e}", reply_markup=_back())

@router.callback_query(F.data == "adm_cleanlogs")
async def cb_cleanlogs(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    b = InlineKeyboardBuilder()
    for d in [1, 2, 3, 7, 14, 30]:
        b.row(InlineKeyboardButton(text=f"🗑️ Delete older than {d}d", callback_data=f"adm_cleanlog_d:{d}"))
    b.row(InlineKeyboardButton(text="✏️ Custom days", callback_data="adm_cleanlog_custom"))
    b.row(InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"))
    try: await call.message.edit_text("🧹 <b>Clean Logs</b>\n\nSelect how old logs to delete:", reply_markup=b.as_markup())
    except Exception: await call.message.answer("🧹 <b>Clean Logs</b>\n\nSelect:", reply_markup=b.as_markup())

@router.callback_query(F.data.startswith("adm_cleanlog_d:"))
async def cb_cleanlog_days(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    days = int(call.data.split(":")[1])
    cutoff = datetime.datetime.utcnow() - datetime.timedelta(days=days)
    deleted = await delete_old_logs_all_dbs(cutoff)
    await call.message.answer(
        f"🧹 Deleted <b>{deleted}</b> log entries older than <b>{days} days</b> across all DBs.",
        reply_markup=_back()
    )

@router.callback_query(F.data == "adm_cleanlog_custom")
async def cb_cleanlog_custom(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.cleanlogs_days)
    await call.message.answer("✏️ Enter number of days (logs older than this will be deleted):")

@router.message(AdminStates.cleanlogs_days)
async def step_cleanlogs_days(msg: types.Message, state: FSMContext):
    if not is_admin(msg.from_user.id): await state.clear(); return
    try:
        days = int(msg.text.strip())
        if days < 1: raise ValueError
    except ValueError:
        await msg.answer("❌ Enter a positive number:"); return
    cutoff = datetime.datetime.utcnow() - datetime.timedelta(days=days)
    deleted = await delete_old_logs_all_dbs(cutoff)
    await msg.answer(
        f"🧹 Deleted <b>{deleted}</b> log entries older than <b>{days} days</b> across all DBs.",
        reply_markup=_back()
    )
    await state.clear()

# ── All Campaigns / Accounts ──────────────────────────────────────────────────

@router.callback_query(F.data == "adm_all_campaigns")
async def cb_all_campaigns(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    camps = await campaigns_col.find({}).sort("_id", -1).to_list(20)
    if not camps:
        return await call.message.answer("No campaigns.", reply_markup=_back())
    txt = "📣 <b>All Campaigns (latest 20)</b>\n\n"
    for c in camps:
        icon = {"active": "▶️", "paused": "⏸", "stopped": "⏹"}.get(c.get("status", "stopped"), "❓")
        txt += f"{icon} <b>{c['name']}</b> - owner <code>{c['owner_id']}</code>\n"
    try: await call.message.edit_text(txt, reply_markup=_back())
    except Exception: await call.message.answer(txt, reply_markup=_back())

@router.callback_query(F.data == "adm_all_accounts")
async def cb_all_accounts(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    accs = await accounts_col.find({}).sort("_id", -1).to_list(25)
    if not accs:
        return await call.message.answer("No accounts.", reply_markup=_back())
    txt = "🔐 <b>All Accounts (latest 25)</b>\n\n"
    for a in accs:
        txt += f"📱 <code>{a.get('phone','?')}</code> @{a.get('username','?')} - owner <code>{a.get('owner_id','?')}</code>\n"
    try: await call.message.edit_text(txt, reply_markup=_back())
    except Exception: await call.message.answer(txt, reply_markup=_back())

@router.message(Command("stats"))
async def cmd_stats(msg: types.Message):
    if not is_admin(msg.from_user.id): return await msg.answer("🚫 Not authorized.")
    total_u = await users_col.count_documents({})
    prem_u  = await users_col.count_documents({"is_premium": True})
    camps   = await campaigns_col.count_documents({})
    accs    = await accounts_col.count_documents({})
    await msg.answer(
        f"📊 <b>Stats</b>\n👤 {total_u} users ({prem_u} premium)\n📣 {camps} campaigns\n🔐 {accs} accounts",
        reply_markup=_back()
    )

# ── Splash Page Media ─────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_splash_media")
async def cb_splash_media(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    doc = await welcome_media_col.find_one({"type": "splash"})
    cur = _media_type_label(doc)
    splash_url = await get_setting("splash_redirect_url", "")
    cap        = await get_setting("splash_caption", "")
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="Set Media",       callback_data="adm_splash_set"),
        InlineKeyboardButton(text="Set Caption",     callback_data="adm_splash_caption"),
    )
    b.row(
        InlineKeyboardButton(text="Set Redirect URL", callback_data="adm_splash_url"),
        InlineKeyboardButton(text="Remove",           callback_data="adm_splash_clear"),
    )
    b.row(InlineKeyboardButton(text="Back to Admin", callback_data="adm_back"),
          InlineKeyboardButton(text="Main Menu",     callback_data="menu_main"))
    txt = (
        "Splash Page (shown after /start)\n\n"
        f"Media: {cur}\n"
        f"Redirect URL: {splash_url or 'None'}\n"
        f"Caption: {cap[:60] if cap else 'None'}"
    )
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data == "adm_splash_set")
async def cb_splash_set(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.update_data(wm_target="splash")
    await state.set_state(AdminStates.splash_media)
    await call.message.answer("Send photo/video for the splash page (with optional caption):")

@router.callback_query(F.data == "adm_splash_caption")
async def cb_splash_caption(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.update_data(wm_target="splash_caption_only")
    await state.set_state(AdminStates.splash_media)
    await call.message.answer("Send the splash page text (HTML supported):")

@router.callback_query(F.data == "adm_splash_url")
async def cb_splash_url(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.update_data(wm_target="splash_url")
    await state.set_state(AdminStates.splash_media)
    await call.message.answer("Send the redirect URL for the splash page Continue button:")

@router.message(AdminStates.splash_media)
async def step_splash_media(msg: types.Message, state: FSMContext):
    data   = await state.get_data()
    target = data.get("wm_target", "splash")

    if target == "splash_caption_only":
        if not msg.text:
            await msg.answer("Please send text."); return
        existing = await welcome_media_col.find_one({"type": "splash"}) or {}
        existing.update({"type": "splash", "caption": msg.text})
        if "media_type" not in existing:
            existing["media_type"] = "text"; existing["file_id"] = None
        await welcome_media_col.replace_one({"type": "splash"}, existing, upsert=True)
        await msg.answer("Splash caption updated!", reply_markup=_back())
        await state.clear(); return

    if target == "splash_url":
        if not msg.text:
            await msg.answer("Please send a URL."); return
        await set_setting("splash_redirect_url", msg.text.strip())
        await msg.answer(f"Redirect URL set: {msg.text.strip()}", reply_markup=_back())
        await state.clear(); return

    # Media
    doc = {"type": "splash", "caption": msg.caption or ""}
    if msg.photo:
        doc.update({"media_type": "photo",    "file_id": msg.photo[-1].file_id})
    elif msg.video:
        doc.update({"media_type": "video",    "file_id": msg.video.file_id})
    elif msg.text:
        doc.update({"media_type": "text",     "file_id": None, "caption": msg.text})
    elif msg.document:
        doc.update({"media_type": "document", "file_id": msg.document.file_id})
    else:
        await msg.answer("Unsupported. Send photo, video, or text."); await state.clear(); return

    await welcome_media_col.replace_one({"type": "splash"}, doc, upsert=True)
    await msg.answer(f"Splash media set! Type: {doc['media_type']}", reply_markup=_back())
    await state.clear()

@router.callback_query(F.data == "adm_splash_clear")
async def cb_splash_clear(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await delete_welcome_media_all_dbs("splash")
    await set_setting("splash_redirect_url", "")
    await call.answer("Splash page cleared.")
    await cb_splash_media(call)

# ── AI Config ─────────────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_ai_config")
async def cb_ai_config(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    api_key = await get_setting("openrouter_api_key", "")
    model   = await get_setting("openrouter_model",   "openai/gpt-3.5-turbo")
    masked  = (api_key[:8] + "****") if len(api_key) > 8 else ("Not set" if not api_key else "Set")
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="Set API Key", callback_data="adm_ai_set_key"),
        InlineKeyboardButton(text="Set Model",   callback_data="adm_ai_set_model"),
    )
    b.row(InlineKeyboardButton(text="Back to Admin", callback_data="adm_back"),
          InlineKeyboardButton(text="Main Menu",     callback_data="menu_main"))
    txt = (
        "AI Config (OpenRouter)\n\n"
        f"API Key: {masked}\n"
        f"Model: {model}\n\n"
        "Popular models:\n"
        "openai/gpt-3.5-turbo\n"
        "openai/gpt-4o\n"
        "anthropic/claude-3-haiku\n"
        "google/gemini-flash-1.5"
    )
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data.startswith("adm_ai_set_"))
async def cb_ai_set(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    key = "openrouter_api_key" if "key" in call.data else "openrouter_model"
    prompt = "Send your OpenRouter API key:" if "key" in call.data else "Send the model name (e.g. openai/gpt-4o):"
    await state.set_state(AdminStates.ai_config_val)
    await state.update_data(ai_config_key=key)
    await call.message.answer(prompt)

@router.message(AdminStates.ai_config_val)
async def step_ai_config(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    await set_setting(data["ai_config_key"], msg.text.strip())
    await msg.answer("AI config updated!", reply_markup=_back("adm_ai_config", "Back to AI Config"))
    await state.clear()

# ── Referral Config ───────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_referral_config")
async def cb_referral_config(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    from database import get_referral_settings
    s = await get_referral_settings()
    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(
            text=("Disable System" if s["enabled"] else "Enable System"),
            callback_data="adm_ref_toggle_system"
        )
    )
    b.row(
        InlineKeyboardButton(text="Points per Referral", callback_data="adm_ref_set_pts"),
        InlineKeyboardButton(text="Redeem Cost (pts)",   callback_data="adm_ref_set_cost"),
    )
    b.row(
        InlineKeyboardButton(text="Redeem Days",         callback_data="adm_ref_set_days"),
        InlineKeyboardButton(
            text=("Disable Redemption" if s["redeem_enabled"] else "Enable Redemption"),
            callback_data="adm_ref_toggle_redeem"
        ),
    )
    b.row(InlineKeyboardButton(text="Back to Admin", callback_data="adm_back"),
          InlineKeyboardButton(text="Main Menu",     callback_data="menu_main"))
    txt = (
        "Referral System Config\n\n"
        f"System: {'Enabled' if s['enabled'] else 'Disabled'}\n"
        f"Points per referral: {s['points_per_ref']}\n"
        f"Redemption: {'Enabled' if s['redeem_enabled'] else 'Disabled'}\n"
        f"Redeem cost: {s['redeem_points']} pts\n"
        f"Redeem days: {s['redeem_days']} days"
    )
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data == "adm_ref_toggle_system")
async def cb_ref_toggle_system(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    cur = await get_setting("referral_enabled", True)
    await set_setting("referral_enabled", not cur)
    await call.answer("Updated!")
    await cb_referral_config(call)

@router.callback_query(F.data == "adm_ref_toggle_redeem")
async def cb_ref_toggle_redeem(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    cur = await get_setting("referral_redeem_enabled", True)
    await set_setting("referral_redeem_enabled", not cur)
    await call.answer("Updated!")
    await cb_referral_config(call)

_REF_KEYS = {
    "adm_ref_set_pts":  ("referral_points_per_ref", "Points awarded per referral (number):"),
    "adm_ref_set_cost": ("referral_redeem_points",  "Points needed to redeem premium (number):"),
    "adm_ref_set_days": ("referral_redeem_days",    "Days of premium given on redemption (number):"),
}

@router.callback_query(F.data.startswith("adm_ref_set_"))
async def cb_ref_set(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    cfg = _REF_KEYS.get(call.data)
    if not cfg: return
    await call.answer()
    await state.set_state(AdminStates.referral_val)
    await state.update_data(ref_key=cfg[0])
    await call.message.answer(cfg[1])

@router.message(AdminStates.referral_val)
async def step_ref_val(msg: types.Message, state: FSMContext):
    try: val = int(msg.text.strip())
    except ValueError: await msg.answer("Enter a number:"); return
    data = await state.get_data()
    await set_setting(data["ref_key"], val)
    await msg.answer("Updated!", reply_markup=_back("adm_referral_config", "Back to Referral Config"))
    await state.clear()

# ── Per-method Payment Maintenance ────────────────────────────────────────────

@router.callback_query(F.data == "adm_pay_maintenance")
async def cb_pay_maintenance(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    methods = ["stars", "upi", "crypto"]
    b = InlineKeyboardBuilder()
    for m in methods:
        state_val = bool(await get_setting(f"payment_maintenance_{m}", False))
        lbl = f"{'Disable' if state_val else 'Enable'} {m.upper()} maintenance"
        b.row(InlineKeyboardButton(text=lbl, callback_data=f"adm_maint_{m}_toggle"))
    b.row(InlineKeyboardButton(text="Back", callback_data="adm_payment"))
    lines = []
    for m in methods:
        state_val = bool(await get_setting(f"payment_maintenance_{m}", False))
        lines.append(f"{m.upper()}: {'Under Maintenance' if state_val else 'Active'}")
    try: await call.message.edit_text("Per-Method Maintenance\n\n" + "\n".join(lines), reply_markup=b.as_markup())
    except Exception: await call.message.answer("Per-Method Maintenance\n\n" + "\n".join(lines), reply_markup=b.as_markup())

@router.callback_query(F.data.startswith("adm_maint_") and F.data.endswith("_toggle"))
async def cb_method_maint_toggle(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    # Extract method from "adm_maint_XXXX_toggle"
    method = call.data.replace("adm_maint_", "").replace("_toggle", "")
    key    = f"payment_maintenance_{method}"
    cur    = bool(await get_setting(key, False))
    await set_setting(key, not cur)
    await call.answer(f"{method.upper()} maintenance {'enabled' if not cur else 'disabled'}")
    await cb_pay_maintenance(call)

# ── DB Status ─────────────────────────────────────────────────────────────────

@router.callback_query(F.data == "adm_db_status")
async def cb_db_status(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    results = await ping_all_dbs()
    lines = [f"🗄️ <b>Database Status</b> ({len(results)} connection(s))\n"]
    for r in results:
        icon = "✅" if r["status"] == "ok" else "❌"
        lines.append(f"{icon} <b>{r['label']}</b>: {r['status']}")
    lines.append("\n<i>Multi-DB: deletes/writes fan out to all connections.</i>")
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"))
    try: await call.message.edit_text("\n".join(lines), reply_markup=b.as_markup())
    except Exception: await call.message.answer("\n".join(lines), reply_markup=b.as_markup())

# ═══════════════════════════════════════════════════════════════════════════════
# ITEM 10 — Ban / Unban Users
# ═══════════════════════════════════════════════════════════════════════════════

@router.callback_query(F.data == "adm_ban_user")
async def cb_ban_user_start(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.ban_uid)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"))
    await call.message.answer(
        "🚫 <b>Ban User</b>\n\nSend the Telegram user ID or @username to ban:",
        reply_markup=b.as_markup()
    )

@router.message(AdminStates.ban_uid)
async def step_ban_uid(msg: types.Message, state: FSMContext):
    if not is_admin(msg.from_user.id): await state.clear(); return
    query = msg.text.strip().lstrip("@")
    try:
        user = await users_col.find_one({"telegram_id": int(query)})
    except ValueError:
        user = await users_col.find_one({"username": query})

    if not user:
        await msg.answer("❌ User not found. Try again or /panel to cancel.")
        await state.clear(); return

    uid = user["telegram_id"]
    if uid in ADMINS:
        await msg.answer("❌ Cannot ban an admin.")
        await state.clear(); return

    await users_col.update_one({"telegram_id": uid}, {"$set": {"is_banned": True}})

    # Try to notify the user
    try:
        await msg.bot.send_message(uid, "🚫 You have been banned from using this bot.")
    except Exception:
        pass

    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"))
    await msg.answer(
        f"✅ <b>User Banned</b>\n\n"
        f"ID: <code>{uid}</code>\n"
        f"Username: @{user.get('username','?')}\n"
        f"Name: {user.get('first_name','?')}",
        reply_markup=b.as_markup()
    )
    await state.clear()


@router.callback_query(F.data == "adm_unban_user")
async def cb_unban_user_start(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.unban_uid)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"))
    await call.message.answer(
        "✅ <b>Unban User</b>\n\nSend the Telegram user ID or @username to unban:",
        reply_markup=b.as_markup()
    )

@router.message(AdminStates.unban_uid)
async def step_unban_uid(msg: types.Message, state: FSMContext):
    if not is_admin(msg.from_user.id): await state.clear(); return
    query = msg.text.strip().lstrip("@")
    try:
        user = await users_col.find_one({"telegram_id": int(query)})
    except ValueError:
        user = await users_col.find_one({"username": query})

    if not user:
        await msg.answer("❌ User not found.")
        await state.clear(); return

    uid = user["telegram_id"]
    await users_col.update_one({"telegram_id": uid}, {"$set": {"is_banned": False}})

    try:
        await msg.bot.send_message(uid, "✅ You have been unbanned. You can use the bot again.")
    except Exception:
        pass

    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"))
    await msg.answer(
        f"✅ <b>User Unbanned</b>\n\n"
        f"ID: <code>{uid}</code>\n"
        f"Username: @{user.get('username','?')}",
        reply_markup=b.as_markup()
    )
    await state.clear()


# ═══════════════════════════════════════════════════════════════════════════════
# ITEM 3 — Pre-Dashboard (Splash) Full Config Panel
# Configure: media, caption, Dashboard button, Updates, Support,
#            How to Use, owner/powered-by link, 2 extra links
# ═══════════════════════════════════════════════════════════════════════════════

@router.callback_query(F.data == "adm_predash_config")
async def cb_predash_config(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()

    doc        = await welcome_media_col.find_one({"type": "splash"})
    cur_media  = _media_type_label(doc)
    cap        = await get_setting("splash_caption", "")
    updates    = await get_setting("splash_updates_url", "")
    support    = await get_setting("splash_support_url", "")
    howto      = await get_setting("splash_howto_url", "")
    owner_url  = await get_setting("splash_owner_url", "")
    owner_lbl  = await get_setting("splash_owner_label", "")
    extra1_url = await get_setting("splash_extra1_url", "")
    extra1_lbl = await get_setting("splash_extra1_label", "")
    extra2_url = await get_setting("splash_extra2_url", "")
    extra2_lbl = await get_setting("splash_extra2_label", "")

    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="🖼️ Set Media",       callback_data="adm_predash_media"),
        InlineKeyboardButton(text="✏️ Set Caption",     callback_data="adm_predash_caption"),
    )
    b.row(
        InlineKeyboardButton(text="📢 Updates URL",     callback_data="adm_predash_updates"),
        InlineKeyboardButton(text="🆘 Support URL",     callback_data="adm_predash_support"),
    )
    b.row(
        InlineKeyboardButton(text="📖 How to Use URL",  callback_data="adm_predash_howto"),
        InlineKeyboardButton(text="⚡ Owner/Powered By", callback_data="adm_predash_owner"),
    )
    b.row(
        InlineKeyboardButton(text="🔗 Extra Link 1",    callback_data="adm_predash_extra1"),
        InlineKeyboardButton(text="🔗 Extra Link 2",    callback_data="adm_predash_extra2"),
    )
    b.row(InlineKeyboardButton(text="🗑️ Clear All",     callback_data="adm_predash_clear"))
    b.row(
        InlineKeyboardButton(text="🔙 Admin Panel",     callback_data="adm_back"),
        InlineKeyboardButton(text="🏠 Main Menu",        callback_data="menu_main"),
    )

    def _sh(v, n=30): return (v[:n] + "…") if v and len(v) > n else (v or "❌ not set")

    txt = (
        "🖼️ <b>Pre-Dashboard Page Config</b>\n"
        "<i>Shown to users right after /start</i>\n\n"
        f"Media: <b>{cur_media}</b>\n"
        f"Caption: {_sh(cap, 50)}\n\n"
        f"📢 Updates URL: {_sh(updates)}\n"
        f"🆘 Support URL: {_sh(support)}\n"
        f"📖 How to Use: {_sh(howto)}\n"
        f"⚡ Owner label: {_sh(owner_lbl)} | URL: {_sh(owner_url)}\n"
        f"🔗 Extra 1: {_sh(extra1_lbl)} → {_sh(extra1_url)}\n"
        f"🔗 Extra 2: {_sh(extra2_lbl)} → {_sh(extra2_url)}"
    )
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())


_PREDASH_LINK_KEYS = {
    "adm_predash_updates":  ("splash_updates_url",   None,                 "📢 Send the Updates channel URL (e.g. https://t.me/mychan):"),
    "adm_predash_support":  ("splash_support_url",   None,                 "🆘 Send the Support URL (e.g. https://t.me/mysupport):"),
    "adm_predash_howto":    ("splash_howto_url",      None,                "📖 Send the How-to-Use URL:"),
    "adm_predash_owner":    ("splash_owner_url",      "splash_owner_label","⚡ Send owner URL then label on next line (or just URL):\nExample:\nhttps://t.me/owner\nMy Name"),
    "adm_predash_extra1":   ("splash_extra1_url",     "splash_extra1_label","🔗 Send Extra Link 1 — URL then label on next line:\nhttps://example.com\nButton Text"),
    "adm_predash_extra2":   ("splash_extra2_url",     "splash_extra2_label","🔗 Send Extra Link 2 — URL then label on next line:\nhttps://example.com\nButton Text"),
}

@router.callback_query(F.data.in_({
    "adm_predash_updates", "adm_predash_support", "adm_predash_howto",
    "adm_predash_owner", "adm_predash_extra1", "adm_predash_extra2",
}))
async def cb_predash_link_set(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    cfg = _PREDASH_LINK_KEYS[call.data]
    await state.set_state(AdminStates.splash_link_val)
    await state.update_data(predash_url_key=cfg[0], predash_label_key=cfg[1])
    await call.message.answer(cfg[2])

@router.message(AdminStates.splash_link_val)
async def step_predash_link(msg: types.Message, state: FSMContext):
    data      = await state.get_data()
    url_key   = data.get("predash_url_key")
    label_key = data.get("predash_label_key")
    lines = [l.strip() for l in msg.text.strip().splitlines() if l.strip()]
    url   = lines[0] if lines else ""
    label = lines[1] if len(lines) > 1 else ""

    await set_setting(url_key, url)
    if label_key:
        await set_setting(label_key, label)

    await msg.answer(
        f"✅ Saved!\nURL: <code>{url}</code>" + (f"\nLabel: {label}" if label else ""),
        reply_markup=_back("adm_predash_config", "🔙 Pre-Dashboard Config")
    )
    await state.clear()


@router.callback_query(F.data == "adm_predash_caption")
async def cb_predash_caption(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.predash_media)
    await state.update_data(predash_target="caption_only")
    await call.message.answer(
        "✏️ <b>Set Pre-Dashboard Caption</b>\n\n"
        "Send the text to show on the pre-dashboard page.\n"
        "HTML supported: <b>bold</b>, <i>italic</i>, <code>code</code>"
    )

@router.callback_query(F.data == "adm_predash_media")
async def cb_predash_media_set(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.predash_media)
    await state.update_data(predash_target="media")
    await call.message.answer(
        "🖼️ <b>Set Pre-Dashboard Media</b>\n\n"
        "Send a <b>photo</b> or <b>video</b> with optional caption.\n"
        "This is shown right after /start."
    )

@router.message(AdminStates.predash_media)
async def step_predash_media(msg: types.Message, state: FSMContext):
    data   = await state.get_data()
    target = data.get("predash_target", "media")

    if target == "caption_only":
        if not msg.text:
            await msg.answer("⚠️ Please send text."); return
        existing = await welcome_media_col.find_one({"type": "splash"}) or {}
        existing.update({"type": "splash", "caption": msg.text})
        if "media_type" not in existing:
            existing["media_type"] = "text"; existing["file_id"] = None
        await welcome_media_col.replace_one({"type": "splash"}, existing, upsert=True)
        await set_setting("splash_caption", msg.text)
        await msg.answer("✅ Pre-dashboard caption updated!", reply_markup=_back("adm_predash_config", "🔙 Pre-Dashboard"))
        await state.clear(); return

    # Media
    doc = {"type": "splash", "caption": msg.caption or ""}
    if msg.photo:
        doc.update({"media_type": "photo", "file_id": msg.photo[-1].file_id})
    elif msg.video:
        doc.update({"media_type": "video", "file_id": msg.video.file_id})
    elif msg.text:
        doc.update({"media_type": "text",  "file_id": None, "caption": msg.text})
    elif msg.document:
        doc.update({"media_type": "document", "file_id": msg.document.file_id})
    else:
        await msg.answer("⚠️ Send photo, video, or text."); await state.clear(); return

    await welcome_media_col.replace_one({"type": "splash"}, doc, upsert=True)
    if doc.get("caption"):
        await set_setting("splash_caption", doc["caption"])
    await msg.answer(
        f"✅ Pre-dashboard media set! Type: <b>{doc['media_type']}</b>",
        reply_markup=_back("adm_predash_config", "🔙 Pre-Dashboard")
    )
    await state.clear()

@router.callback_query(F.data == "adm_predash_clear")
async def cb_predash_clear(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await delete_welcome_media_all_dbs("splash")
    for key in [
        "splash_caption", "splash_updates_url", "splash_support_url",
        "splash_howto_url", "splash_owner_url", "splash_owner_label",
        "splash_extra1_url", "splash_extra1_label",
        "splash_extra2_url", "splash_extra2_label",
    ]:
        await set_setting(key, "")
    await call.answer("✅ Pre-dashboard cleared.")
    await cb_predash_config(call)


# ═══════════════════════════════════════════════════════════════════════════════
# ITEM 9 — Payment: separate per-method maintenance + auto-pay settings
# ═══════════════════════════════════════════════════════════════════════════════

@router.callback_query(F.data == "adm_payment")
async def cb_payment(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    crypto = await get_setting("crypto_address", "Not set")
    upi    = await get_setting("upi_id", "Not set")
    stars  = await get_setting("stars_price", 500)
    days   = await get_setting("premium_days", 30)

    stars_maint  = bool(await get_setting("payment_maintenance_stars",  False))
    upi_maint    = bool(await get_setting("payment_maintenance_upi",    False))
    crypto_maint = bool(await get_setting("payment_maintenance_crypto", False))
    manual_maint = bool(await get_setting("payment_maintenance_manual", False))

    upi_auto    = bool(await get_setting("upi_auto_activate",    False))
    crypto_auto = bool(await get_setting("crypto_auto_activate", False))

    def _m(v): return "🔴 OFF" if v else "🟢 ON"
    def _a(v): return "✅ Auto" if v else "❌ Manual"

    b = InlineKeyboardBuilder()
    b.row(
        InlineKeyboardButton(text="🪙 Set Crypto Address", callback_data="adm_pay_crypto"),
        InlineKeyboardButton(text="📱 Set UPI ID",         callback_data="adm_pay_upi"),
    )
    b.row(
        InlineKeyboardButton(text="⭐ Stars Price",    callback_data="adm_pay_stars"),
        InlineKeyboardButton(text="📅 Premium Days",   callback_data="adm_pay_days"),
    )
    b.row(InlineKeyboardButton(text="💎 Manage Plans", callback_data="adm_plans"))
    # Per-method ON/OFF toggles — each independent
    b.row(
        InlineKeyboardButton(text=f"⭐ Stars: {_m(stars_maint)}",   callback_data="adm_maint_stars_toggle"),
        InlineKeyboardButton(text=f"📱 UPI: {_m(upi_maint)}",       callback_data="adm_maint_upi_toggle"),
    )
    b.row(
        InlineKeyboardButton(text=f"🪙 Crypto: {_m(crypto_maint)}", callback_data="adm_maint_crypto_toggle"),
        InlineKeyboardButton(text=f"💰 Manual: {_m(manual_maint)}", callback_data="adm_maint_manual_toggle"),
    )
    # Auto-activation toggles
    b.row(
        InlineKeyboardButton(text=f"📱 UPI Auto: {_a(upi_auto)}",       callback_data="adm_pay_upi_auto_toggle"),
        InlineKeyboardButton(text=f"🪙 Crypto Auto: {_a(crypto_auto)}", callback_data="adm_pay_crypto_auto_toggle"),
    )
    b.row(
        InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
        InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"),
    )

    txt = (
        f"💰 <b>Payment Configuration</b>\n\n"
        f"🪙 Crypto: <code>{crypto}</code>\n"
        f"📱 UPI: <code>{upi}</code>\n"
        f"⭐ Stars Price: <code>{stars}</code>\n"
        f"📅 Premium Days: <code>{days}</code>\n\n"
        f"<b>Method Status (🟢 ON / 🔴 OFF):</b>\n"
        f"⭐ Stars: {_m(stars_maint)} | 📱 UPI: {_m(upi_maint)}\n"
        f"🪙 Crypto: {_m(crypto_maint)} | 💰 Manual: {_m(manual_maint)}\n\n"
        f"<b>Auto-Activate on payment:</b>\n"
        f"📱 UPI: {_a(upi_auto)} | 🪙 Crypto: {_a(crypto_auto)}"
    )
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())


@router.callback_query(F.data == "adm_pay_upi_auto_toggle")
async def cb_upi_auto_toggle(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    cur = bool(await get_setting("upi_auto_activate", False))
    await set_setting("upi_auto_activate", not cur)
    await call.answer(f"UPI Auto-Activate {'enabled' if not cur else 'disabled'}")
    await cb_payment(call)

@router.callback_query(F.data == "adm_pay_crypto_auto_toggle")
async def cb_crypto_auto_toggle(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    cur = bool(await get_setting("crypto_auto_activate", False))
    await set_setting("crypto_auto_activate", not cur)
    await call.answer(f"Crypto Auto-Activate {'enabled' if not cur else 'disabled'}")
    await cb_payment(call)



_PAY_KEYS = {
    "adm_pay_crypto": ("crypto_address", "🪙 New crypto wallet address:"),
    "adm_pay_upi":    ("upi_id",         "📱 New UPI ID (e.g. name@bank):"),
    "adm_pay_stars":  ("stars_price",    "⭐ New Stars price (number):"),
    "adm_pay_days":   ("premium_days",   "📅 New premium duration in days (number):"),
}

@router.callback_query(F.data.startswith("adm_pay_"))
async def cb_pay_config(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    # Skip the toggle callbacks — handled separately
    if call.data in ("adm_pay_upi_auto_toggle", "adm_pay_crypto_auto_toggle"):
        return
    cfg = _PAY_KEYS.get(call.data)
    if not cfg: return
    await call.answer()
    await state.set_state(AdminStates.pay_val)
    await state.update_data(pay_key=cfg[0], pay_numeric=call.data in ("adm_pay_stars", "adm_pay_days"))
    await call.message.answer(cfg[1])

@router.message(AdminStates.pay_val)
async def step_pay_val(msg: types.Message, state: FSMContext):
    data = await state.get_data()
    val  = msg.text.strip()
    if data.get("pay_numeric"):
        try: val = int(val)
        except ValueError: await msg.answer("❌ Must be a number:"); return
    await set_setting(data["pay_key"], val)
    await msg.answer(
        f"✅ Updated <b>{data['pay_key']}</b> = <code>{val}</code>",
        reply_markup=_back("adm_payment", "🔙 Payment Config")
    )
    await state.clear()


# ── Item 2: Free Tier Config ──────────────────────────────────────────────────

@router.callback_query(F.data == "adm_free_tier")
async def cb_free_tier(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    from database import get_free_tier_settings
    s = await get_free_tier_settings()
    enabled = s["enabled"]
    mins    = s["monthly_minutes"]
    hours   = mins // 60; rem_min = mins % 60
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(
        text=f"{'🔴 Disable' if enabled else '🟢 Enable'} Free Tier",
        callback_data="adm_free_tier_toggle"
    ))
    b.row(InlineKeyboardButton(text="⏱️ Set Monthly Minutes", callback_data="adm_free_tier_set_mins"))
    b.row(InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
          InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"))
    txt = (
        f"⏱️ <b>Free Tier Configuration</b>\n\n"
        f"Status: {'🟢 Enabled' if enabled else '🔴 Disabled'}\n"
        f"Monthly limit: <b>{mins} min</b> ({hours}h {rem_min}m)\n\n"
        f"When enabled, free users get this many minutes of campaign runtime per month.\n"
        f"When limit is reached, campaigns auto-stop until next month.\n"
        f"Disable to give free users unlimited time."
    )
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data == "adm_free_tier_toggle")
async def cb_free_tier_toggle(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    cur = bool(await get_setting("free_tier_enabled", True))
    await set_setting("free_tier_enabled", not cur)
    await call.answer(f"Free tier {'disabled' if cur else 'enabled'}")
    await cb_free_tier(call)

@router.callback_query(F.data == "adm_free_tier_set_mins")
async def cb_free_tier_set_mins(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.free_tier_val)
    await call.message.answer(
        "⏱️ Enter monthly free minutes (e.g. 300 = 5 hours):"
    )

@router.message(AdminStates.free_tier_val)
async def step_free_tier_val(msg: types.Message, state: FSMContext):
    if not is_admin(msg.from_user.id): await state.clear(); return
    try:
        mins = int(msg.text.strip())
        if mins < 1: raise ValueError
    except ValueError:
        await msg.answer("❌ Enter a positive number:"); return
    await set_setting("free_tier_monthly_minutes", mins)
    await msg.answer(
        f"✅ Monthly free limit set to <b>{mins} min</b> ({mins//60}h {mins%60}m)",
        reply_markup=_back("adm_free_tier", "🔙 Free Tier")
    )
    await state.clear()


# ── Item 12: Reseller Management ──────────────────────────────────────────────

@router.callback_query(F.data == "adm_resellers")
async def cb_adm_resellers(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    from database import resellers_col
    resellers = await resellers_col.find({}).to_list(50)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="➕ Add Reseller",    callback_data="adm_reseller_add"))
    for r in resellers:
        uid  = r["uid"]
        comm = r.get("commission_pct", 0)
        disc = r.get("discount_pct", 0)
        b.row(
            InlineKeyboardButton(text=f"✏️ {uid} ({comm}%c/{disc}%d)", callback_data=f"adm_reseller_edit:{uid}"),
            InlineKeyboardButton(text="🗑️ Remove",                     callback_data=f"adm_reseller_del:{uid}"),
        )
    b.row(InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
          InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"))

    # Default commission/discount
    default_comm = await get_setting("reseller_default_commission_pct", 10)
    default_disc = await get_setting("reseller_default_discount_pct",   5)
    txt = (
        f"🤝 <b>Reseller Management</b>\n\n"
        f"Default commission: <b>{default_comm}%</b>\n"
        f"Default discount to users: <b>{default_disc}%</b>\n\n"
        f"Resellers: <b>{len(resellers)}</b>"
    )
    try: await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup())

@router.callback_query(F.data == "adm_reseller_add")
async def cb_reseller_add(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.reseller_add_uid)
    await call.message.answer(
        "➕ <b>Add Reseller</b>\n\n"
        "Send the user's Telegram ID:\n"
        "<i>Optional: add comma-separated commission% and discount% after ID</i>\n"
        "Example: <code>123456789</code>\n"
        "Or: <code>123456789, 15, 8</code> (15% commission, 8% discount)"
    )

@router.message(AdminStates.reseller_add_uid)
async def step_reseller_add(msg: types.Message, state: FSMContext):
    if not is_admin(msg.from_user.id): await state.clear(); return
    parts = [p.strip() for p in msg.text.strip().split(",")]
    try:
        uid = int(parts[0])
    except ValueError:
        await msg.answer("❌ Invalid user ID."); return

    default_comm = await get_setting("reseller_default_commission_pct", 10)
    default_disc = await get_setting("reseller_default_discount_pct",   5)
    comm = int(parts[1]) if len(parts) > 1 else default_comm
    disc = int(parts[2]) if len(parts) > 2 else default_disc

    from database import resellers_col
    await resellers_col.update_one(
        {"uid": uid},
        {"$set": {
            "uid":            uid,
            "commission_pct": comm,
            "discount_pct":   disc,
            "earnings_inr":   0.0,
            "earnings_stars": 0,
            "earnings_crypto":0.0,
        }},
        upsert=True
    )
    # Try to notify the user
    try:
        await msg.bot.send_message(
            uid,
            f"🎉 <b>You are now a Reseller!</b>\n\n"
            f"Your promo code: <code>{uid}</code>\n"
            f"Commission: <b>{comm}%</b>\n"
            f"User discount: <b>{disc}%</b>\n\n"
            f"Share your promo code with users — you earn commission on every sale!"
        )
    except Exception:
        pass
    await msg.answer(
        f"✅ Added reseller <code>{uid}</code> (comm {comm}%, disc {disc}%)",
        reply_markup=_back("adm_resellers", "🔙 Resellers")
    )
    await state.clear()

@router.callback_query(F.data.startswith("adm_reseller_del:"))
async def cb_reseller_del(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    uid = int(call.data.split(":")[1])
    from database import resellers_col
    await resellers_col.delete_one({"uid": uid})
    await call.answer(f"✅ Removed reseller {uid}")
    await cb_adm_resellers(call)

@router.callback_query(F.data.startswith("adm_reseller_edit:"))
async def cb_reseller_edit(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    uid = int(call.data.split(":")[1])
    await state.set_state(AdminStates.reseller_edit)
    await state.update_data(editing_reseller_uid=uid)
    from database import resellers_col
    r = await resellers_col.find_one({"uid": uid})
    await call.message.answer(
        f"✏️ <b>Edit Reseller {uid}</b>\n\n"
        f"Current: commission {r.get('commission_pct',0)}%, discount {r.get('discount_pct',0)}%\n\n"
        f"Send new values: <code>commission_pct, discount_pct</code>\n"
        f"Example: <code>20, 10</code>"
    )

@router.message(AdminStates.reseller_edit)
async def step_reseller_edit(msg: types.Message, state: FSMContext):
    if not is_admin(msg.from_user.id): await state.clear(); return
    data = await state.get_data()
    uid  = data.get("editing_reseller_uid")
    parts = [p.strip() for p in msg.text.strip().split(",")]
    try:
        comm = int(parts[0])
        disc = int(parts[1]) if len(parts) > 1 else None
    except ValueError:
        await msg.answer("❌ Enter numbers."); return
    update = {"commission_pct": comm}
    if disc is not None:
        update["discount_pct"] = disc
    from database import resellers_col
    await resellers_col.update_one({"uid": uid}, {"$set": update})
    await msg.answer(
        f"✅ Updated reseller <code>{uid}</code>",
        reply_markup=_back("adm_resellers", "🔙 Resellers")
    )
    await state.clear()


# ── Item 12: Default reseller commission/discount settings ────────────────────

@router.callback_query(F.data == "adm_reseller_defaults")
async def cb_reseller_defaults(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.reseller_edit)
    await state.update_data(editing_reseller_uid=None)
    await call.message.answer(
        "Set default commission and discount for new resellers:\n"
        "Example: <code>10, 5</code> (10% commission, 5% user discount)"
    )





# ═══════════════════════════════════════════════════════════════
# BULK JOIN CHANNEL / GROUP
# ═══════════════════════════════════════════════════════════════

@router.callback_query(F.data == "adm_bulk_join")
async def cb_adm_bulk_join(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.bulk_join_link)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="❌ Cancel", callback_data="adm_back"))
    txt = (
        "📥 <b>Bulk Join Channel / Group</b>\n\n"
        "Send the channel/group link or @username:\n"
        "Examples:\n"
        "  <code>https://t.me/mychannel</code>\n"
        "  <code>https://t.me/+AbCdEfGhIjK</code>  (private invite)\n"
        "  <code>@mychannel</code>\n\n"
        "<i>All accounts will join with a 1-minute gap between each.\nOptional: add the gap in seconds after the link, e.g. <code>@mychannel 20</code>.</i>"
    )
    try:
        await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception:
        await call.message.answer(txt, reply_markup=b.as_markup())


# ── background runner shared by Bulk Join / Bulk Start ───────────────────────
# The whole job runs as a background task: the admin gets an instant answer, the progress message
# is edited live, a Stop button ends it, and any crash is reported instead of dying silently.

_BULK_JOBS: dict[int, dict] = {}          # admin id -> {"cancel": bool, "task": asyncio.Task}
BULK_DEFAULT_DELAY = 60                   # seconds between two accounts


def _bulk_stop_kb():
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🛑 Stop", callback_data="adm_bulk_stop"))
    return b.as_markup()


def _split_delay(text: str) -> tuple[str, int]:
    """'@chan 20' -> ('@chan', 20); optional trailing number = seconds between accounts."""
    parts = (text or "").strip().split()
    if len(parts) >= 2 and parts[-1].isdigit() and len(parts[-1]) <= 3:
        return " ".join(parts[:-1]), max(5, min(600, int(parts[-1])))
    return (text or "").strip(), BULK_DEFAULT_DELAY


@router.callback_query(F.data == "adm_bulk_stop")
async def cb_bulk_stop(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    job = _BULK_JOBS.get(call.from_user.id)
    if job and not job["task"].done():
        job["cancel"] = True
        await call.answer("🛑 Stopping after the current account…", show_alert=True)
    else:
        await call.answer("No bulk job is running.", show_alert=True)


async def _bulk_run(progress_msg, admin_id: int, *, icon: str, name: str, display: str,
                    accounts: list, delay: int, worker, buckets: list):
    """
    worker(client, label) -> (bucket_key, detail)   (may raise)
    buckets: [(key, title, icon), ...] in report order.
    """
    job = _BULK_JOBS.get(admin_id) or {"cancel": False}
    total = len(accounts)
    results = {k: [] for k, _, _ in buckets}
    results.setdefault("failed", [])
    stopped = False

    async def _edit(text, kb=True):
        try:
            await progress_msg.edit_text(text, reply_markup=_bulk_stop_kb() if kb else None)
        except Exception:
            pass

    def _counts():
        return "\n".join(f"{ic} {ti}: {len(results[k])}" for k, ti, ic in buckets)

    try:
        # imports are INSIDE the try on purpose: a failing import is reported to the admin
        # (final report + crash line) instead of killing the background task without a word
        from telethon.errors import FloodWaitError
        from database import set_account_active
        from utils.tg_connect import make_client

        async def _set_active(acc, phone, active, why=None):
            try:
                if acc.get("owner_id") is not None and phone != "unknown":
                    if why is None:
                        await set_account_active(acc["owner_id"], phone, active)
                    else:
                        await set_account_active(acc["owner_id"], phone, active, why)
            except Exception as e:
                logger.warning(f"[{name}] could not update account flag for {phone}: {e}")

        for i, acc in enumerate(accounts, 1):
            if job["cancel"]:
                stopped = True
                break
            phone = acc.get("phone", "unknown")
            uname = acc.get("username", "")
            label = f"@{uname}" if uname and uname != "unknown" else phone
            bar = "▓" * i + "░" * (total - i) if total <= 30 else ""
            prog = (f"{icon} <b>{name} - progress</b>\nTarget: <b>{display}</b>\n\n"
                    f"{'[' + bar + '] ' if bar else ''}{int(i / total * 100)}%\n"
                    f"Account {i}/{total}: <code>{label}</code>\n\n{_counts()}")
            await _edit(prog)

            session = acc.get("session_string")
            if not session:
                results["failed"].append(f"{label} (no session stored)")
            else:
                phase = "connect"
                client = None
                try:
                    client = make_client(session)           # repoints sessions that carry the old pinned DC IP
                    await asyncio.wait_for(client.connect(), timeout=30)
                    phase = "auth"
                    if not await asyncio.wait_for(client.is_user_authorized(), timeout=30):
                        results["failed"].append(f"{label} (session expired)")
                        await _set_active(acc, phone, False, "session expired")
                    else:
                        if acc.get("active") is False and not acc.get("frozen"):
                            await _set_active(acc, phone, True)   # it works -> heal stale flag
                        phase = "work"
                        key, detail = await asyncio.wait_for(worker(client, label), timeout=120)
                        results.setdefault(key, []).append(f"{label} ({detail})" if detail else label)
                except FloodWaitError as e:
                    results["failed"].append(f"{label} (flood wait {e.seconds}s)")
                except asyncio.TimeoutError:
                    why = "cannot reach Telegram" if phase == "connect" else "Telegram did not answer"
                    results["failed"].append(f"{label} ({why} - timeout)")
                except Exception as e:
                    logger.warning(f"[{name}] {label}: {e.__class__.__name__}: {e}")
                    results["failed"].append(f"{label} ({_short_err(e) or e.__class__.__name__})")
                finally:
                    try:
                        if client is not None:
                            await client.disconnect()
                    except Exception:
                        pass

            if i < total and not job["cancel"]:
                left = delay
                while left > 0 and not job["cancel"]:
                    await _edit(prog + f"\n\n⏱️ Next account in <b>{left}s</b>…")
                    step = min(15, left)
                    await asyncio.sleep(step)
                    left -= step
    except Exception as e:
        logger.error(f"[{name}] crashed: {e}", exc_info=True)
        try:
            await progress_msg.answer(f"❌ <b>{name} crashed:</b> <code>{html.escape(_short_err(e) or e.__class__.__name__)}</code>\nResults so far are below.")
        except Exception:
            pass
    finally:
        done = sum(len(v) for v in results.values())
        title = f"{icon} <b>{name} {'stopped' if stopped else 'complete'}!</b>"
        report = _build_report(title=title, display=display, total=max(done, 1) if stopped else total,
                               rows=[(ti, ic, results[k]) for k, ti, ic in buckets])
        try:
            await progress_msg.edit_text(report, reply_markup=_back())
        except Exception:
            try: await progress_msg.answer(report, reply_markup=_back())
            except Exception: pass
        _BULK_JOBS.pop(admin_id, None)


async def _load_bulk_accounts() -> list:
    """Every stored account (bulk jobs act on all of them); bounded so a slow database cannot hang the step."""
    return await asyncio.wait_for(accounts_col.find({}).to_list(2000), timeout=25)


async def _bulk_input_failed(msg: types.Message, state: FSMContext, name: str, e: Exception):
    """Whatever goes wrong while handling the admin's input, the admin is TOLD (never a silent no-response)."""
    logger.error(f"[{name}] input step failed: {e.__class__.__name__}: {e}", exc_info=True)
    try: await state.clear()
    except Exception: pass
    try:
        await msg.answer(
            f"❌ <b>{name} failed:</b> <code>{html.escape(_short_err(e) or e.__class__.__name__)}</code>\n\n"
            "Open the Admin Panel and try again.", reply_markup=_back())
    except Exception:
        pass


async def _bulk_launch(msg: types.Message, **kw):
    """Create the progress message and start the background job."""
    admin_id = msg.from_user.id
    old = _BULK_JOBS.get(admin_id)
    old_task = old.get("task") if old else None
    if old_task is not None and not old_task.done():
        await msg.answer("⏳ A bulk job is already running - press 🛑 Stop on its progress message first.")
        return
    progress = await msg.answer(
        f"{kw['icon']} <b>{kw['name']} started</b>\n\nTarget: <b>{kw['display']}</b>\n"
        f"Accounts: <b>{len(kw['accounts'])}</b>\nGap between accounts: <b>{kw['delay']}s</b>\n\n"
        f"⏳ Running in the background - this message updates live.",
        reply_markup=_bulk_stop_kb())
    job = {"cancel": False}
    _BULK_JOBS[admin_id] = job
    job["task"] = asyncio.create_task(_bulk_run(progress, admin_id, **kw))


@router.message(AdminStates.bulk_join_link)
async def step_bulk_join_link(msg: types.Message, state: FSMContext):
    try:
        await _bulk_join_input(msg, state)
    except Exception as e:
        await _bulk_input_failed(msg, state, "Bulk Join", e)


async def _bulk_join_input(msg: types.Message, state: FSMContext):
    if not is_admin(msg.from_user.id): await state.clear(); return
    link, delay = _split_delay(msg.text or msg.caption or "")

    # Multi-format parsing (@user, t.me/user, t.me/+HASH, joinchat/HASH, tg://join?invite=HASH ...)
    from utils.link_parser import parse_group_ref
    ref = parse_group_ref(link)
    if not ref.joinable:
        await msg.answer(
            "❌ Invalid link. Send a @username, a t.me link or a private invite link (or press Cancel).")
        return                                  # state kept: the admin can simply send the link again
    await state.clear()
    is_private = ref.kind == "invite"
    display    = f"private link (+{ref.value[:8]}...)" if is_private else f"@{ref.value}"

    accounts = await _load_bulk_accounts()
    if not accounts:
        await msg.answer("❌ No accounts found in the database.", reply_markup=_back())
        return

    async def worker(client, label):
        from services.join_service import join_one
        status, detail = await join_one(client, ref)
        if status == "joined":    return "joined", ""
        if status == "requested": return "joined", "join request sent"
        if status == "already":   return "already", ""
        return "failed", detail

    await _bulk_launch(
        msg, icon="📥", name="Bulk Join", display=display, accounts=accounts, delay=delay, worker=worker,
        buckets=[("joined", "Joined", "✅"), ("already", "Already", "⚠️"), ("failed", "Failed", "❌")])


# ═══════════════════════════════════════════════════════════════
# BULK START BOT
# ═══════════════════════════════════════════════════════════════

@router.callback_query(F.data == "adm_bulk_start")
async def cb_adm_bulk_start(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.bulk_start_link)
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="❌ Cancel", callback_data="adm_back"))
    txt = (
        "🤖 <b>Bulk Start Bot</b>\n\n"
        "Send the bot link:\n"
        "Examples:\n"
        "  <code>https://t.me/mybot</code>\n"
        "  <code>https://t.me/mybot?start=ref123</code>\n"
        "  <code>@mybot</code>\n\n"
        "<i>All accounts will send /start with a 1-minute gap between each.\nOptional: add the gap in seconds after the link, e.g. <code>@mybot 20</code>.</i>"
    )
    try:
        await call.message.edit_text(txt, reply_markup=b.as_markup())
    except Exception:
        await call.message.answer(txt, reply_markup=b.as_markup())


@router.message(AdminStates.bulk_start_link)
async def step_bulk_start_link(msg: types.Message, state: FSMContext):
    try:
        await _bulk_start_input(msg, state)
    except Exception as e:
        await _bulk_input_failed(msg, state, "Bulk Start", e)


async def _bulk_start_input(msg: types.Message, state: FSMContext):
    if not is_admin(msg.from_user.id): await state.clear(); return
    link, delay = _split_delay(msg.text or msg.caption or "")

    m = re.search(r't\.me/([A-Za-z0-9_]+)(?:\?start=([A-Za-z0-9_\-]+))?', link)
    if m:
        bot_username, start_param = m.group(1), m.group(2)
    else:
        m2 = re.search(r'@([A-Za-z0-9_]+)', link)
        if not m2:
            await msg.answer("❌ Invalid bot link. Send a t.me link or @username (or press Cancel).")
            return                              # state kept: send the link again
        bot_username, start_param = m2.group(1), None
    await state.clear()

    display = f"@{bot_username}" + (f"?start={start_param}" if start_param else "")
    accounts = await _load_bulk_accounts()
    if not accounts:
        await msg.answer("❌ No accounts found.", reply_markup=_back())
        return

    async def worker(client, label):
        from telethon.tl.functions.messages import StartBotRequest
        from telethon.tl.functions.contacts import ResolveUsernameRequest
        try:
            bot_entity = await client.get_entity(bot_username)
        except Exception:
            res = await client(ResolveUsernameRequest(bot_username))      # unseen bots must be resolved explicitly
            bot_entity = res.users[0] if res.users else None
        if bot_entity is None:
            return "failed", "bot not found"
        if not getattr(bot_entity, "bot", False):
            return "failed", "not a bot"
        if start_param:
            await client(StartBotRequest(bot=bot_entity, peer=bot_entity, start_param=start_param))
        else:
            await client.send_message(bot_entity, "/start")
        return "started", ""

    await _bulk_launch(
        msg, icon="🤖", name="Bulk Start", display=display, accounts=accounts, delay=delay, worker=worker,
        buckets=[("started", "Started", "✅"), ("failed", "Failed", "❌")])


# ── Shared helpers ────────────────────────────────────────────

def _build_report(title: str, display: str, total: int, rows: list) -> str:
    """Build a final report string from result rows."""
    lines = [title, f"Target: <b>{display}</b>", ""]
    for label, icon, items in rows:
        lines.append(f"{icon} <b>{label}:</b> {len(items)}/{total}")
    lines.append("")
    for label, icon, items in rows:
        if items:
            sample = items[:10]
            lines.append(f"{icon} <b>{label} accounts:</b>")
            lines.extend(f"  • {a}" for a in sample)
            if len(items) > 10:
                lines.append(f"  … and {len(items)-10} more")
            lines.append("")
    return "\n".join(lines)


def _short_err(e: Exception) -> str:
    """Short human-readable error for Telethon errors."""
    s = str(e)
    for pat, lbl in [
        ("INVITE_HASH_EXPIRED",   "invite expired"),
        ("INVITE_HASH_INVALID",   "invalid invite"),
        ("CHANNELS_TOO_MUCH",     "too many channels"),
        ("USER_BANNED_IN_CHANNEL","user banned"),
        ("CHANNEL_PRIVATE",       "channel private"),
        ("USERNAME_INVALID",      "invalid username"),
        ("USERNAME_NOT_OCCUPIED", "username not found"),
        ("BOT_METHOD_INVALID",    "not a bot"),
        ("BOT_INVALID",           "not a bot"),
        ("UserDeactivatedBan",    "account banned"),
        ("AUTH_KEY_UNREGISTERED", "session expired"),
        ("SESSION_REVOKED",       "session revoked"),
    ]:
        if pat in s: return lbl
    return s[:40].strip()


def register_admin_handlers(dp):
    dp.include_router(router)


# ── Item 15: Help guide display (user-facing) ──────────────────────────────────

@router.callback_query(F.data == "menu_help")
async def cb_menu_help(call: types.CallbackQuery):
    await call.answer()
    from database import get_setting
    guide = await get_setting("bot_help_guide", "")
    if not guide:
        guide = (
            "📖 <b>Help Guide</b>\n\n"
            "• Use /add_account to link a Telegram account.\n"
            "• Use 📣 Campaigns to create and manage ad campaigns.\n"
            "• Use 🛠 More Tools for group scraping and auto-join.\n"
            "• Use 👥 Referrals to earn rewards by inviting friends.\n\n"
            "Contact admin for support."
        )
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="🏠 Main Menu", callback_data="menu_main"))
    await call.message.answer(guide, reply_markup=b.as_markup())


# ── Item 16: Premium management — give existing plan or create custom ──────────
# The adm_give_premium callback and give_premium_uid handler are defined above
# (original flow preserved). New callbacks for plan selection are below.


@router.callback_query(F.data.startswith("adm_gp_plan:"), AdminStates.give_premium_plan)
async def cb_give_plan(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    from database import db, users_col
    from bson import ObjectId
    import datetime

    from database import apply_plan_to_user, get_premium_plans as _gpp
    plan_id  = call.data.split(":", 1)[1]
    data     = await state.get_data()
    uid      = data.get("target_uid")
    plan     = next((p for p in await _gpp() if p["id"] == plan_id), None)
    if not plan or not uid:
        await call.message.answer("⚠️ Plan or user not found."); await state.clear(); return

    days   = int(plan.get("days", 30))
    expiry = datetime.datetime.utcnow() + datetime.timedelta(days=days)
    await apply_plan_to_user(uid, plan, expiry)
    await call.message.answer(
        f"✅ <b>Premium granted!</b>\n\n"
        f"👤 User: <code>{uid}</code>\n"
        f"📦 Plan: <b>{plan['name']}</b>\n"
        f"⏳ Expires: <code>{expiry.strftime('%Y-%m-%d')}</code>",
        reply_markup=_back("adm_premium", "🔙 Premium")
    )
    try:
        await call.bot.send_message(
            uid,
            f"🎉 <b>Premium activated!</b>\n\nPlan: <b>{plan['name']}</b>\nExpires: <code>{expiry.strftime('%Y-%m-%d')}</code>"
        )
    except Exception:
        pass
    await state.clear()


@router.callback_query(F.data == "adm_gp_custom", AdminStates.give_premium_plan)
async def cb_give_premium_custom(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.give_premium_custom)
    await call.message.answer(
        "✏️ <b>Custom Plan</b>\n\nSend plan details as:\n"
        "<code>plan_name duration_days</code>\n\n"
        "Example: <code>VIP 90</code>"
    )


@router.message(AdminStates.give_premium_custom)
async def step_give_premium_custom(msg: types.Message, state: FSMContext):
    """
    Format:  <plan name> <days> [key=value ...]
    e.g.     VIP 90 accounts=20 campaigns=10 max_groups=500 auto_dm=no
    """
    from database import PLAN_DEFAULTS, apply_plan_to_user
    tokens = (msg.text or "").strip().split()
    kv     = [t for t in tokens if "=" in t]
    words  = [t for t in tokens if "=" not in t]
    if len(words) < 2:
        await msg.answer("⚠️ Format: <code>plan_name duration_days [accounts=N campaigns=N ...]</code>"); return
    try:
        plan_name = " ".join(words[:-1])
        days      = int(words[-1])
    except ValueError:
        await msg.answer("⚠️ The last plain word must be the number of days."); return
    try:
        extra = _parse_plan_text("\n".join(t.replace("=", ":", 1) for t in kv))
    except ValueError as e:
        await msg.answer(f"❌ {e}"); return
    data = await state.get_data()
    uid  = data.get("target_uid")
    if not uid:
        await msg.answer("⚠️ No user selected. Start over."); await state.clear(); return
    plan = dict(PLAN_DEFAULTS); plan.update(extra); plan["name"] = plan_name
    expiry = datetime.datetime.utcnow() + datetime.timedelta(days=days)
    await apply_plan_to_user(uid, plan, expiry, plan_name)
    await msg.answer(
        f"✅ <b>Custom premium granted!</b>\n\n"
        f"👤 User: <code>{uid}</code>\n"
        f"📦 Plan: <b>{plan_name}</b> ({days} days)\n"
        f"⏳ Expires: <code>{expiry.strftime('%Y-%m-%d')}</code>\n\n" + _plan_line(dict(plan, stars=0, days=days)),
        reply_markup=_back("adm_premium", "🔙 Premium")
    )
    try:
        await msg.bot.send_message(
            uid,
            f"🎉 <b>Premium activated!</b>\n\nPlan: <b>{plan_name}</b>\nExpires: <code>{expiry.strftime('%Y-%m-%d')}</code>"
        )
    except Exception:
        pass
    await state.clear()


@router.callback_query(F.data == "adm_gp_custom_days")
async def cb_gp_custom_days(call: types.CallbackQuery, state: FSMContext):
    """Fix 8: Make Custom Plan — ask name + days instead of raw days."""
    if not is_admin(call.from_user.id): return
    await call.answer()
    await state.set_state(AdminStates.give_premium_custom)
    await call.message.answer(
        "✏️ <b>Create Custom Plan</b>\n\n"
        "Send plan name and duration:\n"
        "<code>Plan Name days [key=value ...]</code>\n\n"
        "Examples:\n<code>VIP 90</code>\n<code>Agency 30 accounts=50 campaigns=100 max_groups=2000 auto_dm=no</code>\n\n"
        "Variables: accounts, campaigns, max_groups, max_messages, min_delay, autojoin_daily, "
        "auto_dm, auto_reply, forward_post"
    )


# ═══════════════════════════════════════════════════════════════
# 📜 TERMS OF SERVICE & PRIVACY POLICY  (shown after force-join, before the dashboard)
# ═══════════════════════════════════════════════════════════════

def _clean_url(v: str):
    """Accept https://..., http://..., t.me/..., telegra.ph/... ; returns a full URL or None."""
    v = (v or "").strip()
    if re.match(r"^(t\.me|telegra\.ph|telegram\.me)/\S+$", v, re.I):
        v = "https://" + v
    return v if re.match(r"^https?://[^\s<>\"']+\.[^\s<>\"']+$", v, re.I) else None


@router.callback_query(F.data == "adm_tos")
async def cb_adm_tos(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    try: await call.answer()            # may already be answered (we are re-drawn after a toggle)
    except Exception: pass
    await state.clear()
    import html as _h
    from handlers.user import tos_version, _truthy
    terms   = await get_setting("tos_url", "")
    privacy = await get_setting("privacy_url", "")
    custom  = (await get_setting("tos_text", "") or "").strip()
    on      = _truthy(await get_setting("tos_required", True))
    ver     = await tos_version()
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="📄 Set Terms Link",    callback_data="adm_tos_set:tos_url"),
          InlineKeyboardButton(text="🔒 Set Privacy Link",  callback_data="adm_tos_set:privacy_url"))
    b.row(InlineKeyboardButton(text="✏️ Set Page Text",     callback_data="adm_tos_set:tos_text"),
          InlineKeyboardButton(text="↩️ Default Text",       callback_data="adm_tos_default"))
    b.row(InlineKeyboardButton(text="👁 Preview",            callback_data="adm_tos_preview"),
          InlineKeyboardButton(text="🔁 Ask Everyone Again", callback_data="adm_tos_bump"))
    b.row(InlineKeyboardButton(text="🔴 Turn OFF" if on else "🟢 Turn ON", callback_data="adm_tos_toggle"))
    b.row(InlineKeyboardButton(text="🔙 Admin Panel", callback_data="adm_back"),
          InlineKeyboardButton(text="🏠 Main Menu",   callback_data="menu_main"))
    txt = (
        "📜 <b>Terms &amp; Privacy</b>\n\n"
        "Users see this page <b>after the force-join page</b> and must tap <b>Accept</b> "
        "before they reach the Dashboard button.\n\n"
        f"Status: {'🟢 <b>ON</b>' if on else '🔴 <b>OFF</b> (page skipped)'}\n"
        f"📄 Terms of Service: {_h.escape(terms) if terms else '<i>not set</i>'}\n"
        f"🔒 Privacy Policy: {_h.escape(privacy) if privacy else '<i>not set</i>'}\n"
        f"✏️ Page text: {'custom' if custom else 'default'}\n"
        f"🔖 Version: <b>{ver}</b>  <i>(🔁 raises it, so everyone must accept again)</i>\n\n"
        "<i>In a custom text use <code>{terms}</code>, <code>{privacy}</code> and <code>{brand}</code> - "
        "they become the hyperlinks / bot name.</i>"
    )
    try: await call.message.edit_text(txt, reply_markup=b.as_markup(), disable_web_page_preview=True)
    except Exception: await call.message.answer(txt, reply_markup=b.as_markup(), disable_web_page_preview=True)


@router.callback_query(F.data.startswith("adm_tos_set:"))
async def cb_adm_tos_set(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await call.answer()
    key = call.data.split(":", 1)[1]
    if key not in ("tos_url", "privacy_url", "tos_text"):
        return
    await state.set_state(AdminStates.tos_val)
    await state.update_data(tos_key=key)
    prompts = {
        "tos_url":     "📄 Send the <b>Terms of Service</b> link (https://… or t.me/… / telegra.ph/…).\nSend <code>-</code> to remove it.",
        "privacy_url": "🔒 Send the <b>Privacy Policy</b> link (https://… or t.me/… / telegra.ph/…).\nSend <code>-</code> to remove it.",
        "tos_text":    "✏️ Send the new <b>page text</b> (HTML / formatting / premium emoji kept).\n"
                       "Use <code>{terms}</code>, <code>{privacy}</code> and <code>{brand}</code> where the links / bot name should appear.",
    }
    b = InlineKeyboardBuilder()
    b.row(InlineKeyboardButton(text="❌ Cancel", callback_data="adm_tos"))
    await call.message.answer(prompts[key], reply_markup=b.as_markup())


@router.message(AdminStates.tos_val)
async def step_adm_tos_val(msg: types.Message, state: FSMContext):
    if not is_admin(msg.from_user.id): await state.clear(); return
    key = (await state.get_data()).get("tos_key")
    raw_text = (msg.text or "").strip()
    if not raw_text:
        await msg.answer("⚠️ Please send text.")
        return
    if key in ("tos_url", "privacy_url"):
        if raw_text in ("-", "none", "None"):
            val = ""
        else:
            val = _clean_url(raw_text)
            if not val:
                await msg.answer("❌ That is not a valid link. Send a full link like <code>https://example.com/terms</code> (or <code>-</code> to remove).")
                return
    else:
        val = (msg.html_text or raw_text).strip()
        if len(val) > 3500:
            await msg.answer("⚠️ Too long (max ~3500 characters).")
            return
    await set_setting(key, val)
    await state.clear()
    await msg.answer("✅ <b>Saved!</b>", reply_markup=_back("adm_tos", "🔙 Terms & Privacy"))


@router.callback_query(F.data == "adm_tos_default")
async def cb_adm_tos_default(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    await set_setting("tos_text", "")
    await call.answer("↩️ Default text restored", show_alert=True)
    await cb_adm_tos(call, state)


@router.callback_query(F.data == "adm_tos_toggle")
async def cb_adm_tos_toggle(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    from handlers.user import _truthy
    new = not _truthy(await get_setting("tos_required", True))
    await set_setting("tos_required", new)
    await call.answer("🟢 Terms page ON" if new else "🔴 Terms page OFF", show_alert=True)
    await cb_adm_tos(call, state)


@router.callback_query(F.data == "adm_tos_bump")
async def cb_adm_tos_bump(call: types.CallbackQuery, state: FSMContext):
    if not is_admin(call.from_user.id): return
    from handlers.user import tos_version
    await set_setting("tos_version", await tos_version() + 1)
    await call.answer("🔁 Everyone will be asked to accept again.", show_alert=True)
    await cb_adm_tos(call, state)


@router.callback_query(F.data == "adm_tos_preview")
async def cb_adm_tos_preview(call: types.CallbackQuery):
    if not is_admin(call.from_user.id): return
    await call.answer()
    from handlers.user import send_terms
    await call.message.answer("👁 <b>This is what users will see:</b>")
    await send_terms(call, call.from_user.id, call.bot)
