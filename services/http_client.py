"""HTTP GET dengan timeout, retry exponential backoff, dan raise_for_status."""

import requests

from config.settings import HTTP_RETRIES, HTTP_TIMEOUT_SECONDS
from services.retry import retry_call

BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def http_get(
    url: str,
    *,
    headers: dict | None = None,
    timeout: float = HTTP_TIMEOUT_SECONDS,
    retries: int = HTTP_RETRIES,
    delay: float = 1.0,
    **kwargs,
) -> requests.Response:
    """GET url dan retry bila error; body sudah terbaca oleh requests.get."""
    def _do() -> requests.Response:
        response = requests.get(url, headers=headers, timeout=timeout, **kwargs)
        response.raise_for_status()
        return response

    return retry_call(_do, retries=retries, delay=delay)
