from telethon import TelegramClient
from telethon.sessions import StringSession
from telethon.errors import SessionPasswordNeededError
from config import API_ID, API_HASH
import logging

# Set up logging
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)


async def login_with_otp(phone: str, code_callback, password_callback=None):
    """Logs into Telegram using OTP and optional 2FA password."""
    client = TelegramClient(StringSession(), API_ID, API_HASH)
    try:
        await client.connect()

        # FIX: capture sent to get phone_code_hash — without this Telegram rejects the code
        sent = await client.send_code_request(phone)
        code = await code_callback()

        try:
            # FIX: pass phone_code_hash so sign_in works correctly
            await client.sign_in(phone, code, phone_code_hash=sent.phone_code_hash)
        except SessionPasswordNeededError:
            # FIX: catch the real Telethon exception, not "2FA" string check
            if password_callback:
                password = await password_callback()
                await client.sign_in(password=password)
            else:
                raise Exception("2FA is enabled but no password callback was provided.")

        session_str = client.session.save()
        user = await client.get_me()

        logger.info(f"User {user.username} signed in successfully.")
        return session_str, user

    except Exception as e:
        logger.error(f"Error occurred during login for phone {phone}: {str(e)}")
        raise Exception(f"Failed to login with phone {phone}: {str(e)}")
    finally:
        # FIX: always disconnect even if an error occurs
        await client.disconnect()


async def login_with_string_session(session_str: str, password_callback=None):
    """Logs into Telegram using an existing string session."""
    client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    try:
        await client.connect()

        user = await client.get_me()

        # FIX: removed broken `if "2FA" in str(user)` — get_me() never contains that string.
        # Real 2FA is only triggered during sign_in, not on an already-authenticated session.
        # If the session is valid, get_me() succeeds without any password prompt.

        logger.info(f"Session {session_str[:10]}... is valid for user {user.username}.")
        return user

    except Exception as e:
        logger.error(f"Error occurred during login with session string: {str(e)}")
        raise Exception(f"Failed to login with string session: {str(e)}")
    finally:
        await client.disconnect()


async def test_session(session_str):
    """Test if the session string is valid by trying to fetch user info."""
    client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
    try:
        await client.connect()

        user = await client.get_me()

        logger.info(f"Session string validated successfully for user {user.username}.")
        return user

    except ValueError as e:
        logger.error(f"Invalid session string: {session_str}")
        raise Exception("Not a valid string session. Please provide a valid session.")

    except Exception as e:
        logger.error(f"Error occurred while validating session string: {str(e)}")
        raise Exception(f"Error occurred while validating session string: {str(e)}")
    finally:
        await client.disconnect()
