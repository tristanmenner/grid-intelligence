"""
VIC1 spot-price data-access layer for the BESS Dispatch Engine.

Three-tier fallback:
  1. Live   — OpenElectricity API v4 (AEMO 5-min dispatch prices)
  2. Stale  — cached JSON from the last successful fetch
  3. Offline — synthetic random-walk mock data (last resort)
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from zoneinfo import ZoneInfo

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
OPENELECTRICITY_TOKEN = "oe_16VjxavFWhJp1a3dP5jaoF"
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


def _daily_pattern(t: datetime) -> float:
    """Three-component daily VIC1 price curve: morning peak, evening peak, solar dip."""
    local = t.replace(tzinfo=timezone.utc).astimezone(AEST)
    hour = local.hour + local.minute / 60.0
    base = 65.0
    base += 30 * np.exp(-((hour - 7.5) ** 2) / 8)   # morning peak
    base += 40 * np.exp(-((hour - 17.5) ** 2) / 6)   # evening peak
    base -= 10 * np.exp(-((hour - 12.5) ** 2) / 12)  # solar trough
    return base


# ---------------------------------------------------------------------------
# Synthetic price generator
# ---------------------------------------------------------------------------


def _synthetic_prices(
    intervals: int,
    start_offset: int,
    last_price: float | None = None,
    seed: int = 42,
) -> pd.DataFrame:
    """Generate synthetic prices using mean-reverting AR(1) to the daily pattern.

    Args:
        intervals:     Number of 5-min intervals to generate.
        start_offset:  Offset from the aligned dispatch boundary in 5-min steps
                       (negative = history, 0 = forecast).
        last_price:    If given, the AR walk starts from this value; otherwise
                       seeded from the daily pattern.
        seed:          RNG seed.
    """
    rng = np.random.RandomState(seed)
    now = align_to_interval()
    times = [now + timedelta(minutes=(start_offset + i) * 5) for i in range(intervals)]

    prices = []
    prev = last_price if last_price is not None else _daily_pattern(times[0]) + rng.normal(0, 5)

    for i, t in enumerate(times):
        pattern = _daily_pattern(t)
        reversion = 0.05 * (pattern - prev)
        noise = rng.normal(0, 3 + i * 0.08)
        prev = max(-10.0, prev + reversion + noise)
        prices.append(round(prev, 2))

    return pd.DataFrame({"utc_time": times, "price": prices})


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


def fetch_vic1_prices(
    history_hours: int = 12,
    forecast_hours: int = 12,
) -> tuple[pd.DataFrame, str]:
    """Return a combined history + forecast price DataFrame and a freshness status.

    Status is ``"live"`` | ``"stale"`` | ``"offline"``.
    The DataFrame has columns ``utc_time``, ``price``, ``is_forecast``.
    """
    # Use the raw current time as the API end-date (not aligned) so the
    # query naturally extends past the dispatch-interval boundary, avoiding
    # race conditions with AEMO's price-publishing delay.
    now_raw = datetime.now(timezone.utc)
    start = align_to_interval() - timedelta(hours=history_hours)

    hist_df = _fetch_from_api(start, now_raw)

    if hist_df is not None and len(hist_df) > 0:
        _save_cache(hist_df)
        status = "live"
    else:
        cached = _load_cache()
        if cached is not None:
            hist_df, status = cached, "stale"
        else:
            hist_df = _synthetic_prices(
                intervals=history_hours * 12,
                start_offset=-history_hours * 12,
                seed=99,
            )
            status = "offline"

    hist_df = hist_df.copy()
    hist_df["is_forecast"] = False

    last = hist_df["price"].iloc[-1] if len(hist_df) > 0 else 75.0
    fcst_df = _synthetic_prices(
        intervals=forecast_hours * 12,
        start_offset=0,
        last_price=last,
        seed=42,
    )
    fcst_df["is_forecast"] = True

    combined = pd.concat([hist_df, fcst_df], ignore_index=True)
    return combined, status
