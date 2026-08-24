"""
VIC1 spot-price data-access layer for the BESS Dispatch Engine.

Two-tier fallback:
  1. Live  — OpenElectricity API v4 (AEMO 5-min dispatch prices)
  2. Stale — cached JSON from the last successful fetch
"""

from __future__ import annotations

import os
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import requests
from zoneinfo import ZoneInfo
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
load_dotenv()
OPENELECTRICITY_TOKEN = os.environ.get("OPENELECTRICITY_TOKEN")
if not OPENELECTRICITY_TOKEN:
    raise ValueError("Error: OPENELECTRICITY_TOKEN missing from your local .env file")

API_BASE_URL = "https://api.openelectricity.org.au/v4/market/network/NEM"
AEST = ZoneInfo("Australia/Sydney")

CACHE_DIR = Path(__file__).resolve().parent / "data"
CACHE_PATH = CACHE_DIR / "vic1_price_cache.json"
REQUEST_TIMEOUT = 15  # seconds

# ---------------------------------------------------------------------------
# Time helpers
# ---------------------------------------------------------------------------


def align_to_interval(dt: datetime | None = None) -> datetime:
    """Snap *dt* to the nearest-past 5-minute dispatch boundary (naive UTC)."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    dt = dt.replace(second=0, microsecond=0)
    result = dt - timedelta(minutes=dt.minute % 5)
    return result.replace(tzinfo=None)


def _to_aest_str(dt: datetime) -> str:
    """Convert a UTC datetime (naive or aware) to a **naive** AEST ISO string."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(AEST).replace(tzinfo=None).isoformat()


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _build_df(records: list[dict]) -> pd.DataFrame:
    """Sort, deduplicate and clean a list of ``{utc_time, price}`` records."""
    return (
        pd.DataFrame(records)
        .sort_values("utc_time")
        .drop_duplicates("utc_time")
        .reset_index(drop=True)
    )


def _parse_api_timestamps(raw: list) -> list[dict]:
    """Convert ``[[ts_str, price], …]`` from the API into naive-UTC records."""
    records = []
    for ts_str, price in raw:
        if price is None:
            continue
        try:
            ts = datetime.fromisoformat(ts_str)
        except (ValueError, TypeError):
            continue
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=AEST)
        ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
        records.append({"utc_time": ts, "price": round(float(price), 2)})
    return records


# ---------------------------------------------------------------------------
# OpenElectricity API v4
# ---------------------------------------------------------------------------


def _fetch_from_api(start: datetime, end: datetime) -> pd.DataFrame | None:
    """Call the OpenElectricity API and return VIC1 5-min dispatch prices."""
    params = {
        "metrics": ["price"],
        "network_region": "VIC1",
        "date_start": _to_aest_str(start),
        "date_end": _to_aest_str(end),
    }
    headers = {"Authorization": f"Bearer {OPENELECTRICITY_TOKEN}"}

    try:
        resp = requests.get(
            API_BASE_URL, headers=headers, params=params, timeout=REQUEST_TIMEOUT
        )
        resp.raise_for_status()
    except requests.RequestException:
        return None

    try:
        payload = resp.json()
    except ValueError:
        return None

    metric_block = next(
        (item for item in payload.get("data", []) if item.get("metric") == "price"),
        None,
    )
    if metric_block is None:
        return None

    results = metric_block.get("results", [])
    if not results:
        return None

    dataset = results[0]
    records = _parse_api_timestamps(dataset.get("data", []))
    return _build_df(records) if records else None


# ---------------------------------------------------------------------------
# Local JSON cache
# ---------------------------------------------------------------------------


def _save_cache(df: pd.DataFrame) -> None:
    """Persist the price DataFrame to disk."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "cached_at": datetime.now(timezone.utc).isoformat(),
        "prices": [
            {"utc_time": row["utc_time"].isoformat(), "price": row["price"]}
            for _, row in df.iterrows()
        ],
    }
    with open(CACHE_PATH, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)


def _load_cache() -> pd.DataFrame | None:
    """Load cached prices from disk.  Returns ``None`` if missing or corrupt."""
    if not CACHE_PATH.exists():
        return None
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, OSError):
        return None

    records = _parse_api_timestamps(
        [[entry["utc_time"], entry["price"]] for entry in data.get("prices", [])]
    )
    return _build_df(records) if records else None


# ---------------------------------------------------------------------------
# Public entry-point
# ---------------------------------------------------------------------------


def fetch_vic1_prices(history_hours: int = 12) -> tuple[pd.DataFrame, str]:
    """Return the latest VIC1 5-min dispatch-price history and a freshness status.

    Status is ``"live"`` | ``"stale"`` | ``"error"``.
    The DataFrame has columns ``utc_time`` and ``price``.
    """
    # Use the raw current time as the API end-date (not aligned) so the
    # query naturally extends past the dispatch-interval boundary, avoiding
    # race conditions with AEMO's price-publishing delay.
    now_raw = datetime.now(timezone.utc)
    start = align_to_interval() - timedelta(hours=history_hours)

    hist_df = _fetch_from_api(start, now_raw)

    if hist_df is not None and len(hist_df) > 0:
        _save_cache(hist_df)
        return hist_df, "live"

    cached = _load_cache()
    if cached is not None:
        return cached, "stale"

    return pd.DataFrame(columns=["utc_time", "price"]), "error"
