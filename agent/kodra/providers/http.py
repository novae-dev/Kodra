"""Shared bounded HTTP retries and provider error reporting."""
from datetime import datetime, timezone
import email.utils
import random
import time

import httpx


class ProviderRequestError(RuntimeError):
    pass


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if not value:
        return None
    try:
        return min(30.0, max(0.0, float(value)))
    except ValueError:
        try:
            moment = email.utils.parsedate_to_datetime(value)
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
            return min(30.0, max(0.0, (moment - datetime.now(timezone.utc)).total_seconds()))
        except (TypeError, ValueError, OverflowError):
            return None


def _api_message(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text.strip()[:1000]
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if isinstance(error, str):
            return error
        if data.get("message"):
            return str(data["message"])
    return response.text.strip()[:1000]


def _quota_detail(response: httpx.Response) -> str:
    fields = []
    for header, label in (
        ("Retry-After", "retry after"),
        ("X-RateLimit-Remaining", "rate-limit remaining"),
        ("X-RateLimit-Reset", "rate-limit reset"),
        ("X-Rate-Limit-Remaining", "rate-limit remaining"),
    ):
        value = response.headers.get(header)
        if value and not any(f"{label} {value}" in entry for entry in fields):
            fields.append(f"{label} {value}")
    return "; ".join(fields)


def post_with_retry(client: httpx.Client, url: str, provider: str, attempts: int = 3, **kwargs) -> httpx.Response:
    """Retry transient transport failures and 429/5xx with capped exponential jitter."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    on_retry = kwargs.pop("on_retry", None)
    for attempt in range(attempts):
        response = None
        try:
            response = client.post(url, **kwargs)
        except httpx.ReadTimeout as exc:
            raise ProviderRequestError(
                f"{provider} generation exceeded the read timeout ({type(exc).__name__}); "
                "increase the provider timeout or reduce the prompt/context window"
            ) from None
        except (httpx.TimeoutException, httpx.NetworkError) as exc:
            if attempt + 1 == attempts:
                raise ProviderRequestError(
                    f"{provider} request failed after {attempts} attempts ({type(exc).__name__}); check network connectivity and endpoint availability"
                ) from None
            if on_retry:
                on_retry(attempt + 1, f"{type(exc).__name__}: {exc}", min(8.0, 0.25 * (2 ** attempt)))
        if response is not None and not (response.status_code == 429 or 500 <= response.status_code <= 599):
            if response.is_error:
                status = response.status_code
                message = _api_message(response)
                hints = {
                    401: "authentication failed; check the API key",
                    403: "access forbidden; check API permissions, project restrictions, and model access",
                    404: "endpoint or model not found; check the provider endpoint and model name",
                    429: "rate limit or quota exceeded",
                }
                hint = hints.get(status, "request rejected")
                detail = f": {message}" if message else ""
                raise ProviderRequestError(f"{provider} API returned HTTP {status} ({hint}){detail}")
            return response
        if attempt + 1 < attempts:
            delay = min(8.0, 0.25 * (2 ** attempt))
            retry_after = _retry_after(response) if response is not None else None
            if retry_after is not None:
                delay = retry_after
            else:
                delay *= random.uniform(0.75, 1.25)
            if on_retry:
                status = response.status_code if response is not None else "network"
                reason = _api_message(response) if response is not None else "connection failure"
                on_retry(attempt + 1, f"HTTP {status}: {reason}" if response is not None else reason, delay)
            time.sleep(delay)
            continue
        if response is not None:
            status = response.status_code
            message = _api_message(response)
            hint = "rate limit or quota exceeded" if status == 429 else "server temporarily unavailable" if status == 503 else "provider server error"
            detail = f": {message}" if message else ""
            quota = _quota_detail(response)
            if quota:
                detail += f" ({quota})"
            raise ProviderRequestError(
                f"{provider} API returned HTTP {status} ({hint}) after {attempts} attempts{detail}"
            )
    raise ProviderRequestError(f"{provider} request failed after {attempts} attempts")
