import asyncio
from collections.abc import Awaitable, Callable, Iterable
import functools
import logging
import random
from typing import ParamSpec, TypeVar

P = ParamSpec("P")
R = TypeVar("R")
logger = logging.getLogger("ss_uploader.retry")


def compute_backoff(attempt: int, base_delay: float = 1.0, max_delay: float = 25.0) -> float:
    raw = min(max_delay, base_delay * (2 ** max(0, attempt - 1)))
    jitter = raw * 0.25 * random.uniform(-1.0, 1.0)
    return max(0.1, round(raw + jitter, 3))


def async_retry(
    max_attempts: int = 3,
    base_delay: float = 1.0,
    max_delay: float = 25.0,
    retry_on: Iterable[type[BaseException]] = (Exception,),
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    retry_tuple = tuple(retry_on)

    def decorator(func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @functools.wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            attempts_allowed = max(1, max_attempts)
            last_exc: BaseException | None = None
            for attempt in range(1, attempts_allowed + 1):
                try:
                    return await func(*args, **kwargs)
                except retry_tuple as exc:
                    last_exc = exc
                    if attempt >= attempts_allowed:
                        logger.error(f"{func.__qualname__} failed after {attempt} attempts: {exc}")
                        raise
                    delay = compute_backoff(attempt=attempt, base_delay=base_delay, max_delay=max_delay)
                    logger.warning(f"{func.__qualname__} attempt {attempt}/{attempts_allowed} failed ({exc}); retrying in {delay}s")
                    await asyncio.sleep(delay)
            assert last_exc is not None
            raise last_exc

        return wrapper

    return decorator
