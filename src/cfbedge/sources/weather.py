"""Open-Meteo: free kickoff weather with no key.

Forecasts reach 16 days out; the archive covers past games. Venue
coordinates come from CFBD's venue list, or from Open-Meteo's geocoder by
city and state when CFBD isn't set up.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from cfbedge.sources.http import get_json, parse_time

FORECAST = "https://api.open-meteo.com/v1/forecast"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_DAYS = 16

US_STATES = {
    "AL": "Alabama", "AK": "Alaska", "AZ": "Arizona", "AR": "Arkansas", "CA": "California",
    "CO": "Colorado", "CT": "Connecticut", "DE": "Delaware", "DC": "District of Columbia",
    "FL": "Florida", "GA": "Georgia", "HI": "Hawaii", "ID": "Idaho", "IL": "Illinois",
    "IN": "Indiana", "IA": "Iowa", "KS": "Kansas", "KY": "Kentucky", "LA": "Louisiana",
    "ME": "Maine", "MD": "Maryland", "MA": "Massachusetts", "MI": "Michigan", "MN": "Minnesota",
    "MS": "Mississippi", "MO": "Missouri", "MT": "Montana", "NE": "Nebraska", "NV": "Nevada",
    "NH": "New Hampshire", "NJ": "New Jersey", "NM": "New Mexico", "NY": "New York",
    "NC": "North Carolina", "ND": "North Dakota", "OH": "Ohio", "OK": "Oklahoma", "OR": "Oregon",
    "PA": "Pennsylvania", "RI": "Rhode Island", "SC": "South Carolina", "SD": "South Dakota",
    "TN": "Tennessee", "TX": "Texas", "UT": "Utah", "VT": "Vermont", "VA": "Virginia",
    "WA": "Washington", "WV": "West Virginia", "WI": "Wisconsin", "WY": "Wyoming",
}

HOURLY = "temperature_2m,precipitation,wind_speed_10m,wind_gusts_10m,weather_code"


@dataclass
class Conditions:
    temp_f: float | None
    wind_mph: float | None
    gust_mph: float | None
    precip_in: float | None
    precip_prob: float | None
    code: int | None


def geocode(c: httpx.Client, city: str, state: str | None) -> tuple[float, float] | None:
    data, _ = get_json(c, "Open-Meteo", GEOCODE, params={"name": city, "count": 10, "countryCode": "US"})
    results = data.get("results") or []
    want = US_STATES.get((state or "").upper(), state or "")
    for r in results:
        if not want or r.get("admin1", "").lower() == want.lower():
            return r["latitude"], r["longitude"]
    return (results[0]["latitude"], results[0]["longitude"]) if results else None


def pick_hour(data: dict, kickoff: datetime) -> Conditions | None:
    hourly = data.get("hourly") or {}
    times = hourly.get("time") or []
    if not times:
        return None
    target = kickoff.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    # Kickoff weather is the hour after kickoff, the bulk of the first half.
    target += timedelta(hours=1)
    best, best_gap = 0, None
    for i, t in enumerate(times):
        parsed = parse_time(t if "+" in t or t.endswith("Z") else t + "Z")
        if parsed is None:
            continue
        gap = abs((parsed - target).total_seconds())
        if best_gap is None or gap < best_gap:
            best, best_gap = i, gap

    def at(key):
        values = hourly.get(key) or []
        return values[best] if best < len(values) else None

    return Conditions(
        temp_f=at("temperature_2m"),
        wind_mph=at("wind_speed_10m"),
        gust_mph=at("wind_gusts_10m"),
        precip_in=at("precipitation"),
        precip_prob=at("precipitation_probability"),
        code=at("weather_code"),
    )


def kickoff_conditions(c: httpx.Client, lat: float, lon: float, kickoff: datetime) -> Conditions | None:
    now = datetime.now(timezone.utc)
    day = kickoff.astimezone(timezone.utc).date()
    end = day + timedelta(days=1)
    params = {
        "latitude": lat,
        "longitude": lon,
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
        "timezone": "UTC",
        "start_date": day.isoformat(),
        "end_date": end.isoformat(),
    }
    if kickoff > now - timedelta(days=2):
        if kickoff > now + timedelta(days=FORECAST_DAYS - 1):
            return None
        params["hourly"] = HOURLY + ",precipitation_probability"
        data, _ = get_json(c, "Open-Meteo", FORECAST, params=params)
    else:
        params["hourly"] = HOURLY
        data, _ = get_json(c, "Open-Meteo", ARCHIVE, params=params)
    return pick_hour(data, kickoff)


WMO = {
    0: "Clear", 1: "Mostly clear", 2: "Partly cloudy", 3: "Overcast", 45: "Fog", 48: "Fog",
    51: "Drizzle", 53: "Drizzle", 55: "Drizzle", 56: "Freezing drizzle", 57: "Freezing drizzle",
    61: "Rain", 63: "Rain", 65: "Heavy rain", 66: "Freezing rain", 67: "Freezing rain",
    71: "Snow", 73: "Snow", 75: "Heavy snow", 77: "Snow", 80: "Showers", 81: "Showers",
    82: "Heavy showers", 85: "Snow showers", 86: "Snow showers", 95: "Thunderstorms",
    96: "Thunderstorms", 99: "Thunderstorms",
}


def describe(code: int | None) -> str:
    return WMO.get(int(code), "") if code is not None else ""
