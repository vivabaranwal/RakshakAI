"""The one place that calls Groq."""
import asyncio
import logging

from groq import APIStatusError, APITimeoutError, AsyncGroq

from ..config import GROQ_API_KEY, GROQ_MODEL, LLM_TIMEOUT_SECONDS

logger = logging.getLogger(__name__)

# The free quota refills every minute, so a short wait is often enough.
MAX_QUOTA_WAIT_SECONDS = 45


class AnalysisError(Exception):
    """
    Raised when the model cannot give a usable answer. The message is safe to show.

    `code` mirrors the API error codes so the client can tell a timeout apart
    from a bad response.
    """

    def __init__(self, message: str, code: str = "ANALYSIS_FAILED"):
        super().__init__(message)
        self.code = code


def _quota_wait(exc: APIStatusError):
    """Seconds to wait before one retry, or None if retrying is pointless."""
    if exc.status_code != 429:
        return None
    try:
        wait = float(exc.response.headers.get("retry-after", ""))
    except ValueError:
        return None
    return wait if wait <= MAX_QUOTA_WAIT_SECONDS else None


async def ask(messages: list, **options) -> str:
    """Return the model's reply. Raises AnalysisError on any failure."""
    client = AsyncGroq(api_key=GROQ_API_KEY, timeout=LLM_TIMEOUT_SECONDS, max_retries=0)
    try:
        for attempt in (1, 2):
            try:
                response = await asyncio.wait_for(
                    client.chat.completions.create(
                        model=GROQ_MODEL, messages=messages, **options
                    ),
                    timeout=LLM_TIMEOUT_SECONDS,
                )
                break
            except APIStatusError as exc:
                wait = _quota_wait(exc)
                if attempt == 2 or wait is None:
                    raise
                logger.info("Groq quota reached, retrying in %ss", wait)
                await asyncio.sleep(wait)
    except (TimeoutError, asyncio.TimeoutError, APITimeoutError) as exc:
        logger.warning("Groq call timed out after %ss", LLM_TIMEOUT_SECONDS)
        raise AnalysisError(
            "The AI took too long to respond. Please try again.", "LLM_TIMEOUT"
        ) from exc
    except Exception as exc:
        # 413 means this one request is larger than the per-minute quota.
        if isinstance(exc, APIStatusError) and exc.status_code in (413, 429):
            logger.warning("Groq quota reached (HTTP %s)", exc.status_code)
            raise AnalysisError(
                "The free AI quota is busy, please try again in a minute.", "LLM_BUSY"
            ) from exc
        # The upstream text can carry request ids or key fragments, so it stays
        # in the log.
        logger.exception("Groq call failed")
        raise AnalysisError(
            "Could not reach the AI service. Please try again shortly.", "LLM_UNAVAILABLE"
        ) from exc
    finally:
        await client.close()

    try:
        content = response.choices[0].message.content
    except (AttributeError, IndexError, TypeError):
        content = None
    if not content:
        raise AnalysisError(
            "The AI returned an unexpected response. Please try again.", "LLM_BAD_RESPONSE"
        )
    return content
