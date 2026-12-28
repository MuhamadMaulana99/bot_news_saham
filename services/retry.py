"""Utilitas retry dengan exponential backoff untuk operasi jaringan/DB."""

import time


def retry_call(fn, *, retries=2, delay=1.0, exceptions=(Exception,), on_retry=None):
    last_error = None
    for attempt in range(retries + 1):
        try:
            return fn()
        except exceptions as exc:
            last_error = exc
            if attempt < retries:
                if on_retry:
                    on_retry(attempt + 1, exc)
                time.sleep(delay * (2 ** attempt))
    raise last_error
