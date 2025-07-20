from telethon import TelegramClient
from telethon.sessions import StringSession
from config import API_ID, API_HASH
import logging

# Set up logging
logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

async def login_with_otp(phone: str, code_callback, password_callback=None):
    """Logs into Telegram using OTP and optional 2FA password."""
    try:
        client = TelegramClient(StringSession(), API_ID, API_HASH)
        await client.connect()

        # Request the OTP for the given phone number
        await client.send_code_request(phone)
        code = await code_callback()
        
        # Try to sign in using the OTP
        try:
            await client.sign_in(phone, code)
        except Exception as e:
            if "2FA" in str(e) and password_callback:
                password = await password_callback()
                await client.sign_in(password=password)
            else:
                raise e
        
        # Successfully signed in, save session string and get user info
        session_str = client.session.save()
        user = await client.get_me()
        
        await client.disconnect()

        # Log success
        logger.info(f"User {user.username} signed in successfully.")
        return session_str, user

    except Exception as e:
        # Log errors in login process
        logger.error(f"Error occurred during login for phone {phone}: {str(e)}")
        raise Exception(f"Failed to login with phone {phone}: {str(e)}")


async def login_with_string_session(session_str: str, password_callback=None):
    """Logs into Telegram using an existing string session."""
    try:
        client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
        await client.connect()

        # Check if the session is valid by fetching the user info
        user = await client.get_me()

        # If 2FA is required, handle it
        if "2FA" in str(user):
            if password_callback:
                password = await password_callback()
                await client.sign_in(password=password)
            else:
                raise Exception("2FA is enabled, but no password callback was provided.")

        await client.disconnect()

        # Log success
        logger.info(f"Session {session_str} is valid for user {user.username}.")
        return user

    except Exception as e:
        logger.error(f"Error occurred during login with session string: {str(e)}")
        raise Exception(f"Failed to login with string session: {str(e)}")


async def test_session(session_str):
    """Test if the session string is valid by trying to fetch user info."""
    try:
        # Create the Telegram client using the provided session string
        client = TelegramClient(StringSession(session_str), API_ID, API_HASH)
        await client.connect()

        # Fetch user details to confirm the session is valid
        user = await client.get_me()

        # Disconnect after successfully retrieving user data
        await client.disconnect()

        # Log successful session validation
        logger.info(f"Session string validated successfully for user {user.username}.")
        return user

    except ValueError as e:
        # Handle invalid session string error
        logger.error(f"Invalid session string: {session_str}")
        raise Exception("Not a valid string session. Please provide a valid session.")

    except Exception as e:
        # Handle any other exceptions
        logger.error(f"Error occurred while validating session string: {str(e)}")
        raise Exception(f"Error occurred while validating session string: {str(e)}")
        
