"""Shared HTTP plumbing. Errors never include request URLs, because The Odds
API takes its key as a query parameter and URLs end up in logs and screens."""

from __future__ import annotations

import time
from datetime import datetime, timezone

import httpx

from cfbedge import __version__

USER_AGENT = f"cfbedge/{__version__}"
TIMEOUT = httpx.Timeout(20.0, connect=10.0)


class SourceError(Exception):
    """A data source failed; the message is safe to show the user."""


def client() -> httpx.Client:
    return httpx.Client(timeout=TIMEOUT, headers={"User-Agent": USER_AGENT}, follow_redirects=True)


RETRY_STATUSES = {502, 503, 504}
RETRY_DELAYS = (1.0, 3.0)


def get_json(c: httpx.Client, source: str, url: str, **kwargs):
    # Free services shed load with brief 5xx responses; these are GETs, so a
    # couple of spaced retries are safe.
    for delay in (*RETRY_DELAYS, None):
        try:
            response = c.get(url, **kwargs)
        except httpx.TimeoutException:
            raise SourceError(f"{source} timed out (the service is slow or busy)") from None
        except httpx.HTTPError as e:
            raise SourceError(f"{source} could not be reached ({type(e).__name__})") from None
        if response.status_code not in RETRY_STATUSES or delay is None:
            break
        time.sleep(delay)
    if response.status_code == 401:
        raise SourceError(f"{source} rejected the API key (401)")
    if response.status_code == 429:
        raise SourceError(f"{source} rate limit or monthly quota reached (429)")
    if response.status_code >= 400:
        raise SourceError(f"{source} returned HTTP {response.status_code}")
    try:
        return response.json(), response
    except ValueError:
        raise SourceError(f"{source} returned something other than JSON") from None


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    value = value.replace("Z", "+00:00")
    try:
        t = datetime.fromisoformat(value)
    except ValueError:
        # ESPN sometimes omits seconds: 2026-11-28T17:00Z
        try:
            t = datetime.strptime(value, "%Y-%m-%dT%H:%M%z")
        except ValueError:
            return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def iso(t: datetime | None) -> str | None:
    return t.astimezone(timezone.utc).replace(microsecond=0).isoformat() if t else None
