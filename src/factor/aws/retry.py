"""Retry with exponential backoff and jitter for calls that can hit a paused database.

The Aurora knowledge base scales to zero when idle. The first Retrieve,
RetrieveAndGenerate or StartIngestionJob after a pause can fail while the
cluster resumes, so those calls are retried within a time budget.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from typing import TypeVar

from botocore.exceptions import (
    ClientError,
    ConnectionError as BotoConnectionError,
    ConnectTimeoutError,
    ReadTimeoutError,
)

logger = logging.getLogger(__name__)

T = TypeVar("T")

RETRYABLE_CODES = frozenset({
    "ThrottlingException",
    "ServiceUnavailableException",
    "InternalServerException",
    "DependencyFailedException",
    "BadGatewayException",
    "DatabaseResumingException",
})
# A resuming cluster can also surface inside another error type's message.
RESUMING_HINTS = ("resum", "auto-pause", "autopause", "paused")
BASE_DELAY_SECONDS = 1.0
MAX_DELAY_SECONDS = 15.0


def is_retryable(error: Exception) -> bool:
    """True for throttling, transient service errors, timeouts and a resuming database."""
    if isinstance(error, (ReadTimeoutError, ConnectTimeoutError, BotoConnectionError)):
        return True
    if isinstance(error, ClientError):
        details = error.response.get("Error", {})
        if details.get("Code") in RETRYABLE_CODES:
            return True
        message = str(details.get("Message", "")).lower()
        return any(hint in message for hint in RESUMING_HINTS)
    return False


def call_with_retry(
    operation: Callable[[], T],
    *,
    budget_seconds: float,
    description: str = "call",
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
    jitter: Callable[[float, float], float] = random.uniform,
) -> T:
    """Run ``operation``, retrying retryable failures until the budget is spent.

    Delays grow exponentially and are fully jittered. The last error is raised
    once another attempt would not fit in the budget.
    """
    deadline = clock() + budget_seconds
    attempt = 0
    while True:
        try:
            return operation()
        except Exception as error:
            if not is_retryable(error):
                raise
            attempt += 1
            ceiling = min(MAX_DELAY_SECONDS, BASE_DELAY_SECONDS * 2 ** (attempt - 1))
            delay = jitter(ceiling / 2, ceiling)
            if clock() + delay > deadline:
                logger.warning("%s failed after %d attempts: %s", description, attempt, error)
                raise
            logger.info("%s failed (%s); retry %d in %.1fs", description,
                        type(error).__name__, attempt, delay)
            sleep(delay)
