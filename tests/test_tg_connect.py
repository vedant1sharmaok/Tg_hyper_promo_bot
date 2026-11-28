import asyncio, base64, ipaddress, struct, sys
import pytest
import _stubs

_stubs.install_telethon()
if "config" not in sys.modules:
    _stubs._mod("config", API_ID=1, API_HASH="x")

from utils import tg_connect as T


class _Type:  # stand-ins for telethon.tl.types.auth.SentCodeType*
    pass

def _sent(type_name, length=None):
    t = type(type_name, (), {})()
    if length is not None:
        t.length = length
    s = _Type(); s.type = t
    return s


def test_code_length_follows_telegram():
    assert T.code_length(_sent("SentCodeTypeApp", 5)) == 5
    assert T.code_length(_sent("SentCodeTypeSms", 6)) == 6
    assert T.code_length(_sent("SentCodeTypeApp")) == 5          # unknown -> default
    assert T.code_length(_sent("SentCodeTypeApp", 99)) == 5      # absurd -> default


def test_describe_sent_names_the_channel():
    assert "Telegram app" in T.describe_sent(_sent("SentCodeTypeApp", 5))
    assert "SMS" in T.describe_sent(_sent("SentCodeTypeSms", 6))
    assert "phone call" in T.describe_sent(_sent("SentCodeTypeCall", 5))


def test_errors_are_always_explained():
    class PhoneNumberInvalidError(Exception): pass
    class FloodWaitError(Exception): seconds = 42
    assert "invalid" in T.explain_login_error(PhoneNumberInvalidError()).lower()
    assert "42" in T.explain_login_error(FloodWaitError())
    assert "did not answer" in T.explain_login_error(asyncio.TimeoutError())
    assert T.explain_login_error(Exception()) == "Exception"     # never an empty message


def _session_string(dc, ip):
    raw = struct.pack(">B4sH", dc, ipaddress.ip_address(ip).packed, 443) + bytes(range(256))
    return "1" + base64.urlsafe_b64encode(raw).decode()


def test_legacy_pinned_ip_is_repointed_in_memory():
    import telethon
    if getattr(telethon, "__stub__", False):
        pytest.skip("needs the real telethon StringSession")
    s = T.build_session(_session_string(5, "91.108.56.122"))
    assert (s.dc_id, s.server_address) == (5, T.DC_ADDRESS[5])
    keep = T.build_session(_session_string(2, "149.154.167.51"))
    assert keep.server_address == "149.154.167.51"               # other sessions are left alone
