"""Recorded upstream payloads for the sandbox pipeline.

The real Grainflow pipeline pulls CBOT futures bars (Yahoo Finance), NOAA ASOS
observations (api.weather.gov) and USDA NASS crop condition (Quick Stats). The
sandbox replaces each API with a folder:

    upstream/<source>/manifest.json   how the "API" answers (status, delay, auth)
    upstream/<source>/records.jsonl   the records it returns

The data is synthetic, generated from a fixed seed, and shaped like the real
payloads after Grainflow's source adapters have run. Faults edit these folders
to simulate what an upstream provider does (rename a field, go quiet, fail).
"""

from __future__ import annotations

import json
import math
import random
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

SEED = 20261209
# Content dates are fixed so every run sees the same data; how late a source is
# lives in its manifest, relative to the moment the run starts.
LAST_TRADING_DAY = date(2026, 8, 14)
WEATHER_DAYS = [date(2026, 8, 11), date(2026, 8, 12), date(2026, 8, 13)]
CROP_WEEKS = [date(2026, 6, 7) + timedelta(weeks=i) for i in range(10)]

SYMBOLS = {"ZC=F": 430.0, "ZS=F": 1050.0, "ZW=F": 560.0, "KE=F": 590.0}
STATIONS = {"KDSM": "IA", "KPIA": "IL", "KIND": "IN", "KOMA": "NE"}
# USDA's Crop Progress report rates these 18 corn states...
MAJOR_CORN_STATES = [
    "CO", "IA", "IL", "IN", "KS", "KY", "MI", "MN", "MO",
    "NC", "ND", "NE", "OH", "PA", "SD", "TN", "TX", "WI",
]  # fmt: skip
# ...and NASS publishes condition for 23 more minor producers.
MINOR_CORN_STATES = [
    "AL", "AR", "AZ", "CA", "CT", "DE", "FL", "GA", "ID", "LA", "MA", "MD",
    "ME", "MS", "MT", "NJ", "NM", "NY", "OK", "OR", "SC", "VA", "WA",
]  # fmt: skip
CLASSES = ["VERY POOR", "POOR", "FAIR", "GOOD", "EXCELLENT"]

SOURCES = ("cbot", "noaa", "usda")


def default_manifest(source: str) -> dict[str, Any]:
    minutes = {"cbot": 12, "noaa": 35, "usda": 2 * 24 * 60}[source]
    return {
        "status": 200,
        # The first N attempts of a run get `fail_status` instead (transient outages).
        "fail_attempts": 0,
        "fail_status": 503,
        "fail_body": "",
        # "ok" or "expired": an expired key gets 401 on every attempt.
        "auth": "ok",
        "last_arrival_minutes_ago": minutes,
    }


def write_baseline(root: Path) -> None:
    """Write the healthy upstream payloads every sandbox run starts from."""
    rng = random.Random(SEED)
    write_source(root, "cbot", price_bars(rng, day_count=60))
    write_source(root, "noaa", weather_observations(rng))
    write_source(root, "usda", crop_condition(rng))


def write_source(root: Path, source: str, records: list[dict[str, Any]], manifest: dict | None = None) -> None:
    folder = root / source
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "manifest.json").write_text(json.dumps(manifest or default_manifest(source), indent=2))
    with (folder / "records.jsonl").open("w", newline="\n") as file:
        for record in records:
            file.write(json.dumps(record) + "\n")


def read_records(root: Path, source: str) -> list[dict[str, Any]]:
    lines = (root / source / "records.jsonl").read_text().splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def read_manifest(root: Path, source: str) -> dict[str, Any]:
    return {**default_manifest(source), **json.loads((root / source / "manifest.json").read_text())}


def update_manifest(root: Path, source: str, **changes: Any) -> None:
    manifest = read_manifest(root, source)
    manifest.update(changes)
    (root / source / "manifest.json").write_text(json.dumps(manifest, indent=2))


def trading_days(count: int, last: date = LAST_TRADING_DAY) -> list[date]:
    days: list[date] = []
    day = last
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return sorted(days)


def price_bars(rng: random.Random, day_count: int) -> list[dict[str, Any]]:
    records = []
    days = trading_days(day_count)
    for symbol, start in SYMBOLS.items():
        close = start
        for day in days:
            open_ = close
            close = round(max(1.0, open_ * (1 + rng.gauss(0, 0.012))), 2)
            high = round(max(open_, close) * (1 + abs(rng.gauss(0, 0.004))), 2)
            low = round(min(open_, close) * (1 - abs(rng.gauss(0, 0.004))), 2)
            records.append(
                {
                    "symbol": symbol,
                    "bar_interval": "1d",
                    "bar_start": f"{day.isoformat()}T05:00:00+00:00",
                    "open": round(open_, 2),
                    "high": high,
                    "low": low,
                    "close": close,
                    "volume": rng.randint(40_000, 220_000),
                    "source": "yahoo",
                }
            )
    # Bronze is at-least-once: a replayed partition delivers a few bars twice.
    records.extend(dict(r) for r in rng.sample(records, 6))
    return records


def weather_observations(rng: random.Random) -> list[dict[str, Any]]:
    records = []
    for station, state in STATIONS.items():
        for day in WEATHER_DAYS:
            rain_hours = set(rng.sample(range(24), 3))
            for hour in range(24):
                observed = datetime(day.year, day.month, day.day, hour, 54, tzinfo=UTC)
                # Warmest mid-afternoon local time (about 21:00 UTC).
                temperature = 24 + 7 * math.cos((hour - 21) / 24 * 2 * math.pi) + rng.gauss(0, 0.8)
                dewpoint = temperature - rng.uniform(3, 9)
                records.append(
                    {
                        "station_id": station,
                        "state_alpha": state,
                        "observed_at": observed.isoformat(),
                        "temperature_c": round(temperature, 1),
                        "dewpoint_c": round(dewpoint, 1),
                        "relative_humidity_pct": round(rng.uniform(45, 92), 1),
                        "wind_speed_kmh": round(rng.uniform(4, 24), 1),
                        "precipitation_last_hour_mm": round(rng.uniform(0.2, 6), 1) if hour in rain_hours else None,
                        "description": "Rain" if hour in rain_hours else "Partly Cloudy",
                    }
                )
    # The normal background of bad readings: a sensor reports humidity over 100%.
    for record in rng.sample(records, 2):
        record["relative_humidity_pct"] = 104.0
    records.extend(dict(r) for r in rng.sample(records, 4))
    return records


def crop_condition(rng: random.Random) -> list[dict[str, Any]]:
    records = []
    for state in MAJOR_CORN_STATES + MINOR_CORN_STATES:
        good = rng.uniform(45, 62)
        for week in CROP_WEEKS:
            good = min(70, max(30, good + rng.gauss(0, 2.5)))
            excellent = rng.uniform(8, 18)
            fair = rng.uniform(15, 25)
            poor = rng.uniform(3, 9)
            very_poor = max(0.0, 100 - good - excellent - fair - poor)
            shares = [very_poor, poor, fair, good, excellent]
            rounded = [round(s) for s in shares]
            rounded[2] += 100 - sum(rounded)  # NASS percentages add up to 100
            loaded = datetime(week.year, week.month, week.day, 20, tzinfo=UTC) + timedelta(days=1)
            for condition, pct in zip(CLASSES, rounded, strict=True):
                records.append(
                    {
                        "commodity": "CORN",
                        "state_alpha": state,
                        "week_ending": week.isoformat(),
                        "condition_class": condition,
                        "pct": float(pct),
                        "nass_load_time": loaded.isoformat(),
                    }
                )
    return records
