# utils/sessions.py — full fixed file

from telethon import TelegramClient       # FIX: async, not telethon.sync
from telethon.sessions import StringSession
from config import API_ID, API_HASH

async def string_to_session_file(session_string, file_path):
    client = TelegramClient(file_path, API_ID, API_HASH)
    await client.connect()
    # Copy auth from string session into the file session
    str_client = TelegramClient(StringSession(session_string), API_ID, API_HASH)
    await str_client.connect()
    client.session.set_dc(
        str_client.session.dc_id,
        str_client.session.server_address,
        str_client.session.port
    )
    client.session.auth_key = str_client.session.auth_key
    client.session.save()
    await str_client.disconnect()
    await client.disconnect()

async def session_file_to_string(file_path):
    client = TelegramClient(file_path, API_ID, API_HASH)
    await client.connect()
    string = StringSession.save(client.session)
    await client.disconnect()
    return string
