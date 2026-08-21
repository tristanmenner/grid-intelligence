# Live Price Integration Plan

## Status: Ready to execute (blocked by Plan Mode)

## 1. Delete unused files (done ✓)

Removed: `opennem_parser.py`, `OPENNEM.py`, `facility_query.py`

## 2. Create `price_fetcher.py`

Complete file content below. Write to `C:\dev\grid-intelligence\price_fetcher.py`:

```python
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


def _align_to_interval(dt: datetime | None = None) -> datetime:
    """Snap *dt* to the nearest-past 5-minute dispatch boundary (UTC)."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    dt = dt.replace(second=0, microsecond=0)
    return dt - timedelta(minutes=dt.minute % 5)


def _format_api_datetime(dt: datetime) -> str:
    """Convert a UTC datetime to a **naive** AEST ISO string (required by the API)."""
    local = dt.astimezone(AEST)
    return local.replace(tzinfo=None).isoformat()


def _to_naive_utc(ts: datetime) -> datetime:
    """Normalise any timezone-aware datetime to naive UTC."""
    if ts.tzinfo is not None:
        ts = ts.astimezone(timezone.utc)
    return ts.replace(tzinfo=None)


# ---------------------------------------------------------------------------
# OpenElectricity API v4
# ---------------------------------------------------------------------------


def _fetch_from_api(start: datetime, end: datetime) -> pd.DataFrame | None:
    """Call the OpenElectricity API and return VIC1 5-min dispatch prices or None."""
    params = {
        "metrics": ["price"],
        "network_region": "VIC1",
        "date_start": _format_api_datetime(start),
        "date_end": _format_api_datetime(end),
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

    dispatch = next(
        (r for r in results if r.get("id", "").endswith(".dispatch")),
        results[0],
    )

    raw = dispatch.get("data", [])
    if not raw:
        return None

    records: list[dict] = []
    for ts_str, price in raw:
        if price is None:
            continue
        try:
            ts = datetime.fromisoformat(ts_str)
        except (ValueError, TypeError):
            continue
        records.append({
            "utc_time": _to_naive_utc(ts),
            "price": round(float(price), 2),
        })

    if not records:
        return None

    return (
        pd.DataFrame(records)
        .sort_values("utc_time")
        .drop_duplicates("utc_time")
        .reset_index(drop=True)
    )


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
    """Load cached prices from disk. Returns None if missing or corrupt."""
    if not CACHE_PATH.exists():
        return None
    try:
        with open(CACHE_PATH, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, OSError):
        return None

    records = []
    for entry in data.get("prices", []):
        try:
            ts = datetime.fromisoformat(entry["utc_time"])
        except (ValueError, TypeError):
            continue
        records.append({
            "utc_time": _to_naive_utc(ts),
            "price": entry["price"],
        })

    if not records:
        return None

    return (
        pd.DataFrame(records)
        .sort_values("utc_time")
        .drop_duplicates("utc_time")
        .reset_index(drop=True)
    )


# ---------------------------------------------------------------------------
# Synthetic fallback generators
# ---------------------------------------------------------------------------


def _generate_mock_historical(intervals: int = 144, seed: int = 99) -> pd.DataFrame:
    """Last-resort synthetic 12 h price history."""
    rng = np.random.RandomState(seed)
    now = _align_to_interval()
    times = [now + timedelta(minutes=(i - intervals) * 5) for i in range(intervals)]

    prices: list[float] = []
    for i, t in enumerate(times):
        local = t.astimezone(AEST)
        hour = local.hour + local.minute / 60.0

        pattern = 65.0
        pattern += 30 * np.exp(-((hour - 7.5) ** 2) / 8)
        pattern += 40 * np.exp(-((hour - 17.5) ** 2) / 6)
        pattern -= 10 * np.exp(-((hour - 12.5) ** 2) / 12)

        if i == 0:
            price = pattern + rng.normal(0, 5)
        else:
            reversion = 0.05 * (pattern - prices[-1])
            shock = rng.normal(0, 3)
            price = prices[-1] + reversion + shock

        prices.append(max(-10.0, round(price, 2)))

    return pd.DataFrame({"utc_time": times, "price": prices})


def _generate_forecast_prices(
    last_price: float,
    forecast_intervals: int = 144,
    seed: int = 42,
) -> pd.DataFrame:
    """Generate 12 h synthetic predictions from the last known price."""
    rng = np.random.RandomState(seed)
    now = _align_to_interval()
    times = [now + timedelta(minutes=i * 5) for i in range(forecast_intervals)]

    prices = []
    prev = last_price
    for i, t in enumerate(times):
        local = t.astimezone(AEST)
        hour = local.hour + local.minute / 60.0

        pattern = 65.0
        pattern += 30 * np.exp(-((hour - 7.5) ** 2) / 8)
        pattern += 40 * np.exp(-((hour - 17.5) ** 2) / 6)
        pattern -= 10 * np.exp(-((hour - 12.5) ** 2) / 12)

        reversion = 0.05 * (pattern - prev)
        uncertainty = rng.normal(0, (i + 1) * 0.08)
        prev = max(-10.0, prev + reversion + uncertainty)
        prices.append(round(prev, 2))

    return pd.DataFrame({"utc_time": times, "price": prices})


# ---------------------------------------------------------------------------
# Fallback orchestration
# ---------------------------------------------------------------------------


def _load_fallback() -> tuple[pd.DataFrame, str]:
    """Try cache → mock.  Returns (DataFrame, status_str)."""
    cached = _load_cache()
    if cached is not None:
        return cached, "stale"
    return _generate_mock_historical(), "offline"


# ---------------------------------------------------------------------------
# Public entry-point
# ---------------------------------------------------------------------------


def fetch_vic1_prices(
    history_hours: int = 12,
    forecast_hours: int = 12,
) -> tuple[pd.DataFrame, str]:
    """Return combined history + forecast DataFrame and freshness status.

    Status: "live" | "stale" | "offline"
    DataFrame columns: utc_time, price, is_forecast
    """
    now = _align_to_interval()
    start = now - timedelta(hours=history_hours)

    hist_df = _fetch_from_api(start, now)

    if hist_df is not None and len(hist_df) > 0:
        _save_cache(hist_df)
        status = "live"
    else:
        hist_df, status = _load_fallback()

    hist_df["is_forecast"] = False

    last_price = hist_df["price"].iloc[-1] if len(hist_df) > 0 else 75.0
    fcst_intervals = forecast_hours * 12
    fcst_df = _generate_forecast_prices(last_price, forecast_intervals=fcst_intervals)
    fcst_df["is_forecast"] = True

    combined = pd.concat([hist_df, fcst_df], ignore_index=True)
    return combined, status
```

## 3. Modify `app.py` — targeted edits

### 3a. Add import (after the existing `from zoneinfo import ZoneInfo` line, ~line 19)

Add:
```python
from price_fetcher import fetch_vic1_prices
```

### 3b. Remove the `generate_price_series()` function entirely (lines ~50-102)

Delete the old function — it exists from `def generate_price_series(...)` through its final `return pd.DataFrame(...)`.

### 3c. In `main()`, replace the data-generation call (line ~479)

**BEFORE:**
```python
    price_df = generate_price_series()
```

**AFTER:**
```python
    price_df, data_status = fetch_vic1_prices(history_hours=12)
```

### 3d. Update the `render_live_state()` call to pass `data_status` (lines ~517-519)

**BEFORE:**
```python
    render_live_state(
        current_price, prev_price, current_soc, current_action,
        dispatch_time, market_volatile,
    )
```

**AFTER:**
```python
    render_live_state(
        current_price, prev_price, current_soc, current_action,
        dispatch_time, market_volatile, data_status,
    )
```

### 3e. Update `render_live_state()` signature (line ~217)

**BEFORE:**
```python
def render_live_state(
    current_price: float,
    prev_price: float,
    soc: float,
    status: str,
    dispatch_time: datetime,
    market_volatile: bool,
) -> None:
```

**AFTER:**
```python
def render_live_state(
    current_price: float,
    prev_price: float,
    soc: float,
    status: str,
    dispatch_time: datetime,
    market_volatile: bool,
    data_status: str = "live",
) -> None:
```

### 3f. In `render_live_state()`, add freshness indicator in column 3 (after the timestamp metric, ~line 251)

Replace this block:
```python
        if market_volatile:
            st.warning("Volatile market")
        else:
            st.info("Normal trading")
```

With:
```python
        if data_status == "stale":
            st.warning("Stale — using cached data")
        elif data_status == "offline":
            st.warning("Offline — synthetic data")
        else:
            st.caption("Live — AEMO via OpenElectricity")

        if market_volatile:
            st.warning("Volatile market")
        else:
            st.info("Normal trading")
```

## 4. Add `data/` to `.gitignore`

Append this line to `C:\dev\grid-intelligence\.gitignore`:
```
data/
```

## 5. Verification

After all edits, run:
```
python -c "import ast; ast.parse(open('app.py').read()); print('app.py OK')"
python -c "import ast; ast.parse(open('price_fetcher.py').read()); print('price_fetcher.py OK')"
python -c "from price_fetcher import fetch_vic1_prices; df, s = fetch_vic1_prices(); print(f'Status={s}, rows={len(df)}')"
streamlit run app.py
```
