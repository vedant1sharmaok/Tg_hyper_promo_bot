import asyncio
import logging

logger = logging.getLogger("utils.safe_reply")


async def safe_answer(msg, text, retries=3, delay=3, **kwargs):
    """
    Send a reply with automatic retry on TelegramNetworkError.
    Prevents messages from silently failing when the host has
    intermittent connectivity to api.telegram.org.
    """
    for attempt in range(1, retries + 1):
        try:
            return await msg.answer(text, **kwargs)
        except Exception as e:
            err = str(e)
            if "Request timeout" in err or "NetworkError" in err:
                logger.warning(
                    f"safe_answer: attempt {attempt}/{retries} failed ({e}), "
                    f"retrying in {delay}s..."
                )
                if attempt < retries:
                    await asyncio.sleep(delay)
            else:
                # Non-network error — don't retry
                logger.error(f"safe_answer: non-retryable error: {e}")
                raise
    logger.error(f"safe_answer: all {retries} attempts failed for message to {msg.chat.id}")


async def safe_edit(msg, text, retries=3, delay=3, **kwargs):
    """Same retry logic for edit_text."""
    for attempt in range(1, retries + 1):
        try:
            return await msg.edit_text(text, **kwargs)
        except Exception as e:
            err = str(e)
            if "Request timeout" in err or "NetworkError" in err:
                logger.warning(f"safe_edit: attempt {attempt}/{retries} failed, retrying...")
                if attempt < retries:
                    await asyncio.sleep(delay)
            else:
                raise
    logger.error(f"safe_edit: all {retries} attempts failed")
