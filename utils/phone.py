"""
utils/phone.py - clean up and validate phone numbers typed by users (international / E.164).

Pure Python (no Telegram imports) so it can be unit-tested on its own.

Accepts all the ways people really type a number:

    +919876543210          +91 98765 43210        +91-98765-43210
    00919876543210         919876543210           (+91) 98765 43210
    +44 (0) 7911 123456    +1 (555) 123-4567      +971.50.123.4567
    ＋٩١ ٩٨٧٦٥ ٤٣٢١٠         (Arabic-Indic / full-width digits)
    "\u202a+91 98765 43210\u202c"   (invisible direction marks from copy-paste)

and returns "+<digits>" (E.164: country code + number, 7-15 digits in total).
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

MIN_DIGITS = 7      # shortest real numbers (e.g. +290 xxxx)
MAX_DIGITS = 15     # ITU-T E.164 maximum, country code included

# zero-width / direction / BOM / soft-hyphen characters that come along when a number is copied
_INVISIBLE = dict.fromkeys(map(ord, (
    "\u200b\u200c\u200d\u200e\u200f"
    "\u202a\u202b\u202c\u202d\u202e"
    "\u2060\u2061\u2062\u2063\u2064"
    "\u2066\u2067\u2068\u2069\ufeff\u00ad"
)), None)

# characters people use to group digits
_SEPARATORS = dict.fromkeys(map(ord, (
    " \t\r\n\u00a0\u2007\u202f"
    "-\u2010\u2011\u2012\u2013\u2014\u2015"
    ".()[]{}/\\_\u00b7\u2022,"
)), None)

_EXAMPLE = "+91 98765 43210"


@dataclass(frozen=True)
class PhoneResult:
    ok: bool
    phone: str = ""     # "+<digits>" when ok
    digits: str = ""    # digits only, when ok
    error: str = ""     # user-facing explanation when not ok


def _fail(msg: str) -> PhoneResult:
    return PhoneResult(False, error=msg)


def ascii_digits(s: str) -> str:
    """Arabic-Indic, Persian, Devanagari, Bengali, full-width ... digits -> 0-9."""
    out = []
    for ch in s:
        if ch.isdigit() and not ("0" <= ch <= "9"):
            d = unicodedata.decimal(ch, None)
            out.append(str(d) if d is not None else ch)
        else:
            out.append(ch)
    return "".join(out)


def normalize_phone(raw) -> PhoneResult:
    """Return PhoneResult(ok=True, phone='+<digits>') or PhoneResult(ok=False, error='...')."""
    s = str(raw if raw is not None else "")
    s = s.translate(_INVISIBLE).strip()
    if not s:
        return _fail(f"Please send your phone number with the country code, e.g. {_EXAMPLE}.")

    s = s.replace("\uff0b", "+").replace("\u207a", "+")          # full-width / superscript plus
    s = re.sub(r"\(\s*0\s*\)", "", s)                             # "+44 (0) 7911..." -> trunk zero removed
    s = ascii_digits(s)
    s = s.translate(_SEPARATORS)

    has_plus = s.startswith("+")
    body = s[1:] if has_plus else s

    if "+" in body:
        return _fail("The '+' sign can only be at the very start of the number.")
    if not body.isdigit():
        bad = "".join(sorted({c for c in body if not c.isdigit()}))[:6]
        return _fail(f"The number contains characters that are not allowed ({bad}). "
                     f"Use digits only, e.g. {_EXAMPLE}.")

    digits = body
    if not has_plus:
        if digits.startswith("00"):                               # international prefix 00
            digits = digits[2:]
        elif digits.startswith("0"):
            return _fail("This looks like a local number (starts with 0). "
                         f"Add your country code instead, e.g. {_EXAMPLE}.")
        elif len(digits) <= 10:
            return _fail("The country code is missing. Start with + and the country code, "
                         f"e.g. {_EXAMPLE}.")

    if not digits:
        return _fail(f"Please send your phone number with the country code, e.g. {_EXAMPLE}.")
    if digits.startswith("0"):
        return _fail("A country code never starts with 0. Check the number, "
                     f"e.g. {_EXAMPLE}.")
    if len(digits) < MIN_DIGITS:
        return _fail(f"That number is too short ({len(digits)} digits). "
                     f"Include the country code, e.g. {_EXAMPLE}.")
    if len(digits) > MAX_DIGITS:
        return _fail(f"That number is too long ({len(digits)} digits, the maximum is {MAX_DIGITS} "
                     "including the country code). If your number starts with 0 after the country "
                     "code, remove that 0.")
    return PhoneResult(True, phone="+" + digits, digits=digits)


def phone_variants(phone: str) -> list[str]:
    """Every spelling under which the same number may be stored: '+9198...', '9198...'."""
    d = re.sub(r"\D", "", str(phone or ""))
    if not d:
        return [str(phone)] if phone else []
    return ["+" + d, d]
