# Changes in this update

1. **5-minute wizard timeout + spam/duplicate protection** — `utils/wizard_guard.py` (all 3 campaign wizards). `/cancel` added.
   Duplicate campaign names and double-submits are blocked in `handlers/campaign.py` / `services/campaigns.py`.
2. **Auto-join rewritten** — `services/join_service.py`, `handlers/scraper.py`, `utils/link_parser.py`.
   Supports @user, t.me/user, t.me/+HASH, joinchat/HASH, tg://join?invite=, post links; multi-account; join requests; flood/ban/dead-session handling.
   Admin "required channels" and "Bulk Join" use the same logic.
3. **💬 Auto DM** (main menu) — `handlers/autodm.py`, `services/autodm.py`. Replies once to every new private chat.
4. **🎲 Multi-message campaign** (up to 10 messages, random per group) — `handlers/multi_campaign.py`, `utils/message_bag.py`, dispatcher.
5. **Forward post** now read with the user's own account (`services/post_fetcher.py`); no bot-admin needed. Falls back to re-sending a copy when forwarding is restricted.
   Public/private/both/manual group picker now shown, using only the selected accounts.
6. **Admin plans** have new variables: accounts, campaigns, max_groups, max_messages, min_delay, autojoin_daily, auto_dm, auto_reply, forward_post.
   They are now actually enforced (`database.get_user_limits`). Give-premium plan picker fixed.
7. **📊 Profile & Analytics** dashboard — `handlers/profile.py` (+ live account health check).

Also fixed: missing `import re` (admin bulk join/start) and `import os` (reseller); dispatcher now skips inactive/frozen accounts.

---
# Review round 2 — bug fixes

**Account "unavailable" (auto-join / forward-post)**
- `join_service`: accounts were switched to *inactive* on ANY connect error (even a timeout) and nothing ever switched them back. Now only definitive Telegram auth errors deactivate; a successful connect re-activates a wrongly flagged account.
- 🔄 *Refresh session* (OTP and 2FA) now re-activates the account (it didn't — the join error told users to refresh, which changed nothing).
- Auto-join uses a shared queue: groups of a dead / flood-limited account are taken over by the other accounts. Frozen (plan-expired) accounts are skipped.
- `post_fetcher` tries healthy accounts first, then inactive ones (and heals them). `/scrape_groups` and `/groups` no longer blindly use `accounts[0]`.
- `link_parser`: plain words in a sentence are no longer treated as usernames (only standalone/comma-separated names); `not.me/x` is no longer read as `t.me/x`.

**Wizards**
- `/cancel` did not work in the 🎲 multi-message wizard (router order) — "/cancel" became the campaign name. Fixed, plus stray `/commands` are no longer saved as input; names starting with `/` rejected.
- A failure while saving a campaign left the wizard stuck (`_finishing` flag) — now reported and recoverable.
- Unlimited slots show `∞` instead of 999.

**Runtime**
- Active campaigns were never resumed after a restart/redeploy → now resumed on startup.
- Hourly cleanup wiped text/groups/media of every stopped campaign (Restart / premium renewal returned empty campaigns) → only campaigns stopped 7+ days.
- 📤/📥 Export/Import buttons raised ImportError; import had no limits and a catch-all document handler → rewritten (state-scoped, limit-checked, imports arrive stopped).
- Premium granted via referral / admin add-days now un-freezes accounts and drops stale plan snapshots.
- Fixed garbled emoji (incl. the user-visible "Monthly Free Tier Ended" message), `ADMINS` env alias (koyeb.yaml), empty stale root `__init__.py`.
- New `tests/` (run from inside `tests/`: `python -m pytest -c /dev/null --rootdir=. .`).

---
# Admin: 🗃️ Backup & Logs (new button in the admin panel)
- **DB backup channel** (`services/db_backup.py`): every N hours (6/12/24/48, default 24) ALL collections of ALL configured MongoDB URIs are dumped as MongoDB Extended JSON (one doc per line, restorable with `mongoimport`), zipped, split into <=~45 MB parts and posted to the channel with MANIFEST.json + RESTORE.txt. Last-success time is stored in the DB (restart-safe, no double sends); failures retry hourly and alert the admins. Buttons: set/test channel, Backup now, on/off, interval, include/redact account session strings.
- **Local log cleanup** (`services/log_maintenance.py`): `bot.log` now rotates daily; files untouched for 30 days (7/14/30/60 selectable) and anything over a 200 MB total are deleted every 6 h; an oversized live `bot.log` is trimmed immediately. The old cleanup never worked because the live file is always "fresh". System Logs viewer now reads only the file's tail.

---
# Falcron Ads UI upgrade (premium emoji + new buttons + new text style)

**How it works (read this first)**
- `utils/emoji_map.py` - your 134 premium emoji IDs (generated from emoji_id_map.csv). Edit/delete a line to change/disable one emoji.
- `utils/tg_ui_layer.py` - ONE hook for everything the bot sends (aiogram + raw Bot API/httpx), installed in `main.py`:
  normal emoji -> premium emoji, buttons -> coloured style + premium icon, legacy headlines like "✅ Saved!" -> "✅ **Saved!**".
  If Telegram refuses the fancy version the same request is repeated once in plain form, so a UI problem never blocks a message.
- `utils/button_style.py` - button colours: blue = main action, green = go/confirm, red = destructive/required, neutral = Back/Main Menu.
- `utils/ui.py` - the Falcron Ads design kit (header, quote/expandable quote, key-value rows, status lines, progress bar, `show_screen`).
- Premium emoji only render when the bot **owner has Telegram Premium** (or the bot has Fragment usernames).
  Set `BOT_IS_PREMIUM=true` (already in `.env.example`) or toggle it in Admin Panel. With `false` everything falls back to normal emoji.

**Restyled screens:** welcome/splash, force-join ("Access denied" + red Join buttons), main dashboard, accounts, campaigns,
scraper, AI tools, import/export, backup, logs, help, language, premium plans, profile & analytics, ban notice.
Brand renamed to **Falcron Ads**.

**Data notes:** ✅, 🏠 and 1️⃣ now have their own IDs.

---
# UI audit fixes
- **Premium toggle now works**: the admin toggle (Admin > Bot Settings) overrides the `BOT_IS_PREMIUM` env var; the env var is only the default. Before, with the env var set, the toggle showed the wrong state and did nothing.
- Plain-form fallback now also covers buttons when premium is OFF (a rejected button colour/icon can no longer block a keyboard).
- Removed the 🔓 mapping (it showed as a closed lock). Settings page no longer double-answers the callback.
- Tests added for all of the above (56 pass).
