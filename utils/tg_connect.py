"""
utils/tg_connect.py - ONE place that builds Telethon clients and explains Telegram login errors.

Why this exists
---------------
* The old login code pinned every new login to "DC5 at 91.108.56.122" and that fixed IP was then
  stored INSIDE every session string created that way. If Telegram stops serving that address
  (it rotates IPs now and then) new OTP logins AND every later connect with such a session hang
  until they time out. New logins now use Telethon's normal start (Telegram redirects the client to
  the right datacenter by itself), and old sessions that carry the pinned IP are repointed, in
  memory only, to the canonical DC address. Nothing in the database is rewritten.
* Telethon's RPC errors do NOT contain the raw "PHONE_CODE_INVALID" text in str(e) - they read
  "The phone code entered was invalid (caused by SignInRequest)". Matching by class name is reliable.
"""
from __future__ import annotations

import asyncio
import html
import logging

from telethon import TelegramClient
from telethon.sessions import StringSession

from config import API_ID, API_HASH

logger = logging.getLogger("utils.tg_connect")

# Canonical production addresses (the same ones Telegram's own help.getConfig hands out).
DC_ADDRESS = {
    1: "149.154.175.53",
    2: "149.154.167.51",
    3: "149.154.175.100",
    4: "149.154.167.91",
    5: "91.108.56.130",
}
# Fixed IP baked into sessions by the old "pin DC5" login code.
LEGACY_PINNED_IPS = {"91.108.56.122"}


def build_session(session_str: str | None = None) -> StringSession:
    """StringSession for a stored string (or an empty one); repoints the legacy pinned IP."""
    if not session_str:
        return StringSession()
    sess = StringSession(session_str)
    try:
        if sess.server_address in LEGACY_PINNED_IPS and sess.dc_id in DC_ADDRESS:
            sess.set_dc(sess.dc_id, DC_ADDRESS[sess.dc_id], sess.port or 443)
    except Exception as e:                      # a broken string must still reach Telethon's own error
        logger.debug(f"build_session: could not repoint session: {e}")
    return sess


def make_client(session_str: str | None = None, **kwargs) -> TelegramClient:
    """Drop-in for TelegramClient(StringSession(s), API_ID, API_HASH)."""
    return TelegramClient(build_session(session_str), API_ID, API_HASH, **kwargs)


# ── login-code helpers ────────────────────────────────────────────────────────

def code_length(sent, default: int = 5) -> int:
    """How many digits the login code has (Telegram says so in sent.type.length; usually 5, sometimes 6)."""
    try:
        n = int(getattr(getattr(sent, "type", None), "length", 0) or 0)
        if 4 <= n <= 8:
            return n
    except Exception:
        pass
    return default


def describe_sent(sent) -> str:
    """Where Telegram delivered the code (this is what users usually do not know)."""
    name = type(getattr(sent, "type", None)).__name__
    if name == "SentCodeTypeApp":
        return ("<b>inside the Telegram app</b> - open the chat named <b>Telegram</b> on a device where "
                "this number is already logged in (it is NOT an SMS)")
    if name in ("SentCodeTypeSms", "SentCodeTypeFragmentSms", "SentCodeTypeFirebaseSms", "SentCodeTypeSmsWord",
                "SentCodeTypeSmsPhrase"):
        return "<b>by SMS</b> to this number"
    if name == "SentCodeTypeCall":
        return "<b>by phone call</b> (a voice reads the code)"
    if name in ("SentCodeTypeFlashCall", "SentCodeTypeMissedCall"):
        return "<b>as a missed call</b> (the code is the last digits of the calling number)"
    if name == "SentCodeTypeEmailCode":
        return "<b>by email</b>"
    return "by Telegram"


def explain_login_error(e: BaseException) -> str:
    """Plain-language reason for a failed send_code / sign_in. Always non-empty, never raises."""
    try:
        name = type(e).__name__
        if isinstance(e, asyncio.TimeoutError) or name in ("TimeoutError", "ReadTimeout", "ConnectTimeout"):
            return ("Telegram did not answer in time. The bot's server may be unable to reach Telegram "
                    "right now - please try again in a minute.")
        table = {
            "PhoneNumberInvalidError":    "Telegram says this phone number is invalid. Check the country code and the digits (example: +91 98765 43210).",
            "PhoneNumberBannedError":     "This phone number is banned by Telegram.",
            "PhoneNumberFloodError":      "Too many login attempts for this number. Wait a few hours and try again.",
            "PhoneNumberUnoccupiedError": "This number is not registered on Telegram.",
            "PhonePasswordFloodError":    "Too many attempts for this number. Try again later.",
            "ApiIdInvalidError":          "The bot's API_ID / API_HASH are invalid (owner: check the environment variables).",
            "ApiIdPublishedFloodError":   "Telegram blocked the bot's API_ID (it was used or published too widely). Owner: create a new API_ID / API_HASH at my.telegram.org.",
            "SendCodeUnavailableError":   "No other way to deliver a code is available for this number right now. Wait a while, then start again with /add_account.",
            "AuthRestartError":           "Telegram asked to restart the login. Please try again.",
            "PhoneCodeInvalidError":      "That code is wrong.",
            "PhoneCodeExpiredError":      "The code has expired.",
            "PhoneCodeEmptyError":        "The code was empty.",
            "PasswordHashInvalidError":   "Wrong 2FA password.",
        }
        if name in table:
            return table[name]
        if name == "FloodWaitError":
            secs = getattr(e, "seconds", None)
            return f"Telegram asks you to wait {secs} seconds before requesting another code." if secs else "Telegram asks you to wait before requesting another code."
        if isinstance(e, (ConnectionError, OSError)):
            return "Could not connect to Telegram from the bot's server. Please try again shortly."
        text = str(e).strip()
        return (text[:200] if text else name)
    except Exception:                                           # pragma: no cover
        return "Unknown error."


def safe(text: str) -> str:
    return html.escape(str(text), quote=False)
