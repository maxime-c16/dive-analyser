"""Error recovery and retry logic for extraction pipeline."""

import asyncio
import logging
from typing import Optional, TypeVar, Callable

logger = logging.getLogger(__name__)

T = TypeVar('T')


class RetryConfig:
    """Configuration for retry behavior."""

    def __init__(
        self,
        max_retries: int = 3,
        initial_delay: float = 1.0,
        max_delay: float = 60.0,
        backoff_multiplier: float = 2.0
    ):
        self.max_retries = max_retries
        self.initial_delay = initial_delay
        self.max_delay = max_delay
        self.backoff_multiplier = backoff_multiplier

    def get_delay(self, attempt: int) -> float:
        """Calculate delay for attempt number with exponential backoff."""
        delay = self.initial_delay * (self.backoff_multiplier ** attempt)
        return min(delay, self.max_delay)


class ExtractionError(Exception):
    """Base exception for extraction errors."""
    pass


class DatabaseLockedError(ExtractionError):
    """Photos.sqlite database is locked."""
    pass


class PermissionError(ExtractionError):
    """File permission denied."""
    pass


class ErrorRecoveryManager:
    """Manages error recovery, retry logic, and graceful degradation."""

    def __init__(self, retry_config: Optional[RetryConfig] = None):
        self.retry_config = retry_config or RetryConfig()

    async def retry_with_backoff(
        self,
        func: Callable[..., T],
        *args,
        operation_name: str = "operation",
        **kwargs
    ) -> T:
        """
        Retry async function with exponential backoff.

        Args:
            func: Async function to retry
            operation_name: Human-readable operation name for logging
            args: Function positional arguments
            kwargs: Function keyword arguments

        Returns:
            Function result on success

        Raises:
            ExtractionError: If all retries exhausted
        """
        last_error = None

        for attempt in range(self.retry_config.max_retries + 1):
            try:
                result = await func(*args, **kwargs)
                if attempt > 0:
                    logger.info(
                        f"{operation_name} succeeded on attempt {attempt + 1}"
                    )
                return result

            except (DatabaseLockedError, PermissionError) as e:
                last_error = e
                if attempt < self.retry_config.max_retries:
                    delay = self.retry_config.get_delay(attempt)
                    logger.warning(
                        f"{operation_name} failed (attempt {attempt + 1}/"
                        f"{self.retry_config.max_retries + 1}): {e}. "
                        f"Retrying in {delay:.1f}s..."
                    )
                    await asyncio.sleep(delay)
                else:
                    logger.error(
                        f"{operation_name} failed after "
                        f"{self.retry_config.max_retries + 1} attempts: {e}"
                    )
                    raise

            except Exception as e:
                logger.error(f"{operation_name} failed with unexpected error: {e}")
                raise

        raise last_error or ExtractionError(f"{operation_name} failed")

    def handle_extraction_error(
        self,
        error: Exception,
        context: str = "video extraction"
    ) -> bool:
        """
        Handle extraction error with graceful degradation.

        Args:
            error: The exception that occurred
            context: Description of what was being done when error occurred

        Returns:
            True if error is recoverable (retry), False if fatal
        """
        if isinstance(error, DatabaseLockedError):
            logger.warning(
                f"Photos.sqlite is locked during {context}. "
                f"Will retry with exponential backoff."
            )
            return True

        elif isinstance(error, PermissionError):
            logger.warning(
                f"Permission denied during {context}. "
                f"Check Photos library access permissions."
            )
            return True

        else:
            logger.error(f"Unexpected error during {context}: {error}")
            return False
