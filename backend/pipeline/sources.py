"""Raw data pulls from Nightscout and Garmin.

Data is fetched fresh on every call and returned in memory. Nothing is written
to disk (ADR-002: no local storage of health data).

Nightscout is pulled in weekly chunks (the API caps results per request) and
Garmin day by day.
"""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Callable

import pandas as pd

from connectors.nightscout import ConnectorError, NightscoutConnector

log = logging.getLogger(__name__)

CHUNK = timedelta(days=7)
MAX_PER_REQUEST = 100_000


def _chunks(start: datetime, end: datetime) -> list[tuple[datetime, datetime]]:
    out = []
    cur = start
    while cur < end:
        nxt = min(cur + CHUNK, end)
        out.append((cur, nxt))
        cur = nxt
    return out


# -----------------------------------------------------------------------------
# Nightscout
# -----------------------------------------------------------------------------


def fetch_nightscout(start: datetime, end: datetime) -> dict[str, list[dict]]:
    """Raw SGV entries, treatments and profile documents covering [start, end)."""
    return asyncio.run(_fetch_nightscout(start, end))


def _ms(d: datetime) -> int:
    return int(d.timestamp() * 1000)


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.000Z")


async def _fetch_nightscout(start: datetime, end: datetime) -> dict[str, list[dict]]:
    ns = NightscoutConnector()

    async def get(path: str, params: dict) -> list[dict]:
        data = await ns._get(path, {**params, "count": MAX_PER_REQUEST})
        if len(data) >= MAX_PER_REQUEST:
            raise ConnectorError(f"{path} hit the {MAX_PER_REQUEST}-row cap; shrink CHUNK")
        return data

    # Keyed by _id so a record can't appear twice if chunks ever overlap.
    entries: dict[str, dict] = {}
    treatments: dict[str, dict] = {}
    for a, b in _chunks(start, end):
        e_data = await get("/entries.json",
                           {"find[type]": "sgv", "find[date][$gte]": _ms(a), "find[date][$lt]": _ms(b)})
        t_data = await get("/treatments.json",
                           {"find[created_at][$gte]": _iso(a), "find[created_at][$lt]": _iso(b)})
        log.info("nightscout %s..%s: %d entries, %d treatments", a.date(), b.date(), len(e_data), len(t_data))
        entries.update((str(e["_id"]), e) for e in e_data)
        treatments.update((str(t["_id"]), t) for t in t_data)

    profiles = await ns._get("/profile.json", {"count": 1000})

    return {
        "entries": [e for e in entries.values() if _ms(start) <= e["date"] < _ms(end)],
        "treatments": [
            t for t in treatments.values()
            if start <= pd.Timestamp(t["created_at"]).tz_convert("UTC") < end
        ],
        "profiles": profiles,
    }


# -----------------------------------------------------------------------------
# Garmin
# -----------------------------------------------------------------------------


def fetch_garmin(start: datetime, end: datetime) -> dict[str, dict[str, dict]]:
    """Raw Garmin heart-rate and sleep JSON per calendar day, keyed by ISO date."""
    from connectors.garmin import GarminConnector  # garminconnect is slow to import

    client = GarminConnector()._get_client()
    out: dict[str, dict[str, dict]] = {"heart_rate": {}, "sleep": {}}
    calls = {"heart_rate": client.get_heart_rates, "sleep": client.get_sleep_data}
    day = start.date()
    # Sleep for a night is filed under the morning date, so include the end date.
    while day <= end.date():
        for kind, call in calls.items():
            out[kind][day.isoformat()] = _garmin_call(call, day)
        day += timedelta(days=1)
    return out


def _garmin_call(call: Callable[[str], dict], day: date, attempts: int = 4) -> dict:
    for attempt in range(attempts):
        try:
            return call(day.isoformat()) or {}
        except Exception as e:  # garminconnect raises a variety of HTTP errors
            if attempt == attempts - 1:
                raise
            wait = 5 * 2**attempt
            log.warning("garmin %s failed (%s); retrying in %ss", day, e, wait)
            time.sleep(wait)
    return {}
