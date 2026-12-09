"""Backtest harness: score every forecaster the same way at 30/60/120 minutes.

Walk-forward by month: for each test month, models are fit on all earlier
data, then scored on that month. All models are scored on exactly the same
rows (where every model produced a forecast and the actual BG exists), so the
numbers are directly comparable.

Data lags: in real time, each source arrives with a delay (pump data through
tconnectsync is 25-75 min late). `lags` hides each source's most recent data
from every model, so scores reflect live use. Sources: dataset.SOURCE_COLUMNS.

CGM artifacts: rows flagged as compression lows (dataset `cgm_artifact`) are not
scored, either as the forecast's starting point or as its target, since the
reading there isn't real BG. Models still see them as they come, as they would
live. `--keep-cgm-artifacts` scores them anyway.

Usage:
    python -m pipeline.backtest --start 2026-02-21 [--end ...] [--no-garmin]
        [--lag pump=45 ...] [--profile Default] [--settings path.json ...]
        [--keep-cgm-artifacts] [--cl-rule NAME=VALUE ...]

The dataset is built fresh in memory, and results are printed, not saved
(ADR-002). The settings model uses one fixed pump profile (--profile, latest
version seen in Nightscout) as a reference, not the profile timeline: profile
switches aren't reliably known (Dec 7, 2026). Pass --settings for extra
TherapySettings JSON files (e.g. hand-written alternatives) to compare against it.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

from pipeline import dataset
from pipeline.artifacts import parse_rule_overrides
from pipeline.config import STEP_MINUTES
from pipeline.dataset import SOURCE_COLUMNS
from pipeline.forecasters import Forecaster, default_forecasters
from pipeline.settings import TherapySettings

HORIZONS = (30, 60, 120)


@dataclass
class BacktestResult:
    predictions: pd.DataFrame  # long: time, fold, model, horizon, pred, actual + context columns
    summary: pd.DataFrame  # one row per model x horizon

    def table(self, by: str | None = None) -> pd.DataFrame:
        return summarize(self.predictions, by)


def targets(df: pd.DataFrame, horizons: Sequence[int]) -> pd.DataFrame:
    return pd.DataFrame({h: df["bg"].shift(-(h // STEP_MINUTES)) for h in horizons}, index=df.index)


def monthly_folds(index: pd.DatetimeIndex, min_train_days: int) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    first = index[0] + pd.Timedelta(days=min_train_days)
    starts = pd.date_range(first.normalize() + pd.offsets.MonthBegin(0), index[-1], freq="MS", tz="UTC")
    edges = list(starts) + [index[-1] + pd.Timedelta(minutes=STEP_MINUTES)]
    return [(a, b) for a, b in zip(edges[:-1], edges[1:])]


def context(df: pd.DataFrame) -> pd.Series:
    """Coarse situation label for each row, for breaking down errors."""
    recent_carbs = df["carbs_g"].rolling(36, min_periods=1).sum() > 0  # any carbs in the last 3h
    overnight = df["local_hour"] < 6
    return pd.Series(
        np.select([recent_carbs, overnight], ["post_meal", "overnight"], "other"), index=df.index
    )


def run_backtest(
    df: pd.DataFrame,
    forecasters: Sequence[Forecaster],
    horizons: Sequence[int] = HORIZONS,
    min_train_days: int = 28,
    require_pump_data: bool = True,
    min_rows_per_fold: int = 0,
    lags: Mapping[str, int] | None = None,
    exclude_cgm_artifacts: bool = True,
) -> BacktestResult:
    unknown = set(lags or {}) - set(SOURCE_COLUMNS)
    if unknown:
        raise ValueError(f"Unknown data source(s) in lags: {sorted(unknown)}; known: {sorted(SOURCE_COLUMNS)}")
    if not (df.index.to_series().diff().dropna() == pd.Timedelta(minutes=STEP_MINUTES)).all():
        raise ValueError("Dataset must be on a regular 5-minute grid")
    actual = targets(df, horizons)
    ctx = context(df)
    if exclude_cgm_artifacts and "cgm_artifact" in df:
        artifact = df["cgm_artifact"].astype(bool)
        bad_target = {h: artifact.shift(-(h // STEP_MINUTES), fill_value=False) for h in horizons}
    frames = []
    for fold_start, fold_end in monthly_folds(df.index, min_train_days):
        train = df[df.index < fold_start]
        history = df[df.index < fold_end]  # predict() may look back across the fold boundary
        in_fold = history.index >= fold_start
        if require_pump_data and history.loc[in_fold, "pump_data_ok"].sum() < min_rows_per_fold:
            continue
        preds = {}
        for f in forecasters:
            f.fit(train)
            preds[f.name] = f.predict(history, horizons, lags)[in_fold]
        rows = history.index[in_fold]
        for h in horizons:
            mask = actual.loc[rows, h].notna() & history.loc[rows, "bg"].notna()
            if require_pump_data:
                mask &= history.loc[rows, "pump_data_ok"]
            if exclude_cgm_artifacts and "cgm_artifact" in df:
                mask &= ~artifact.loc[rows] & ~bad_target[h].loc[rows]
            for p in preds.values():
                mask &= p[h].notna()
            scored = rows[mask.to_numpy()]
            for name, p in preds.items():
                frames.append(pd.DataFrame({
                    "fold": fold_start.strftime("%Y-%m"),
                    "model": name,
                    "horizon": h,
                    "pred": p.loc[scored, h],
                    "actual": actual.loc[scored, h],
                    "context": ctx.loc[scored],
                    "local_hour": history.loc[scored, "local_hour"],
                }))
    predictions = pd.concat(frames).rename_axis("time").reset_index() if frames else pd.DataFrame()
    return BacktestResult(predictions, summarize(predictions))


def summarize(predictions: pd.DataFrame, by: str | None = None) -> pd.DataFrame:
    if predictions.empty:
        return pd.DataFrame()
    keys = ["model", "horizon"] + ([by] if by else [])
    err = predictions["pred"] - predictions["actual"]
    p = predictions.assign(err=err, abs_err=err.abs(), sq_err=err**2, rel=err.abs() / predictions["actual"])
    g = p.groupby(keys)
    out = pd.DataFrame({
        "n": g.size(),
        "rmse": np.sqrt(g["sq_err"].mean()),
        "mae": g["abs_err"].mean(),
        "mard_pct": 100 * g["rel"].mean(),
        "bias": g["err"].mean(),
        "within_20pct": 100 * g["rel"].apply(lambda r: (r <= 0.2).mean()),
    })
    return out.round(2).reset_index()


def assert_causal(forecaster: Forecaster, df: pd.DataFrame, cut: int, horizons: Sequence[int] = HORIZONS) -> None:
    """Fail if predictions at rows <= cut change when rows after cut are scrambled."""
    scrambled = df.copy()
    rng = np.random.default_rng(0)
    for col in ("bg", "insulin_u", "carbs_g"):
        tail = scrambled[col].to_numpy().copy()
        tail[cut + 1:] = rng.permutation(tail[cut + 1:]) * 1.7 + 13
        scrambled[col] = tail
    a = forecaster.predict(df, horizons).iloc[: cut + 1]
    b = forecaster.predict(scrambled, horizons).iloc[: cut + 1]
    pd.testing.assert_frame_equal(a, b, check_exact=False)


def assert_respects_lag(forecaster: Forecaster, df: pd.DataFrame, source: str, lag_minutes: int, cut: int,
                        horizons: Sequence[int] = HORIZONS) -> None:
    """Fail if predictions at rows <= cut change when `source` data after cut - lag is scrambled.

    Works for any forecaster and any source in dataset.SOURCE_COLUMNS, so a new
    input (e.g. Garmin) is checked the same way as the pump.
    """
    steps = lag_minutes // STEP_MINUTES
    scrambled = df.copy()
    rng = np.random.default_rng(0)
    for col in SOURCE_COLUMNS[source]:
        if col in scrambled and pd.api.types.is_numeric_dtype(scrambled[col]) and not pd.api.types.is_bool_dtype(scrambled[col]):
            values = scrambled[col].to_numpy(dtype=float).copy()
            values[cut - steps + 1:] = rng.permutation(values[cut - steps + 1:]) * 1.7 + 13
            scrambled[col] = values
    lags = {source: lag_minutes}
    a = forecaster.predict(df, horizons, lags).iloc[: cut + 1]
    b = forecaster.predict(scrambled, horizons, lags).iloc[: cut + 1]
    pd.testing.assert_frame_equal(a, b, check_exact=False)


def parse_lags(values: Sequence[str]) -> dict[str, int]:
    """["pump=45", "garmin=60"] -> {"pump": 45, "garmin": 60}."""
    out = {}
    for v in values:
        source, _, minutes = v.partition("=")
        if source not in SOURCE_COLUMNS or not minutes.isdigit() or int(minutes) % STEP_MINUTES:
            raise ValueError(f"--lag {v!r}: expected SOURCE=MINUTES with SOURCE in {sorted(SOURCE_COLUMNS)} "
                             f"and MINUTES a multiple of {STEP_MINUTES}")
        out[source] = int(minutes)
    return out


def fixed_profile(meta: dict, name: str) -> TherapySettings:
    """Latest version of one pump profile, as a fixed reference for the settings model."""
    versions = [TherapySettings.from_dict(p) for p in meta["profiles"] if p["name"] == f"pump:{name}"]
    if not versions:
        names = sorted({p["name"].removeprefix("pump:") for p in meta["profiles"]})
        raise ValueError(f"Profile {name!r} not found in Nightscout's profile history; seen: {names}")
    latest = max(versions, key=lambda s: pd.Timestamp(s.notes["nightscout_start"]))
    return latest.renamed(f"pump:{name} (fixed)")


def pivot(summary: pd.DataFrame, metric: str = "rmse") -> pd.DataFrame:
    return summary.pivot(index="model", columns="horizon", values=metric)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    dataset.add_range_args(parser)
    parser.add_argument("--settings", type=Path, nargs="*", default=[], help="extra TherapySettings JSON files")
    parser.add_argument("--profile", default="Default", help="pump profile for the fixed-settings reference model")
    parser.add_argument("--lag", action="append", default=[], metavar="SOURCE=MINUTES",
                        help=f"hide each source's most recent data, e.g. pump=45 (sources: {', '.join(SOURCE_COLUMNS)})")
    parser.add_argument("--keep-cgm-artifacts", action="store_true",
                        help="score rows flagged as compression lows too (default: skip them)")
    parser.add_argument("--min-fold-rows", type=int, default=288 * 7, help="skip months with less scorable data")
    args = parser.parse_args()

    lags = parse_lags(args.lag)
    df, meta = dataset.build(args.start, args.end, garmin=not args.no_garmin,
                             compression_rules=parse_rule_overrides(args.cl_rule))
    settings = [fixed_profile(meta, args.profile), *(TherapySettings.load(p) for p in args.settings)]
    result = run_backtest(df, default_forecasters(*settings), min_rows_per_fold=args.min_fold_rows, lags=lags,
                          exclude_cgm_artifacts=not args.keep_cgm_artifacts)

    n = result.summary.groupby("horizon")["n"].first().to_dict()
    print(f"Data lags (min): {lags or 'none'}")
    print(f"CGM artifacts: {meta['coverage'].get('cgm_artifact_fraction', 0):.2%} of rows flagged "
          f"{meta['coverage'].get('cgm_artifact_stretches', {})}, "
          f"{'scored anyway' if args.keep_cgm_artifacts else 'not scored'}")
    print(f"Scored rows per horizon: {n}\n")
    for metric in ("rmse", "mae", "mard_pct", "bias"):
        print(f"{metric} (mg/dL unless %):")
        print(pivot(result.summary, metric).to_markdown() + "\n")


if __name__ == "__main__":
    main()
