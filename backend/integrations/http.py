"""Small synchronous HTTP helper shared by provider adapters."""

import time

import httpx


def request(method: str, url: str, **kwargs) -> httpx.Response:
    """Make a bounded request, retrying transient failures and short rate limits."""
    timeout = kwargs.pop("timeout", 8.0)
    last_error = None
    for attempt in range(3):
        try:
            response = httpx.request(method, url, timeout=timeout, **kwargs)
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After", "")
                try:
                    delay = float(retry_after)
                except ValueError:
                    delay = 0
                if attempt < 2 and 0 < delay <= 2:
                    time.sleep(delay)
                    continue
                response.raise_for_status()
            if response.status_code >= 500 and attempt < 2:
                time.sleep(0.2 * (attempt + 1))
                continue
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as exc:
            last_error = exc
            if exc.response.status_code < 500 or attempt == 2:
                raise
            time.sleep(0.2 * (attempt + 1))
        except httpx.TransportError as exc:
            last_error = exc
            if attempt == 2:
                raise
            time.sleep(0.2 * (attempt + 1))
    raise RuntimeError("HTTP request exhausted retries") from last_error
