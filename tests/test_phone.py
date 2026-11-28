import pytest
from utils.phone import normalize_phone, phone_variants


@pytest.mark.parametrize("typed,expected", [
    ("+919876543210",               "+919876543210"),
    ("+91 98765 43210",             "+919876543210"),
    ("+91-98765-43210",             "+919876543210"),
    ("(+91) 98765 43210",           "+919876543210"),
    ("00919876543210",              "+919876543210"),     # 00 = international prefix
    ("919876543210",                "+919876543210"),     # country code typed without the +
    ("+44 (0) 7911 123456",         "+447911123456"),     # trunk zero in brackets
    ("+1 (555) 123-4567",           "+15551234567"),
    ("+971.50.123.4567",            "+971501234567"),
    ("+62 812-3456-7890",           "+6281234567890"),
    ("+55 (11) 91234-5678",         "+5511912345678"),
    ("+234 802 123 4567",           "+2348021234567"),
    ("\u202a+91 98765 43210\u202c", "+919876543210"),     # invisible direction marks from copy/paste
    ("\u200e+91 98765 43210",       "+919876543210"),
    ("\uff0b\u0669\u0661 \u0669\u0668\u0667\u0666\u0665 \u0664\u0663\u0662\u0661\u0660", "+919876543210"),  # full-width + / Arabic-Indic digits
    ("+888 1234 5678",              "+88812345678"),      # Fragment anonymous numbers
])
def test_accepts_real_world_formats(typed, expected):
    r = normalize_phone(typed)
    assert r.ok and r.phone == expected and r.digits == expected[1:]


@pytest.mark.parametrize("typed", [
    "", "   ", "abc", "+91 98765 4321O",          # nothing / letters
    "9876543210",                                 # no country code
    "09876543210",                                # local format
    "+0919876543210",                             # country code cannot start with 0
    "+123",                                       # too short
    "+1234567890123456",                          # more than 15 digits
    "+91+98765",                                  # misplaced +
])
def test_rejects_with_a_helpful_message(typed):
    r = normalize_phone(typed)
    assert not r.ok and r.error and not r.phone


def test_digit_limits():
    assert normalize_phone("+" + "1" * 15).ok
    assert not normalize_phone("+" + "1" * 16).ok
    assert normalize_phone("+" + "2" * 7).ok
    assert not normalize_phone("+" + "2" * 6).ok


def test_variants_cover_plus_and_plain_spelling():
    assert phone_variants("+919876543210") == ["+919876543210", "919876543210"]
    assert phone_variants("919876543210") == ["+919876543210", "919876543210"]
