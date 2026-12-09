"""Build the modeling dataset: one row per 5 minutes, in memory.

Nothing is written to disk (ADR-002). Other pipeline steps call build() to get a
fresh dataset; running this module prints its coverage.

Row timestamps are bin END times (UTC). Row t summarises the interval
(t-5min, t], so every column in a row is known at time t. Forecast targets are
read from later rows; nothing in a row looks ahead, except the labels in
LOOKAHEAD_COLUMNS (e.g. the compression-low flag, which needs the rebound). Those
are for analysis and scoring only, never model inputs.

Usage:
    python -m pipeline.dataset --start 2026-02-21 [--end 2026-10-31] [--no-garmin] [--cl-rule NAME=VALUE ...]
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
from pipeline.artifacts import compression_low_frame, parse_rule_overrides, rules_dict
from pipeline.config import COMPRESSION_LOW_RULES, CompressionLowRules, GRID, PRIMARY_CGM_DEVICE, PROFILE_SYNC_OFF, STEP_MINUTES, USER_ID
from pipeline.settings import ProfileTimeline

log = logging.getLogger(__name__)

# A basal rate is assumed to keep running until the next rate event, as long as
# that event arrives within this window. Longer silences mean missing pump data.
MAX_BASAL_HOLD = pd.Timedelta(minutes=30)
# Which input source each column comes from. Sources reach the app with different
# delays: CGM through Dexcom Share is near real time, pump data through
# tconnectsync arrives 25-75 min late, and Garmin depends on watch syncs. The
# backtest can hide each source's most recent data separately (backtest.py,
# `lags`). A new input source only needs an entry here.
SOURCE_COLUMNS: dict[str, tuple[str, ...]] = {
    "cgm": ("bg", "bg_source"),
    "pump": ("bolus_u", "basal_u", "insulin_u", "basal_reason", "carbs_g", "iob", "insulin_activity", "cob",
             "profile_name", "hours_since_sensor_start", "pump_sleep_mode", "pump_exercise_mode"),
    "garmin": ("hr", "asleep", "last_sleep_score"),
}

# Labels computed from later rows. Not tagged with a source and never model inputs:
# a live model couldn't know them. Used to exclude rows from analysis and scoring.
LOOKAHEAD_COLUMNS: tuple[str, ...] = ("cgm_artifact", "cgm_artifact_kind")

# Longest extended bolus the pump allows (t:slim X2: 8 h). Two "Extended Bolus"
# records further apart than this aren't treated as one bolus.
MAX_EXTENDED_BOLUS = pd.Timedelta(hours=8)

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
    tconnectsync). Share (`PRIMARY_CGM_DEVICE`) always comes first; any other
    uploader, most readings first, only fills bins Share missed.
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
    devices = sorted(df["device"].value_counts().index, key=lambda d: d != PRIMARY_CGM_DEVICE)  # stable sort
    for device in devices:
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


def bolus_events(treatments: list[dict]) -> pd.DataFrame:
    """Bolus insulin as point events (columns t, units), extended boluses spread out.

    tconnectsync writes an extended bolus as two "Extended Bolus" records with no
    duration: the immediate part (which carries the carbs) at the start, and the
    extended part at the time the extension finished, 30 or 60 min later in
    practice. The extended part is spread evenly, minute by minute, over the gap
    between the two. An extended record without a partner stays a single dose,
    since its start time is unknown.
    """
    rows = [
        {"t": b.timestamp, "units": b.units,
         "extended": str(t.get("notes") or "").startswith("Extended Bolus"),
         "has_carbs": bool(t.get("carbs"))}
        for t in treatments
        if t.get("eventType") in NightscoutConnector.BOLUS_EVENT_TYPES and t.get("insulin")
        for b in [NightscoutConnector._normalize_bolus(t, USER_ID)]
    ]
    df = pd.DataFrame(rows, columns=["t", "units", "extended", "has_carbs"])
    df["t"] = pd.to_datetime(df["t"], utc=True)
    df = df.sort_values("t", kind="stable").reset_index(drop=True)

    ext = df.index[df["extended"]].tolist()
    spread, paired = [], []
    i = 0
    while i < len(ext) - 1:
        first, second = ext[i], ext[i + 1]
        gap = df.at[second, "t"] - df.at[first, "t"]
        if not df.at[second, "has_carbs"] and pd.Timedelta(0) < gap <= MAX_EXTENDED_BOLUS:
            n = max(1, round(gap.total_seconds() / 60))
            times = df.at[first, "t"] + gap * (np.arange(1, n + 1) / n)
            spread.append(pd.DataFrame({"t": times, "units": df.at[second, "units"] / n}))
            paired.append(second)
            i += 2
        else:
            i += 1
    return pd.concat([df.drop(index=paired)[["t", "units"]], *spread], ignore_index=True)


def insulin_frame(treatments: list[dict], grid: pd.DatetimeIndex) -> pd.DataFrame:
    boluses = bolus_events(treatments)
    bolus = bin_events(boluses["t"], boluses["units"], grid)
    tb_rows = [
        {"t": d.timestamp, "rate": d.units, "duration": d.duration_minutes or 0, "reason": t.get("reason")}
        for t in treatments
        if t.get("eventType") in NightscoutConnector.TEMP_BASAL_EVENT_TYPES
        and (d := NightscoutConnector._normalize_temp_basal(t, USER_ID)) is not None
    ]
    tb = pd.DataFrame(tb_rows, columns=["t", "rate", "duration", "reason"])
    tb["t"] = pd.to_datetime(tb["t"], utc=True)
    basal = basal_delivered(tb, grid)
    return pd.DataFrame({"bolus_u": bolus, "basal_u": basal, "insulin_u": bolus + basal,
                         "basal_reason": basal_reason(tb, grid, basal)})


def basal_reason(temp_basals: pd.DataFrame, grid: pd.DatetimeIndex, basal_u: pd.Series) -> pd.Series:
    """Why the pump ran the basal rate in force at the end of each bin.

    The reason comes with every rate event: "Algorithm" (Control-IQ),
    "Profile" (the profile's own rate) or "Suspended". It's None where the
    basal delivered is unknown.
    """
    tb = temp_basals.sort_values("t").drop_duplicates("t", keep="last").reset_index(drop=True)
    last_minute = grid - pd.Timedelta(minutes=1)
    idx = tb["t"].searchsorted(last_minute, side="right") - 1
    reasons = np.where(idx >= 0, tb["reason"].to_numpy(dtype=object)[np.maximum(idx, 0)], None) \
        if len(tb) else np.full(len(grid), None, dtype=object)
    out = pd.Series(reasons, index=grid, dtype=object)
    out[basal_u.isna().to_numpy()] = None
    return out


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


def approximate_profile_name(timeline: ProfileTimeline, grid: pd.DatetimeIndex) -> pd.Series:
    """Name of the profile that was probably active, from tconnectsync's snapshots.

    Approximate: a snapshot is stamped when tconnectsync noticed the switch (up to
    a sync interval late, 25-75 min), and a switch shorter than one sync is missed.
    None before the first snapshot and while snapshots weren't being saved
    (PROFILE_SYNC_OFF, until the next snapshot).
    """
    names = timeline.lookup(grid)["profile_name"].astype(object).str.removeprefix("pump:")
    unknown = grid < timeline.starts[0]
    for off in PROFILE_SYNC_OFF:
        off_ts = pd.Timestamp(off)
        later = timeline.starts[timeline.starts > off_ts]
        resumed = later[0] if len(later) else grid[-1] + pd.Timedelta(GRID)
        unknown |= (grid >= off_ts) & (grid < resumed)
    names[unknown] = None
    return names


def build_dataset(
    nightscout: dict[str, list[dict]],
    start: pd.Timestamp,
    end: pd.Timestamp,
    garmin: dict[str, dict[str, dict]] | None = None,
    compression_rules: CompressionLowRules = COMPRESSION_LOW_RULES,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    grid = make_grid(start, end)
    treatments = nightscout["treatments"]
    timeline = ProfileTimeline(nightscout["profiles"])
    ref = timeline.latest  # curve parameters (DIA, peak, absorption) come from the latest profile

    df = glucose_frame(nightscout["entries"], grid)
    df = df.join(insulin_frame(treatments, grid))
    df["carbs_g"] = carbs_frame(treatments, grid)

    # Insulin comes only from what the pump delivered, never from profile settings
    # (Dec 7, 2026): profile snapshots arrive late, miss short switches, have gaps,
    # and profiles change under the same name. The profile name is kept as
    # approximate context only.
    df["profile_name"] = approximate_profile_name(timeline, grid)

    iob_k = insulin.kernel(insulin.iob_fraction, ref.dia_hours, dia_hours=ref.dia_hours, peak_minutes=ref.peak_minutes)
    act_k = insulin.kernel(insulin.insulin_activity, ref.dia_hours, dia_hours=ref.dia_hours, peak_minutes=ref.peak_minutes)
    cob_k = insulin.kernel(insulin.cob_fraction, ref.carb_absorption_hours, absorption_hours=ref.carb_absorption_hours)
    df["iob"] = insulin.causal_convolve(df["insulin_u"].to_numpy(), iob_k)
    df["insulin_activity"] = insulin.causal_convolve(df["insulin_u"].to_numpy(), act_k)  # U/min
    df["cob"] = insulin.causal_convolve(df["carbs_g"].to_numpy(), cob_k)

    # No site age: tconnectsync's "Site Change" events are mostly tubing fills. Its
    # "Cannula Filled" ones miss some real site changes (e.g. Dec 2 and Dec 5, 2026),
    # so they can't be used on their own. Site age will come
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
    df = df.join(compression_low_frame(df, compression_rules))

    meta = {
        "built_at": datetime.now(timezone.utc).isoformat(),
        "start": grid[0].isoformat(),
        "end": grid[-1].isoformat(),
        "rows": len(df),
        "grid": "5min, timestamps are bin ends (UTC); row t covers (t-5min, t]",
        "curve_settings": ref.to_dict(),
        "profiles": [s.to_dict() for s in timeline.settings],
        "compression_low_rules": rules_dict(compression_rules),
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
    if "cgm_artifact" in df:
        out["cgm_artifact_fraction"] = round(float(df["cgm_artifact"].mean()), 4)
        starts = df["cgm_artifact_kind"].notna() & df["cgm_artifact_kind"].ne(df["cgm_artifact_kind"].shift())
        out["cgm_artifact_stretches"] = df.loc[starts, "cgm_artifact_kind"].value_counts().to_dict()
    if "hr" in df:
        out["hr_fraction"] = round(float(df["hr"].notna().mean()), 4)
        out["hr_span"] = span(df["hr"].notna())
        out["asleep_fraction"] = round(float(df["asleep"].mean()), 4)
    return out


def build(start: str, end: str | None = None, garmin: bool = True,
          compression_rules: CompressionLowRules = COMPRESSION_LOW_RULES) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Fetch fresh data for [start, end) and build the dataset in memory.

    start/end are UTC dates such as "2026-02-21"; end defaults to now.
    """
    start_ts = pd.Timestamp(start, tz="UTC")
    end_ts = pd.Timestamp(end, tz="UTC") if end else pd.Timestamp.now(tz="UTC")
    ns = sources.fetch_nightscout(start_ts.to_pydatetime(), end_ts.to_pydatetime())
    raw_garmin = sources.fetch_garmin(start_ts.to_pydatetime(), end_ts.to_pydatetime()) if garmin else None
    return build_dataset(ns, start_ts, end_ts, raw_garmin, compression_rules)


def add_range_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--start", required=True, help="UTC date, e.g. 2026-02-21")
    parser.add_argument("--end", help="UTC date (exclusive); default now")
    parser.add_argument("--no-garmin", action="store_true")
    parser.add_argument("--cl-rule", action="append", default=[], metavar="NAME=VALUE",
                        help="override a compression-low threshold (pipeline/config.py CompressionLowRules)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    add_range_args(parser)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    df, meta = build(args.start, args.end, garmin=not args.no_garmin,
                     compression_rules=parse_rule_overrides(args.cl_rule))
    print(f"Built {len(df):,} rows (in memory, not saved)")
    print(json.dumps(meta["coverage"], indent=2))


if __name__ == "__main__":
    main()
