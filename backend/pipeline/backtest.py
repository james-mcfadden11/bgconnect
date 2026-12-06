"""Backtest harness: score every forecaster the same way at 30/60/120 minutes.

Walk-forward by month: for each test month, models are fit on all earlier
data, then scored on that month. All models are scored on exactly the same
rows (where every model produced a forecast and the actual BG exists), so the
numbers are directly comparable.

Usage:
    python -m pipeline.backtest [--dataset data/dataset.parquet] [--settings path.json ...]

The current pump profile is always included. Pass --settings for extra
TherapySettings JSON files (e.g. autotune output) to compare against it.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd

from pipeline import dataset
from pipeline.config import BACKTEST_DIR, DATASET_PATH, STEP_MINUTES
from pipeline.forecasters import Forecaster, default_forecasters
from pipeline.settings import ProfileTimeline, TherapySettings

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
) -> BacktestResult:
    if not (df.index.to_series().diff().dropna() == pd.Timedelta(minutes=STEP_MINUTES)).all():
        raise ValueError("Dataset must be on a regular 5-minute grid")
    actual = targets(df, horizons)
    ctx = context(df)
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
            preds[f.name] = f.predict(history, horizons)[in_fold]
        rows = history.index[in_fold]
        for h in horizons:
            mask = actual.loc[rows, h].notna() & history.loc[rows, "bg"].notna()
            if require_pump_data:
                mask &= history.loc[rows, "pump_data_ok"]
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


def pivot(summary: pd.DataFrame, metric: str = "rmse") -> pd.DataFrame:
    return summary.pivot(index="model", columns="horizon", values=metric)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset", type=Path, default=DATASET_PATH)
    parser.add_argument("--settings", type=Path, nargs="*", default=[], help="extra TherapySettings JSON files")
    parser.add_argument("--out", type=Path, default=BACKTEST_DIR)
    parser.add_argument("--min-fold-rows", type=int, default=288 * 7, help="skip months with less scorable data")
    args = parser.parse_args()

    df = dataset.load(args.dataset)
    meta = json.loads(args.dataset.with_suffix(".meta.json").read_text())
    timeline = ProfileTimeline.from_settings([TherapySettings.from_dict(p) for p in meta["profiles"]])
    latest = timeline.latest.renamed(f"{timeline.latest.name} (latest, all period)")
    settings = [latest, *(TherapySettings.load(p) for p in args.settings)]
    result = run_backtest(df, default_forecasters(timeline, *settings), min_rows_per_fold=args.min_fold_rows)

    run_dir = args.out / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    result.predictions.to_parquet(run_dir / "predictions.parquet")
    result.summary.to_csv(run_dir / "summary.csv", index=False)
    result.table("context").to_csv(run_dir / "by_context.csv", index=False)
    result.table("fold").to_csv(run_dir / "by_month.csv", index=False)
    for s in settings:
        s.save(run_dir / f"settings_{s.name.replace(':', '_').replace('/', '_')}.json")

    n = result.summary.groupby("horizon")["n"].first().to_dict()
    print(f"Scored rows per horizon: {n}\n")
    for metric in ("rmse", "mae", "mard_pct", "bias"):
        print(f"{metric} (mg/dL unless %):")
        print(pivot(result.summary, metric).to_markdown() + "\n")
    print(f"Saved to {run_dir}")


if __name__ == "__main__":
    main()
