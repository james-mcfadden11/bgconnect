"""Build the modeling dataset: one row per 5 minutes, in memory.

Nothing is written to disk (ADR-002). Other pipeline steps call build() to get a
fresh dataset; running this module prints its coverage.

Row timestamps are bin END times (UTC). Row t summarises the interval
(t-5min, t], so every column in a row is known at time t. Forecast targets are
read from later rows; nothing in a row looks ahead.

Usage:
    python -m pipeline.dataset --start 2026-02-21 [--end 2026-10-31] [--no-garmin]
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timezone
from typing import Any

import numpy as np
import pandas as pd

from connectors.garmin import GarminConnector
from connectors.nightscout import NightscoutConnector
from pipeline import insulin, sources
from pipeline.config import GRID, STEP_MINUTES, USER_ID
from pipeline.settings import ProfileTimeline

log = logging.getLogger(__name__)

# A basal rate is assumed to keep running until the next rate event, as long as
# that event arrives within this window. Longer silences mean missing pump data.
MAX_BASAL_HOLD = pd.Timedelta(minutes=30)
# Last CGM reading is carried forward at most this many empty bins (causal only).
BG_CARRY_BINS = 1


def make_grid(start: pd.Timestamp, end: pd.Timestamp) -> pd.DatetimeIndex:
    return pd.date_range(start.ceil(GRID), end.floor(GRID), freq=GRID, tz="UTC", name="time")


def _to_utc(values: Any) -> pd.Series:
    return pd.to_datetime(pd.Series(values), utc=True, format="ISO8601")


def bin_events(times: pd.Series, values: pd.Series, grid: pd.DatetimeIndex, how: str = "sum") -> pd.Series:
    """Aggregate point events into (t-5, t] bins labelled by t."""
    if len(times) == 0:
        return pd.Series(0.0 if how == "sum" else np.nan, index=grid)
    s = pd.Series(np.asarray(values, dtype=float), index=pd.DatetimeIndex(times))
    s = s[(s.index > grid[0] - pd.Timedelta(GRID)) & (s.index <= grid[-1])]
    binned = s.resample(GRID, label="right", closed="right", origin=grid[0]).agg(how)
    filled = binned.reindex(grid)
    return filled.fillna(0.0) if how == "sum" else filled


# -----------------------------------------------------------------------------
# Glucose
# -----------------------------------------------------------------------------


def glucose_frame(entries: list[dict], grid: pd.DatetimeIndex) -> pd.DataFrame:
    """Last CGM reading in each bin.

    The same sensor can reach Nightscout twice (Dexcom Share and the pump via
    tconnectsync). The uploader with the most readings is used as the primary
    source; the others only fill bins it missed.
    """
    df = pd.DataFrame([
        {"t": r.timestamp, "bg": r.value_mgdl, "device": e.get("device", "unknown")}
        for e in entries if e.get("sgv")
        for r in [NightscoutConnector._normalize_glucose(e, USER_ID)]
    ])
    if df.empty:
        return pd.DataFrame({"bg": np.nan, "bg_source": None}, index=grid)
    bg = pd.Series(np.nan, index=grid)
    source = pd.Series(None, index=grid, dtype=object)
    for device in df["device"].value_counts().index:
        d = df[df["device"] == device].drop_duplicates("t").sort_values("t")
        last = bin_events(d["t"], d["bg"], grid, how="last")
        fill = bg.isna() & last.notna()
        bg[fill] = last[fill]
        source[fill] = device
    carried = bg.isna() & bg.ffill(limit=BG_CARRY_BINS).notna()
    source[carried] = "carried"
    return pd.DataFrame({"bg": bg.ffill(limit=BG_CARRY_BINS), "bg_source": source})


# -----------------------------------------------------------------------------
# Insulin
# -----------------------------------------------------------------------------


def basal_delivered(temp_basals: pd.DataFrame, grid: pd.DatetimeIndex) -> pd.Series:
    """Units of basal delivered in each bin, from pump rate-change events.

    temp_basals has columns t (UTC), rate (U/hr), duration (min). Control-IQ
    logs a rate roughly every 5 minutes; the rate runs until the next event.
    Bins not covered by a known rate are NaN.
    """
    tb = temp_basals.sort_values("t").drop_duplicates("t", keep="last").reset_index(drop=True)
    minutes = pd.date_range(grid[0] - pd.Timedelta(GRID), grid[-1], freq="1min", inclusive="left", tz="UTC")
    rate = np.full(len(minutes), np.nan)
    if not tb.empty:
        nxt = tb["t"].shift(-1)
        own_end = tb["t"] + pd.to_timedelta(tb["duration"].fillna(0).clip(lower=STEP_MINUTES), unit="min")
        # Next event soon enough: rate runs until it. Otherwise only the event's
        # own duration is known, and the rest of the silence is unknown.
        capped = pd.concat([own_end, nxt.fillna(own_end)], axis=1).min(axis=1)
        end = pd.DatetimeIndex(nxt.where((nxt - tb["t"]) <= MAX_BASAL_HOLD, capped))
        idx = tb["t"].searchsorted(minutes, side="right") - 1
        valid = idx >= 0
        safe = np.where(valid, idx, 0)
        covered = valid & (minutes < end[safe])
        rate[covered] = tb["rate"].to_numpy()[safe[covered]]
    per_minute = pd.Series(rate / 60.0, index=minutes)
    # Minute m delivers during [m, m+1); bin labelled t holds minutes t-5 .. t-1.
    units = per_minute.resample(GRID, label="right", closed="left", origin=grid[0]).sum(min_count=STEP_MINUTES)
    return units.reindex(grid)


def insulin_frame(treatments: list[dict], grid: pd.DatetimeIndex) -> pd.DataFrame:
    boluses = [
        NightscoutConnector._normalize_bolus(t, USER_ID)
        for t in treatments
        if t.get("eventType") in NightscoutConnector.BOLUS_EVENT_TYPES and t.get("insulin")
    ]
    bolus = bin_events(pd.Series([b.timestamp for b in boluses], dtype="datetime64[ns, UTC]"),
                       pd.Series([b.units for b in boluses], dtype=float), grid)
    tb_rows = [
        {"t": d.timestamp, "rate": d.units, "duration": d.duration_minutes or 0}
        for t in treatments
        if t.get("eventType") in NightscoutConnector.TEMP_BASAL_EVENT_TYPES
        and (d := NightscoutConnector._normalize_temp_basal(t, USER_ID)) is not None
    ]
    tb = pd.DataFrame(tb_rows, columns=["t", "rate", "duration"])
    tb["t"] = pd.to_datetime(tb["t"], utc=True)
    basal = basal_delivered(tb, grid)
    return pd.DataFrame({"bolus_u": bolus, "basal_u": basal, "insulin_u": bolus + basal})


def carbs_frame(treatments: list[dict], grid: pd.DatetimeIndex) -> pd.Series:
    carbs = [
        NightscoutConnector._normalize_carb(t, USER_ID)
        for t in treatments
        if t.get("carbs") and float(t["carbs"]) > 0
    ]
    return bin_events(pd.Series([c.timestamp for c in carbs], dtype="datetime64[ns, UTC]"),
                      pd.Series([c.carbs_grams for c in carbs], dtype=float), grid)


# -----------------------------------------------------------------------------
# Pump events and context
# -----------------------------------------------------------------------------


def _event_times(treatments: list[dict], event_types: set[str]) -> pd.Series:
    times = [t["created_at"] for t in treatments if t.get("eventType") in event_types]
    return _to_utc(times).sort_values().reset_index(drop=True) if times else pd.Series([], dtype="datetime64[ns, UTC]")


def hours_since(events: pd.Series, grid: pd.DatetimeIndex) -> pd.Series:
    """Hours since the most recent event at or before each row (NaN if none)."""
    if events.empty:
        return pd.Series(np.nan, index=grid)
    ev = pd.DatetimeIndex(events)
    idx = ev.searchsorted(grid, side="right") - 1
    last = pd.Series(ev[np.maximum(idx, 0)], index=grid).where(idx >= 0)
    return (pd.Series(grid, index=grid) - last).dt.total_seconds() / 3600


def interval_flag(starts: pd.Series, durations_min: pd.Series, grid: pd.DatetimeIndex) -> pd.Series:
    flag = pd.Series(False, index=grid)
    for s, d in zip(starts, durations_min):
        if pd.notna(d) and d > 0:
            flag.loc[(grid > s) & (grid <= s + pd.Timedelta(minutes=float(d)))] = True
    return flag


def pump_mode_flags(treatments: list[dict], grid: pd.DatetimeIndex) -> pd.DataFrame:
    out = {}
    for col, event in (("pump_sleep_mode", "Sleep"), ("pump_exercise_mode", "Exercise")):
        rows = [t for t in treatments if t.get("eventType") == event]
        out[col] = interval_flag(_to_utc([t["created_at"] for t in rows]) if rows else pd.Series([], dtype="datetime64[ns, UTC]"),
                                 pd.Series([t.get("duration") for t in rows], dtype=float), grid)
    return pd.DataFrame(out)


# -----------------------------------------------------------------------------
# Garmin
# -----------------------------------------------------------------------------


def garmin_frame(raw: dict[str, dict[str, dict]], grid: pd.DatetimeIndex) -> pd.DataFrame:
    hr = [r for day in raw["heart_rate"].values() for r in GarminConnector._normalize_heart_rate(day, USER_ID)]
    hr_df = pd.DataFrame([{"t": r.timestamp, "bpm": r.bpm} for r in hr]).drop_duplicates("t") if hr else pd.DataFrame(columns=["t", "bpm"])
    hr_mean = bin_events(hr_df["t"], hr_df["bpm"], grid, how="mean")

    sleeps = [
        GarminConnector._normalize_sleep(data, datetime.fromisoformat(d).date(), USER_ID)
        for d, data in raw["sleep"].items()
    ]
    asleep = pd.Series(False, index=grid)
    score = pd.Series(np.nan, index=grid)
    for s in sorted((s for s in sleeps if s and s.sleep_start and s.sleep_end), key=lambda s: s.sleep_start):
        start, end = pd.Timestamp(s.sleep_start), pd.Timestamp(s.sleep_end)
        asleep.loc[(grid > start) & (grid <= end)] = True
        # The night's score is only known once the night is over.
        if s.score is not None:
            score.loc[grid > end] = s.score
    return pd.DataFrame({"hr": hr_mean, "asleep": asleep, "last_sleep_score": score})


# -----------------------------------------------------------------------------
# Assembly
# -----------------------------------------------------------------------------


def build_dataset(
    nightscout: dict[str, list[dict]],
    start: pd.Timestamp,
    end: pd.Timestamp,
    garmin: dict[str, dict[str, dict]] | None = None,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    grid = make_grid(start, end)
    treatments = nightscout["treatments"]
    timeline = ProfileTimeline(nightscout["profiles"])
    ref = timeline.latest  # curve parameters (DIA, peak, absorption) come from the latest profile

    df = glucose_frame(nightscout["entries"], grid)
    df = df.join(insulin_frame(treatments, grid))
    df["carbs_g"] = carbs_frame(treatments, grid)

    sched = timeline.lookup(grid)
    df["scheduled_basal_rate"] = sched["basal_rate"].astype(float)
    df["profile_isf"] = sched["isf"].astype(float)
    df["profile_carb_ratio"] = sched["carb_ratio"].astype(float)
    df["profile_name"] = sched["profile_name"]

    iob_k = insulin.kernel(insulin.iob_fraction, ref.dia_hours, dia_hours=ref.dia_hours, peak_minutes=ref.peak_minutes)
    act_k = insulin.kernel(insulin.insulin_activity, ref.dia_hours, dia_hours=ref.dia_hours, peak_minutes=ref.peak_minutes)
    cob_k = insulin.kernel(insulin.cob_fraction, ref.carb_absorption_hours, absorption_hours=ref.carb_absorption_hours)
    net_u = df["insulin_u"] - df["scheduled_basal_rate"] * STEP_MINUTES / 60
    df["iob"] = insulin.causal_convolve(df["insulin_u"].to_numpy(), iob_k)
    df["iob_net"] = insulin.causal_convolve(net_u.to_numpy(), iob_k)
    df["insulin_activity"] = insulin.causal_convolve(df["insulin_u"].to_numpy(), act_k)  # U/min
    df["cob"] = insulin.causal_convolve(df["carbs_g"].to_numpy(), cob_k)

    # No site age: tconnectsync's "Site Change" events are cartridge fills, and site
    # changes without a cartridge change aren't in Tandem's data. Site age will come
    # from the app's site-location annotations.
    df["hours_since_sensor_start"] = hours_since(_event_times(treatments, {"Sensor Start"}), grid)
    df = df.join(pump_mode_flags(treatments, grid))

    if garmin is not None:
        df = df.join(garmin_frame(garmin, grid))

    local = grid.tz_convert(ref.timezone)
    df["local_hour"] = local.hour + local.minute / 60
    df["local_weekday"] = local.day_of_week
    df["local_date"] = local.strftime("%Y-%m-%d")
    df["cgm_ok"] = df["bg"].notna()
    df["pump_data_ok"] = df["iob"].notna()

    meta = {
        "built_at": datetime.now(timezone.utc).isoformat(),
        "start": grid[0].isoformat(),
        "end": grid[-1].isoformat(),
        "rows": len(df),
        "grid": "5min, timestamps are bin ends (UTC); row t covers (t-5min, t]",
        "curve_settings": ref.to_dict(),
        "profiles": [s.to_dict() for s in timeline.settings],
        "coverage": coverage(df),
    }
    return df, meta


def coverage(df: pd.DataFrame) -> dict[str, Any]:
    def span(mask: pd.Series) -> list[str] | None:
        idx = df.index[mask.to_numpy()]
        return [idx[0].isoformat(), idx[-1].isoformat()] if len(idx) else None

    out: dict[str, Any] = {
        "cgm_fraction": round(float(df["cgm_ok"].mean()), 4),
        "pump_fraction": round(float(df["pump_data_ok"].mean()), 4),
        "cgm_span": span(df["cgm_ok"]),
        "pump_span": span(df["pump_data_ok"]),
    }
    if "hr" in df:
        out["hr_fraction"] = round(float(df["hr"].notna().mean()), 4)
        out["hr_span"] = span(df["hr"].notna())
        out["asleep_fraction"] = round(float(df["asleep"].mean()), 4)
    return out


def build(start: str, end: str | None = None, garmin: bool = True) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Fetch fresh data for [start, end) and build the dataset in memory.

    start/end are UTC dates such as "2026-02-21"; end defaults to now.
    """
    start_ts = pd.Timestamp(start, tz="UTC")
    end_ts = pd.Timestamp(end, tz="UTC") if end else pd.Timestamp.now(tz="UTC")
    ns = sources.fetch_nightscout(start_ts.to_pydatetime(), end_ts.to_pydatetime())
    raw_garmin = sources.fetch_garmin(start_ts.to_pydatetime(), end_ts.to_pydatetime()) if garmin else None
    return build_dataset(ns, start_ts, end_ts, raw_garmin)


def add_range_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--start", required=True, help="UTC date, e.g. 2026-02-21")
    parser.add_argument("--end", help="UTC date (exclusive); default now")
    parser.add_argument("--no-garmin", action="store_true")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_range_args(parser)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    df, meta = build(args.start, args.end, garmin=not args.no_garmin)
    print(f"Built {len(df):,} rows (in memory, not saved)")
    print(json.dumps(meta["coverage"], indent=2))


if __name__ == "__main__":
    main()
