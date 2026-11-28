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

---
# Round 3 - start crash, translation, campaign flow, limits
- **/start crash fixed**: `ui.quote(expandable=True)` wrote `</blockquote expandable>`. New `utils/html_safe.py` repairs any bad HTML at send time (unclosed/stray/unknown tags, raw `<` `&`, `{e}` error texts) and, as a last resort, sends plain text - a message can no longer fail on formatting.
- **Translation (services/i18n.py)**: every message, button, menu and toast is translated for the reader automatically in the outgoing layer. Emoji (normal + premium), tags, `<code>`, links, @mentions, /commands and numbers are protected and never sent to a provider. Cache: memory + MongoDB `i18n_cache` (each text translated once, ever). Providers: LLM (`I18N_LLM_API_KEY`) -> Google Cloud (`GOOGLE_TRANSLATE_API_KEY`) -> free Google endpoint, with circuit breaker, token validation/repair and English fallback. After a deploy `warmup()` pre-translates `locales/ui_strings.json` (regenerate with `python tools/extract_strings.py`). Admin: `/i18n_status`, `/i18n_status warmup`. Languages: en, zh, ar, id, ru, hi, es, fr, de, pt, tr, fa, bn, ur, vi. New users get their Telegram language pre-selected. Fixed: language was saved to the wrong field and never applied.
- **User content is never touched** (`utils/raw_zone.raw()`): previews / fetched posts / campaign names keep their own emoji and words. This fixes the broken "Post fetched" preview and the wrong emoji in campaign previews.
- **Campaign wizards** (text, forward-post, multi): accounts are chosen FIRST; groups are fetched from those accounts. Premium emoji + formatting are captured automatically from what the user sends (no ids). Auto-reply keeps them too.
- **After launch**: buttons Edit Campaign / My Campaigns. **New edit menu** with one button per option (name, text, media, URL buttons, groups, delay groups, delay messages, repeat, auto-reply); the old "3 numbers" prompt is gone.
- **Limits**: every waiting step of the bot now has a 5-min timeout message (admin steps 10 min) and an attempt limit (5 no-progress inputs in a row cancels the step, warning from the 3rd).
- ✨ (6311806873603416281) added; Analytics uses it.

---
# Review round 3

- **Referral link** - the bot username is now read live from Telegram (`utils/bot_identity.py`, getMe), never from the admin "bot_username" / watermark settings. Same live fallback replaces the old hard-coded `mypromobot` placeholder in the bio tag.
- **Campaign preview** - shows the COMPLETE text: long texts are split over several messages, media with a caption over 1024 chars is sent with the full text right below it (before, the text was cut at 900 chars for forward campaigns, and long media captions failed and the media disappeared). `utils/html_entities.split_html` keeps tags balanced across parts.
- **Analytics button** - now "📊 Analytics" (premium emoji id 6314203594203602602); profile header uses 📊 too.
- **Auto DM** (`services/autodm.py`)
  - accounts flagged *inactive* were never listened on (UI showed "0 active", status stuck on "starting…"). They are now tried, and a successful connect re-activates them; only plan-frozen / session-less accounts are skipped, and the screen shows why an account isn't listening.
  - listeners whose connection dropped are detected every 90 s and reconnected.
  - the reply goes to the input peer carried by the incoming update; an unreadable history no longer silently blocks the reply; a failed delivery releases the "one reply per person" claim so the next message retries (before, one error burned that person for good).
  - premium emojis: the reply is sent as real custom-emoji entities (`utils/html_entities.py`), falling back to normal emoji if the account can't use them; the Auto DM screen and Preview keep premium emoji visible (raw zone) instead of stripping them to plain emoji.
- **Admin Bulk Join / Bulk Start** - run as background jobs with live progress + 🛑 Stop, optional gap (`@chan 20`), crash report instead of silent death, invalid link keeps the prompt open, timeouts per account, stale "inactive" flags healed. Admin "Cancel" (`adm_back`) now clears the waiting state (before, the next message you typed was swallowed by the bulk prompt).
- **Watermark** - premium users and admins are exempt (the code said so, but applied it to everyone); settings are read live instead of from the stale snapshot in the campaign; the tag is never cut in half when the bio is long (the user's own bio text is shortened instead); 140-char limit for Premium accounts.
- New tests: `tests/test_autodm_and_preview.py`.

---
# Auto DM: first-message / every-message replies (per account)
- Auto DM is now a list of **replies (rules)**. Each has a mode, a message and its accounts:
  - 👋 **First message** - answers only the first message of a brand-new chat, once per person (human-like pause + typing).
  - ⚡ **Every message** - answers every incoming private message **instantly** (no delay), also in old chats.
  - Accounts: all, or only the selected ones - so accounts can have different replies, or several can share one.
  - One account can have both kinds: first contact gets the first-message reply, every later message the every-message reply.
  - If several replies of the same kind cover an account, the one naming the account explicitly wins, then the oldest.
- Old single-message settings keep working (read as one "first message" reply, converted when you next edit).
- Safety for "every message": never answers your own other accounts (no reply loops), max 6 replies/minute per person, 300/hour per account, albums answered once, service messages ignored.
- Files: `database.py` (rule helpers), `services/autodm.py`, `handlers/autodm.py`; tests in `tests/test_autodm_and_preview.py`.

---
# Terms of Service & Privacy Policy page
- New page between **force-join** and the **splash/Dashboard** page: `/start` → force join → **Terms & Privacy (Accept)** → splash (Dashboard button) → dashboard. Accept is stored per user (`users.tos_version`, `tos_accepted_at`); Decline shows an alert. Users who never accepted (incl. existing users) are asked once, also when they press an old Dashboard/Main Menu button.
- Admin ▸ **📜 Terms & Privacy**: set the Terms link and Privacy link (validated, `-` removes), custom page text (`{terms}` `{privacy}` `{brand}` placeholders, HTML/premium emoji kept) or restore the default, ON/OFF, 👁 preview, 🔁 "Ask everyone again" (raises the version).
- The default wording is a starting point written for this bot - have it reviewed before relying on it legally.

---
# Review round 4
- **Wizard order** (normal, forward-post and multi-message campaigns): name → text / post link → buttons / media → **accounts (just before groups)** → groups → exclusions → delays … Step numbers updated. Forward flow: name → link → accounts → groups.
- **Forward campaign preview** shows the ORIGINAL post: a "↪️ Forwarded from <source>" label hyperlinked to the post, then the post itself (media + full text, its own formatting and premium emoji) read live with the campaign's accounts, plus an "Open original post" button. Falls back to the saved text if the post can't be loaded.
- **Premium emoji integrity**: campaign text was run through the BOT's emoji converter at send time, so a plain 🔥/✅ typed by the user became the bot's custom emoji, and (bot not premium) the user's own custom emoji were stripped. Campaign text is now sent as the user's exact entities (`TelethonHtml`): the user's custom emoji keep their own id, plain emoji stay plain; if an account/chat refuses custom emoji, only those fall back to the normal emoji. Same for multi-message campaigns and group auto-replies.
- **Emoji ids**: SOS 📟 → 5258023599419171861, terms page 📜 → 5956561916573782596 (added to `utils/emoji_map.py`).
- **Dashboard**: removed the 👇 after "Choose an option below".
- **Force-join page** now says "Step 1 of 3" and tells the user that Terms & Privacy come next (flow: force join → Terms & Privacy → Dashboard page).
- Tests: `tests/test_campaign_emoji.py`.

---
# Fix round — OTP login, international numbers, admin Bulk Join / Bulk Start

**OTP login (`handlers/account.py`, new `utils/phone.py`, new `utils/tg_connect.py`)**
- Phone numbers were sent to Telegram exactly as typed. They are now cleaned and validated first: spaces / dashes / brackets,
  `00` prefix, `+44 (0) …`, Arabic-Indic and full-width digits, invisible direction marks from copy-paste, 7–15 digits, clear
  error text when the country code is missing or the number is too short/long. Nothing is sent to Telegram for a bad number.
- The login no longer pins every new login to one hard-coded DC5 IP. That IP was also stored inside each session string created
  that way. New logins use Telethon's normal start (Telegram redirects to the right DC); old sessions that carry the pinned IP
  are repointed **in memory only** (`utils/tg_connect.build_session`); nothing in the database is rewritten.
  All stored-session connections now go through `make_client` / `build_session`.
- Code length comes from Telegram (`sent.type.length`, 5 or 6) instead of a fixed 5.
- The message now says WHERE the code went (Telegram app chat "Telegram" vs SMS vs call). New buttons: **📨 Resend code**
  (next delivery method) and **❌ Cancel**.
- Wrong code no longer ends the whole login: Telethon error text never contains `PHONE_CODE_INVALID`, so the old string
  matching fell through to "Login failed". Errors are matched by class name now (invalid / expired / 2FA / wrong password).
- Sending the number twice while the first request runs can no longer request two codes (the 2nd would kill the 1st).
- Timeouts / Telegram errors are explained in plain words (never an empty "Error:"). `check_duplicate_account` matches `+91…` and `91…`.
- Abandoned logins no longer keep a Telegram connection open. 2FA password message is deleted. New admin command **/tgcheck**
  (can this server open TCP 443 to each Telegram DC, and to the old pinned IP?).

**Admin Bulk Join / Bulk Start (`handlers/admin_panel.py`) + `main.py`**
- Any failure while handling the admin's input is now shown to the admin instead of silence; the database read is bounded (25 s);
  imports inside the background job can no longer kill it silently; connect timeouts are reported as "cannot reach Telegram".
- `main.py`: global error reporter (users get "Something went wrong", admins also get the technical line) and a last-resort router:
  an old/expired button now answers instead of spinning, and an admin message that matched no step says which step (or none) is active.

**Tests:** `tests/test_phone.py`, `tests/test_tg_connect.py`.
- `main.py` also tells the owner (once per 6 h) when aiogram logs a polling **Conflict** = a second copy of the bot is running on the same
  token. Step state is kept in memory, so with two copies the button press and the typed input land on different copies -> "no response".
