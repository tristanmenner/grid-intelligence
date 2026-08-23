"""
SODIUM BATTERIES AUSTRALIA — BESS Control-Room Dashboard
========================================================
A high-fidelity, NON-FUNCTIONAL monitoring prototype for a micro-grid Battery
Energy Storage System (BESS), built for a Monday engineering "show and tell".

Physical system being *simulated* (no Modbus / serial / live control):
    - 38.8 kWh Sodium-ion (Na-ion) pack: 16 x 2.425 kWh modules in parallel,
      each a 16S1P 50 Ah string at 48.5 V nominal (~3.03 V per cell).
    - ~6.5 kW continuous inverter/charger (c/6 max C-rate => ~134 A limit).
    - Operating temperature -30 °C to +80 °C.
    - An Energy Management System (EMS) performing tariff arbitrage against the
      Australian NEM (VIC1) spot market.

Design language
    - Flat, high-contrast, industrial control-room look (no skeuomorphism).
    - Near-black background (#0a0f0a) with glowing sodium-green accents
      (#00ff9d), matching the "Sodium Batteries Australia" brand.
    - Amber/red are reserved exclusively for FAULT states (cell imbalance).

Data model
    - Battery telemetry is synthetic (Pandas/NumPy) and reacts to the sidebar
      sliders, EXCEPT the VIC1 spot price, which is the real live price fetched
      via `fetch_vic1_prices()` (OpenElectricity API -> JSON cache).
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

# Reuse the existing VIC1 spot-price data layer (live -> cache).
from price_fetcher import fetch_vic1_prices

# ---------------------------------------------------------------------------
# 1. THEME TOKENS  (single source of truth for the black + green look)
# ---------------------------------------------------------------------------
BG            = "#0a0f0a"                 # page / near-black background
PANEL         = "#101712"                 # slightly lighter card/tile fill
PANEL_BORDER  = "rgba(0, 255, 157, 0.10)" # subtle green card outline
GREEN         = "#00ff9d"                 # active sodium-green (traces, LEDs)
GREEN_DIM     = "#2f7a58"                 # muted green (secondary fills)
MUTED         = "#7fa88f"                 # labels / secondary text
TEXT          = "#e8f7ec"                 # primary text
TRACK         = "#1a241c"                 # empty gauge / donut track
AMBER         = "#ffb020"                 # fault accent (limits)
RED           = "#ff3b3b"                 # hard fault (imbalance)

# ---------------------------------------------------------------------------
# 2. SYSTEM CONSTANTS  (hardware limits of the simulated rig)
# ---------------------------------------------------------------------------
AEST = ZoneInfo("Australia/Sydney")

N_MODULES             = 16      # parallel modules (2.425 kWh each)
N_CELLS               = 16      # 16S per module
NOMINAL_CELL_V        = 3.03    # Na-ion nominal (~48.5 V / 16S)
PACK_NOMINAL_V        = 48.5    # 48.5 V nominal
NOMINAL_CAPACITY_KWH  = 38.8    # 38.8 kWh (16 x 2.425 kWh)
MODULE_CAPACITY_AH    = 50.0    # 16S1P 50 Ah per module
OP_TEMP_MIN_C         = -30.0   # operating temperature range
OP_TEMP_MAX_C         = 80.0
CHARGE_LIMIT_A        = 134.0   # ~6.5 kW / 48.5 V (c/6 of 800 Ah)
DISCHARGE_LIMIT_A     = 134.0   # ~6.5 kW / 48.5 V (c/6 of 800 Ah)
MAX_POWER_W           = 6500.0  # ~6.5 kW continuous output / EMS slider range
DVCC_CHARGE_CAP_W     = 5000.0  # DVCC hardware clamp: max charge power
DVCC_DISCHARGE_CAP_W  = -2000.0 # DVCC hardware clamp: max discharge power
FAULT_CELL_INDEX      = 7       # zero-based index of "Cell 8"
FAULT_CELL_V          = 3.66    # voltage Cell 8 spikes to on fault

# Placeholder 7-day energy telemetry: ~6 h charge + 6 h discharge per day.
ENERGY_CHARGED_7D_KWH    = 273.0  # 6.5 kW x 6 h/day x 7 days
ENERGY_DISCHARGED_7D_KWH = 269.0  # a few kWh less than charged


# ---------------------------------------------------------------------------
# 3. STREAMLIT PAGE CONFIG
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="Sodium Batteries Australia — BESS",
    #page_icon="🔋",
    layout="wide",
    initial_sidebar_state="expanded",
)


# ---------------------------------------------------------------------------
# 4. GLOBAL CSS  (industrial dark theme + rounded-card primitives)
# ---------------------------------------------------------------------------
def inject_css() -> None:
    """Inject the black/green control-room stylesheet once at startup."""
    st.markdown(
        """
        <style>
        /* ---- Streamlit chrome ---- */
        :root {
            --primary-color: #00ff9d;
            --background-color: #0a0f0a;
            --secondary-background-color: #101712;
            --text-color: #e8f7ec;
        }
        html, body, [data-testid="stAppViewContainer"] {
            background-color: #0a0f0a;
            color: #e8f7ec;
        }
        [data-testid="stHeader"] { background: transparent; }
        [data-testid="stSidebar"] {
            background-color: #0c130c;
            border-right: 1px solid rgba(0, 255, 157, 0.12);
        }
        [data-testid="stSidebar"] * { color: #e8f7ec; }
        .block-container { padding-top: 1.5rem; }

        /* ---- Title bar ---- */
        .titlebar {
            display: flex; justify-content: space-between; align-items: center;
            padding: 4px 4px 16px 4px;
            border-bottom: 1px solid rgba(0, 255, 157, 0.12);
            margin-bottom: 18px;
        }
        .brand {
            font-size: 1.55rem; font-weight: 800; letter-spacing: 0.08em;
            color: #00ff9d;
        }
        .subtitle { color: #7fa88f; font-size: 0.85rem; letter-spacing: 0.05em; }
        .clock {
            color: #7fa88f; font-size: 0.85rem; text-align: right;
            font-family: ui-monospace, 'Cascadia Mono', Consolas, monospace;
        }

        /* ---- Global state banner ---- */
        .state-banner {
            display: flex; align-items: center; gap: 18px;
            background: #101712; border: 1px solid rgba(0,255,157,0.10);
            border-radius: 12px; padding: 14px 20px;
        }
        .state-label {
            color: #7fa88f; font-size: 0.72rem; letter-spacing: 0.2em;
            text-transform: uppercase;
        }
        .state-value { font-size: 2.4rem; font-weight: 800; letter-spacing: 0.03em; }

        /* ---- Green status LEDs ---- */
        .led-row { display: flex; gap: 10px; justify-content: flex-end; flex-wrap: wrap; }
        .led-pill {
            display: inline-flex; align-items: center; gap: 9px;
            background: #101712; border: 1px solid rgba(0,255,157,0.10);
            border-radius: 999px; padding: 9px 16px;
            color: #7fa88f; font-size: 0.85rem;
        }
        .led {
            width: 11px; height: 11px; border-radius: 50%;
            background: #00ff9d; box-shadow: 0 0 10px 2px rgba(0,255,157,0.65);
        }

        /* ---- Metric / KPI cards ---- */
        .kpi-card {
            background: #101712; border: 1px solid rgba(0,255,157,0.10);
            border-radius: 12px; padding: 14px 16px; margin-bottom: 10px;
        }
        .kpi-label {
            color: #7fa88f; font-size: 0.7rem; letter-spacing: 0.14em;
            text-transform: uppercase;
        }
        .kpi-value {
            color: #00ff9d; font-size: 1.65rem; font-weight: 700;
            font-family: ui-monospace, 'Cascadia Mono', Consolas, monospace;
            line-height: 1.15;
        }
        .kpi-sub { color: #4c8a6b; font-size: 0.8rem; margin-top: 2px; }

        /* ---- KPI table ---- */
        .kpi-table { width: 100%; border-collapse: collapse; }
        .kpi-table td {
            color: #7fa88f; font-size: 0.85rem; padding: 9px 4px;
            border-bottom: 1px solid rgba(0,255,157,0.08);
        }
        .kpi-table td.val {
            text-align: right; color: #00ff9d; font-weight: 700;
            font-family: ui-monospace, 'Cascadia Mono', Consolas, monospace;
        }

        /* ---- Static active-limits strip ---- */
        .limits {
            background: #0c130c; border: 1px solid rgba(0,255,157,0.10);
            border-radius: 10px; padding: 10px 14px; margin-top: 4px;
            color: #7fa88f; font-size: 0.82rem;
            font-family: ui-monospace, 'Cascadia Mono', Consolas, monospace;
        }
        .limits b { color: #00ff9d; }

        /* ---- Explainer plaque (bottom-right) ---- */
        .plaque {
            background: #101712; border-left: 3px solid #00ff9d;
            border-radius: 8px; padding: 12px 16px; margin-top: 8px;
            color: #9dc0a8; font-size: 0.8rem; line-height: 1.55;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# 5. PRESENTER SIDEBAR  (drives every reactive element on the page)
# ---------------------------------------------------------------------------
def render_sidebar() -> dict:
    """Collect all presenter controls. Returns a dict of their values."""
    st.sidebar.markdown("### Presenter Tools")
    st.sidebar.caption("Drag these live to drive the simulated telemetry.")

    commanded_power = st.sidebar.slider(
        "EMS Commanded Power (W)", -MAX_POWER_W, MAX_POWER_W, 0.0, 50.0
    )
    soc = st.sidebar.slider("Pack State of Charge (%)", 0.0, 100.0, 62.0, 1.0)

    st.sidebar.divider()
    inject_fault = st.sidebar.toggle("Inject Cell Imbalance Fault", value=False)
    dvcc_clamp = st.sidebar.toggle("Simulate DVCC Hardware Clamp", value=False)

    return {
        "commanded": commanded_power,
        "soc": soc,
        "inject_fault": inject_fault,
        "dvcc_clamp": dvcc_clamp,
    }


# ---------------------------------------------------------------------------
# 6. CORE LOGIC  (state machine + hardware-clamp rule)
# ---------------------------------------------------------------------------
def resolve_state(commanded: float, inject_fault: bool) -> str:
    """Global system state derived from the sidebar controls.

    Priority order:
        1. A cell-imbalance fault always wins -> FAULT.
        2. Otherwise the sign of the EMS command decides charge vs discharge.
    """
    if inject_fault:
        return "FAULT"
    if commanded > 0:
        return "CHARGE (GRID)"
    if commanded < 0:
        return "DISCHARGE (SUPPORT)"
    return "STANDBY"


def resolve_actual_power(commanded: float, dvcc_clamp: bool) -> float:
    """Apply the Victron DVCC hardware clamp to the commanded power.

    When DVCC is active the inverter can never exceed:
        - 5000 W  when charging (positive commanded power)
        - 2000 W  when discharging (negative commanded power)
    regardless of what the EMS is asking for.
    """
    actual = commanded
    if dvcc_clamp:
        if commanded > 0:
            actual = min(commanded, DVCC_CHARGE_CAP_W)
        else:
            actual = max(commanded, DVCC_DISCHARGE_CAP_W)
    return actual


# ---------------------------------------------------------------------------
# 7. SYNTHETIC TELEMETRY GENERATORS  (NumPy / Pandas — no I/O)
# ---------------------------------------------------------------------------
def cell_voltages(inject_fault: bool, seed: int = 7) -> np.ndarray:
    """16 cell voltages ~3.03 V nominal with small noise.

    On fault, Cell 8 (index 7) is driven to 3.66 V to emulate a bad cell.
    """
    rng = np.random.RandomState(seed)
    volts = NOMINAL_CELL_V + rng.normal(0.0, 0.02, N_CELLS)
    if inject_fault:
        volts[FAULT_CELL_INDEX] = FAULT_CELL_V
    return np.clip(volts, 2.8, 4.0)


def ems_soc(bms_soc: float) -> float:
    """EMS re-computes SOC from coulomb counting, drifting 2-3% vs the BMS."""
    offset = 2.5  # deterministic ~2.5% divergence for realism
    return float(max(0.0, min(100.0, bms_soc + offset)))


def _to_aest_naive(dt: datetime) -> datetime:
    """Normalise any datetime to a naive AEST datetime for chart x-axes."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(AEST).replace(tzinfo=None)


def get_spot_series() -> tuple[pd.DataFrame, str, float]:
    """Latest VIC1 5-min spot-price history from the live data layer.

    Returns ``(history_df, freshness_status, latest_price)``.
    """
    try:
        df, status = fetch_vic1_prices(history_hours=12)
    except Exception:
        df, status = pd.DataFrame(), "error"

    if df is None or len(df) == 0:
        return pd.DataFrame(columns=["utc_time", "price"]), "error", float("nan")

    hist = df.sort_values("utc_time").reset_index(drop=True)
    latest_price = float(hist["price"].iloc[-1])
    return hist, status, latest_price


def get_dispatch_series(actual_power: float, seed: int = 11) -> tuple[list[datetime], np.ndarray]:
    """Synthetic 12 h dispatch profile (positive = discharge, negative = charge).

    Uses a daily arbitrage pattern (charge overnight, discharge the evening
    peak) plus noise, with the final point ramped to the current actual power.
    """
    rng = np.random.RandomState(seed)
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    times = [now - timedelta(minutes=15 * (47 - i)) for i in range(48)]

    vals: list[float] = []
    prev = 0.0
    for t in times:
        local = t.astimezone(AEST)
        hour = local.hour + local.minute / 60.0
        pattern = (
            -700 * np.exp(-((hour - 3.0) ** 2) / 6)   # overnight charge
            + 1100 * np.exp(-((hour - 19.0) ** 2) / 5)  # evening discharge
        )
        prev = prev + 0.15 * (pattern - prev) + rng.normal(0, 120)
        vals.append(prev)

    vals_arr = np.array(vals)
    k = 4
    offset = actual_power - vals_arr[-1]
    vals_arr[-k:] += np.linspace(0.0, 1.0, k) * offset
    vals_arr[-1] = actual_power
    return times, vals_arr


def temps(seed: int = 3) -> tuple[float, float]:
    """Dummy pack + BMS temperatures (deg C)."""
    rng = np.random.RandomState(seed)
    pack = 25.0 + rng.normal(0, 0.3)
    bms = 27.0 + rng.normal(0, 0.3)
    return round(pack, 1), round(bms, 1)


# ---------------------------------------------------------------------------
# 8. PLOTLY CHART BUILDERS
# ---------------------------------------------------------------------------
def _dark_layout(fig: go.Figure, height: int) -> go.Figure:
    """Shared dark-theme styling for every Plotly figure."""
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(color=TEXT, family="Segoe UI, 'Helvetica Neue', sans-serif"),
        margin=dict(l=10, r=10, t=10, b=10),
        height=height,
    )
    fig.update_xaxes(gridcolor="rgba(127,168,143,0.12)",
                     zerolinecolor="rgba(127,168,143,0.2)")
    fig.update_yaxes(gridcolor="rgba(127,168,143,0.12)",
                     zerolinecolor="rgba(127,168,143,0.2)")
    return fig


def render_power_gauge(actual_power: float) -> go.Figure:
    """180-degree semi-circular power gauge.

    Geometry: a flat-bottom semicircle in Cartesian space.
        - left  (180 deg)  = -6.5 kW (discharge)
        - top   ( 90 deg)  =     0 kW (standby)
        - right (  0 deg)  = +6.5 kW (charge)

    The green arc grows from the top toward the current value, with a needle
    pointing at the exact operating point. Text below the centre spells out the
    operating mode ("0 kW Standby", "2 kW Discharge", "5 kW Charge", ...).
    """
    # Map power -> angle: 0 kW = top (90deg), +/-6.5 kW = right/left (0/180deg).
    theta = 90.0 - (actual_power / MAX_POWER_W) * 90.0
    theta = max(0.0, min(180.0, theta))

    # Full track arc (180 deg -> 0 deg), sampled densely for a smooth curve.
    track_angles = np.linspace(180.0, 0.0, 181)
    track_x = np.cos(np.radians(track_angles))
    track_y = np.sin(np.radians(track_angles))

    # Value arc from the top (90 deg) out to the current angle.
    n_pts = max(2, int(abs(theta - 90.0) / 1.5) + 1)
    value_angles = np.linspace(90.0, theta, n_pts)
    value_x = np.cos(np.radians(value_angles))
    value_y = np.sin(np.radians(value_angles))

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=track_x, y=track_y, mode="lines",
        line=dict(color=TRACK, width=26), hoverinfo="skip",
    ))
    fig.add_trace(go.Scatter(
        x=value_x, y=value_y, mode="lines",
        line=dict(color=GREEN, width=26), hoverinfo="skip",
    ))

    # Needle (centre -> operating point) + tip marker.
    nx, ny = math.cos(math.radians(theta)), math.sin(math.radians(theta))
    fig.add_trace(go.Scatter(
        x=[0.0, nx], y=[0.0, ny], mode="lines",
        line=dict(color=TEXT, width=3), hoverinfo="skip",
    ))
    fig.add_trace(go.Scatter(
        x=[nx], y=[ny], mode="markers",
        marker=dict(color=GREEN, size=12, line=dict(color=BG, width=2)),
        hoverinfo="skip",
    ))

    # Operating-mode wording for the bottom-centre of the arc.
    if actual_power > 0:
        mode_word = "Charge"
    elif actual_power < 0:
        mode_word = "Discharge"
    else:
        mode_word = "Standby"

    fig.update_layout(
        height=300,
        showlegend=False,
        xaxis=dict(visible=False, range=[-1.35, 1.35]),
        yaxis=dict(visible=False, range=[-0.95, 1.3], scaleanchor="x", scaleratio=1.0),
        annotations=[
            dict(x=0, y=0.14, text=f"<b>{abs(actual_power) / 1000:.2f}</b>",
                 showarrow=False, font=dict(size=44, color=GREEN)),
            dict(x=0, y=-0.14, text=f"kW · {mode_word}",
                 showarrow=False, font=dict(size=16, color=MUTED)),
            dict(x=-1.06, y=-0.16, text="DISCHARGE",
                 showarrow=False, font=dict(size=11, color=MUTED)),
            dict(x=1.06, y=-0.16, text="CHARGE",
                 showarrow=False, font=dict(size=11, color=MUTED)),
            dict(x=-1.06, y=-0.30, text="−6.5 kW",
                 showarrow=False, font=dict(size=11, color=MUTED)),
            dict(x=1.06, y=-0.30, text="+6.5 kW",
                 showarrow=False, font=dict(size=11, color=MUTED)),
        ],
    )
    return _dark_layout(fig, 300)


def render_soc_donut(soc: float, title: str) -> go.Figure:
    """'Broken donut' SOC gauge: a 270 deg arc with a bottom gap.

    - 0%   = bottom-left   (225 deg)
    - 50%  = top           ( 90 deg)
    - 100% = bottom-right  (-45 deg / 315 deg)
    The bottom gap between 0% and 100% is the 'break'.
    """
    soc = max(0.0, min(100.0, soc))

    # Track arc: 225 deg -> -45 deg (270 deg sweep over the top).
    track_angles = np.linspace(225.0, -45.0, 271)
    track_x = np.cos(np.radians(track_angles))
    track_y = np.sin(np.radians(track_angles))

    # Value arc: 225 deg -> theta, sweeping clockwise as SOC rises.
    theta = 225.0 - (soc / 100.0) * 270.0
    n_pts = max(2, int((225.0 - theta) / 1.5) + 1)
    value_angles = np.linspace(225.0, theta, n_pts)
    value_x = np.cos(np.radians(value_angles))
    value_y = np.sin(np.radians(value_angles))

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=track_x, y=track_y, mode="lines",
        line=dict(color=TRACK, width=26), hoverinfo="skip",
    ))
    fig.add_trace(go.Scatter(
        x=value_x, y=value_y, mode="lines",
        line=dict(color=GREEN, width=26), hoverinfo="skip",
    ))
    fig.add_trace(go.Scatter(
        x=[value_x[-1]], y=[value_y[-1]], mode="markers",
        marker=dict(color=GREEN, size=15, line=dict(color=BG, width=2)),
        hoverinfo="skip",
    ))

    fig.add_annotation(
        text=f"<b>{soc:.0f}%</b>", x=0, y=0.14, showarrow=False,
        font=dict(size=30, color=GREEN),
    )
    fig.update_layout(
        height=300,
        margin=dict(l=10, r=10, t=10, b=10),
        showlegend=False,
        xaxis=dict(visible=False, range=[-1.2, 1.2]),
        yaxis=dict(visible=False, range=[-0.9, 1.2], scaleanchor="x", scaleratio=1.0),
    )
    if title:
        fig.update_layout(
            title=dict(text=title, font=dict(size=13, color=MUTED), x=0.5),
            margin=dict(l=10, r=10, t=36, b=10),
        )
    fig.add_annotation(
        x=math.cos(math.radians(225.0)), y=math.sin(math.radians(225.0)) - 0.14,
        text="0%", showarrow=False, font=dict(size=11, color=MUTED),
    )
    fig.add_annotation(
        x=math.cos(math.radians(-45.0)), y=math.sin(math.radians(-45.0)) - 0.14,
        text="100%", showarrow=False, font=dict(size=11, color=MUTED),
    )
    return _dark_layout(fig, 300)


def render_cell_chart(volts: np.ndarray, inject_fault: bool) -> go.Figure:
    """16-bar cell voltage chart; Cell 8 turns red when the fault is injected."""
    colors = [GREEN] * N_CELLS
    labels = [f"C{i + 1}" for i in range(N_CELLS)]
    if inject_fault:
        colors[FAULT_CELL_INDEX] = RED
        labels[FAULT_CELL_INDEX] = "C8 ⚠"

    fig = go.Figure(go.Bar(
        x=labels, y=volts,
        marker_color=colors,
        text=[f"{v:.2f}" for v in volts],
        textposition="outside",
        textfont=dict(size=9, color=MUTED),
        hoverinfo="skip",
    ))
    fig.add_hline(y=3.65, line_dash="dash", line_color=AMBER, line_width=1,
                  annotation_text="3.65 V limit", annotation_font_color=AMBER)
    fig.update_layout(
        yaxis=dict(range=[2.9, 4.05], title="Volts"),
        xaxis=dict(title="Cell"),
        bargap=0.25,
    )
    return _dark_layout(fig, 260)


def render_price_chart(hist: pd.DataFrame, latest_price: float) -> go.Figure:
    """12 h VIC1 spot-price area chart. The final marker reflects the latest price."""
    x = [_to_aest_naive(t) for t in hist["utc_time"]]
    y = hist["price"]

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=x, y=y, mode="lines",
        line=dict(color=GREEN, width=2),
        fill="tozeroy", fillcolor="rgba(0,255,157,0.08)",
        name="Spot Price", hovertemplate="$%{y:,.2f}/MWh<extra></extra>",
    ))
    fig.add_trace(go.Scatter(
        x=[x[-1]], y=[latest_price], mode="markers",
        marker=dict(color=GREEN, size=9, line=dict(color=BG, width=2)),
        name="Now", hoverinfo="skip",
    ))
    fig.update_layout(
        yaxis=dict(title="$/MWh"),
        xaxis=dict(tickformat="%H:%M", title="AEST"),
        showlegend=False,
    )
    return _dark_layout(fig, 300)


def render_dispatch_chart(times: list[datetime], vals: np.ndarray) -> go.Figure:
    """Bidirectional 12 h dispatch area (discharge above zero, charge below)."""
    x = [_to_aest_naive(t) for t in times]
    pos = np.where(vals >= 0, vals, 0.0)
    neg = np.where(vals < 0, vals, 0.0)

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=x, y=pos, mode="lines", line=dict(color=GREEN, width=0),
        fill="tozeroy", fillcolor="rgba(0,255,157,0.30)",
        name="Discharge (revenue)", hoverinfo="skip",
    ))
    fig.add_trace(go.Scatter(
        x=x, y=neg, mode="lines", line=dict(color=GREEN_DIM, width=0),
        fill="tozeroy", fillcolor="rgba(47,122,88,0.45)",
        name="Charge", hoverinfo="skip",
    ))
    fig.add_hline(y=0, line_color=MUTED, line_width=1)
    fig.update_layout(
        yaxis=dict(title="Power (W)"),
        xaxis=dict(tickformat="%H:%M", title="AEST"),
        showlegend=False,
    )
    return _dark_layout(fig, 230)


# ---------------------------------------------------------------------------
# 9. HTML PRIMITIVES  (rounded cards, LEDs, plaques)
# ---------------------------------------------------------------------------
def metric_card(label: str, value: str, sub: str = "", accent: str = GREEN) -> None:
    """Render one rounded-rectangle KPI card."""
    sub_html = f'<div class="kpi-sub">{sub}</div>' if sub else ""
    st.markdown(
        f"""
        <div class="kpi-card">
            <div class="kpi-label">{label}</div>
            <div class="kpi-value" style="color:{accent};">{value}</div>
            {sub_html}
        </div>
        """,
        unsafe_allow_html=True,
    )


def status_led(label: str, ok: bool = True) -> None:
    """Render a green (or red) status LED pill."""
    color = GREEN if ok else RED
    st.markdown(
        f"""
        <div class="led-pill">
            <span class="led" style="background:{color}; box-shadow:0 0 10px 2px {color}66;"></span>
            <span>{label}</span>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_kpi_table(eff: float, energy: float) -> None:
    """Two-row KPI table: roundtrip efficiency + total energy cycled."""
    st.markdown(
        f"""
        <table class="kpi-table">
            <tr><td>Roundtrip Efficiency</td><td class="val">{eff:.0f}%</td></tr>
            <tr><td>Total Energy Cycled</td><td class="val">{energy:.1f} kWh</td></tr>
        </table>
        """,
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# 10. RENDER LAYERS
# ---------------------------------------------------------------------------
def render_titlebar() -> None:
    """Top brand bar with a render-time AEST clock."""
    now = datetime.now(AEST).strftime("%a %d %b %Y · %H:%M:%S AEST")
    st.markdown(
        f"""
        <div class="titlebar">
            <div>
                <div class="brand">SODIUM BATTERIES AUSTRALIA</div>
                <div class="subtitle">48.5V Na-ion C&I Demonstrator</div>
            </div>
            <div class="clock">{now}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_status_row(state: str) -> None:
    """Header row: big global-state banner + three comms status LEDs."""
    state_colors = {
        "FAULT": RED,
        "STANDBY": MUTED,
        "CHARGE (GRID)": GREEN,
        "DISCHARGE (SUPPORT)": GREEN,
    }
    color = state_colors.get(state, GREEN)

    left, right = st.columns([3, 2])
    with left:
        st.markdown(
            f"""
            <div class="state-banner">
                <div>
                    <div class="state-label">Global State</div>
                    <div class="state-value" style="color:{color};">{state}</div>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
    with right:
        st.markdown('<div class="led-row">', unsafe_allow_html=True)
        status_led("BMS Comms")
        status_led("Cerbo Comms")
        status_led("AEMO API")
        st.markdown("</div>", unsafe_allow_html=True)


def render_power_column(actual: float) -> None:
    """Column 1 — Power Topology (gauge + 7-day energy cards)."""
    st.markdown("#### Power (Inverter)")
    st.plotly_chart(render_power_gauge(actual), width="stretch")

    c1, c2 = st.columns(2)
    with c1:
        metric_card("Energy Charged (Last 7 Days)",
                    f"{ENERGY_CHARGED_7D_KWH:.1f} kWh")
    with c2:
        metric_card("Energy Discharged (Last 7 Days)",
                    f"{ENERGY_DISCHARGED_7D_KWH:.1f} kWh")


def render_battery_column(soc: float, inject_fault: bool) -> None:
    """Column 2 — Battery Diagnostics (SOC donut, cells, temps, limits)."""
    st.markdown("#### State of Charge")

    st.plotly_chart(render_soc_donut(soc, ""), width="stretch")
    energy_level = NOMINAL_CAPACITY_KWH * soc / 100.0
    metric_card("Current Level", f"{energy_level:.1f} kWh / {NOMINAL_CAPACITY_KWH:.1f}kWh")

    st.plotly_chart(
        render_cell_chart(cell_voltages(inject_fault), inject_fault),
        width="stretch",
    )

    pack_t, bms_t = temps()
    t1, t2 = st.columns(2)
    with t1:
        metric_card("Pack Temp", f"{pack_t:.1f} °C")
    with t2:
        metric_card("BMS Temp", f"{bms_t:.1f} °C")

    st.markdown(
        f"""
        <div class="limits">
            ACTIVE LIMITS — <b>Charge Limit: {CHARGE_LIMIT_A:.0f} A</b>
            &nbsp;|&nbsp; <b>Discharge Limit: {DISCHARGE_LIMIT_A:.0f} A</b>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.markdown(
        f"""
        <div class="limits">
            PACK SPEC — <b>{NOMINAL_CAPACITY_KWH:.1f} kWh</b>
            &nbsp;|&nbsp; <b>{PACK_NOMINAL_V:.1f} V</b> ({N_MODULES} x 2.425 kWh)
            &nbsp;|&nbsp; <b>{OP_TEMP_MIN_C:.0f}…{OP_TEMP_MAX_C:.0f} °C</b>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_market_column(actual_power: float, energy: float, eff: float) -> None:
    """Column 3 — Market & Dispatch (spot price, dispatch, revenue, KPIs)."""
    st.markdown("#### Market & Dispatch")

    hist, status, latest_price = get_spot_series()

    if hist.empty:
        st.caption("UNAVAILABLE — no live or cached price data")
    else:
        st.plotly_chart(render_price_chart(hist, latest_price), width="stretch")

        p1, p2 = st.columns(2)
        with p1:
            metric_card("Spot Price", f"${latest_price:,.2f} /MWh")
        with p2:
            metric_card("Cumulative Revenue", f"${14.50 + latest_price * 0.005:,.2f}",
                        accent=GREEN)

        freshness = {
            "live": "LIVE — AEMO via OpenElectricity",
            "stale": "STALE — cached data",
            "error": "ERROR — no data available",
        }.get(status, status)
        st.caption(freshness)

    times, vals = get_dispatch_series(actual_power)
    st.plotly_chart(render_dispatch_chart(times, vals), width="stretch")

    render_kpi_table(eff, energy)

    st.markdown(
        """
        <div class="plaque">
            Spot price is live AEMO data; battery telemetry is simulated.
        </div>
        """,
        unsafe_allow_html=True,
    )


# ---------------------------------------------------------------------------
# 11. MAIN
# ---------------------------------------------------------------------------
def main() -> None:
    inject_css()
    controls = render_sidebar()

    # Derive the single source-of-truth operating point from the controls.
    state = resolve_state(controls["commanded"], controls["inject_fault"])
    actual_power = resolve_actual_power(controls["commanded"], controls["dvcc_clamp"])

    render_titlebar()
    render_status_row(state)

    st.markdown("<br>", unsafe_allow_html=True)

    col1, col2, col3 = st.columns([1, 1, 1], gap="medium")

    with col1:
        render_power_column(actual_power)

    with col2:
        render_battery_column(controls["soc"], controls["inject_fault"])

    with col3:
        # Dummy roundtrip efficiency + energy-cycled figures (slightly reactive).
        energy = round(3.2 + abs(actual_power) / MAX_POWER_W * 1.8, 1)
        eff = 88.0
        render_market_column(actual_power, energy, eff)


if __name__ == "__main__":
    main()
