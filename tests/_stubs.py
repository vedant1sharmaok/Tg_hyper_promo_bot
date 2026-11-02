"""Minimal stand-ins for aiogram / telethon / project config so logic tests run without them."""
import sys, types

def _mod(name, **attrs):
    m = types.ModuleType(name); m.__dict__.update(attrs); sys.modules[name] = m; return m

def real(name):
    try:
        __import__(name); return not getattr(sys.modules[name], "__stub__", False)
    except Exception:
        return False

def install_aiogram():
    if real("aiogram"): return False
    class BaseMiddleware: pass
    class FSMContext: pass
    class Message: pass
    class CallbackQuery: pass
    class _B:
        def __init__(self, **kw): self.__dict__.update(kw)
    _mod("aiogram", BaseMiddleware=BaseMiddleware, __stub__=True)
    _mod("aiogram.fsm"); _mod("aiogram.fsm.context", FSMContext=FSMContext)
    _mod("aiogram.types", Message=Message, CallbackQuery=CallbackQuery,
         InlineKeyboardButton=_B, InlineKeyboardMarkup=_B)
    return True

def install_telethon():
    if real("telethon"): return False
    class FloodWaitError(Exception):
        def __init__(self, seconds=1): self.seconds = seconds
    class AuthKeyUnregisteredError(Exception): pass
    class X: 
        def __init__(self, *a, **k): pass
    _mod("telethon", TelegramClient=X, __stub__=True)
    _mod("telethon.errors", FloodWaitError=FloodWaitError, AuthKeyUnregisteredError=AuthKeyUnregisteredError)
    sys.modules["telethon"].errors = sys.modules["telethon.errors"]
    _mod("telethon.sessions", StringSession=X)
    _mod("telethon.tl"); _mod("telethon.tl.functions")
    _mod("telethon.tl.functions.channels", GetParticipantRequest=X, JoinChannelRequest=X)
    _mod("telethon.tl.functions.messages", CheckChatInviteRequest=X, ImportChatInviteRequest=X)
    _mod("telethon.tl.types", ChatInviteAlready=X, InputPeerChannel=X, InputPeerChat=X, InputPeerUser=X)
    _mod("config", API_ID=1, API_HASH="x")
    return True
