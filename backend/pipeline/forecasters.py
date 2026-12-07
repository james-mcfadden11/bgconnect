"""Glucose forecasters for the backtest harness.

A forecaster predicts BG at each row t for several horizons, using only rows
<= t. predict() returns a DataFrame indexed like the input with one column per
horizon (minutes). Rows it cannot forecast are NaN.
"""

from __future__ import annotations

from typing import Protocol, Sequence

import numpy as np
import pandas as pd

from pipeline import insulin
from pipeline.config import STEP_MINUTES
from pipeline.settings import ProfileTimeline, TherapySettings


class Forecaster(Protocol):
    name: str

    def fit(self, train: pd.DataFrame) -> None: ...

    def predict(self, df: pd.DataFrame, horizons: Sequence[int]) -> pd.DataFrame: ...


def _steps(h: int) -> int:
    if h % STEP_MINUTES:
        raise ValueError(f"Horizon {h} is not a multiple of {STEP_MINUTES} minutes")
    return h // STEP_MINUTES


class Persistence:
    """BG stays where it is. Any model that can't beat this is not useful."""

    name = "persistence"

    def fit(self, train: pd.DataFrame) -> None:
        pass

    def predict(self, df: pd.DataFrame, horizons: Sequence[int]) -> pd.DataFrame:
        return pd.DataFrame({h: df["bg"] for h in horizons}, index=df.index)


class LinearTrend:
    """Extrapolate the recent rate of change (least squares over `lookback` minutes)."""

    def __init__(self, lookback_minutes: int = 15) -> None:
        self.n = _steps(lookback_minutes) + 1
        self.name = f"linear_trend_{lookback_minutes}m"

    def fit(self, train: pd.DataFrame) -> None:
        pass

    def predict(self, df: pd.DataFrame, horizons: Sequence[int]) -> pd.DataFrame:
        # Slope of a least-squares line through the last n points, per minute.
        x = np.arange(self.n) * STEP_MINUTES
        w = (x - x.mean()) / ((x - x.mean()) ** 2).sum()
        slope = df["bg"].rolling(self.n).apply(lambda y: float(np.dot(w, y)), raw=True)
        return pd.DataFrame({h: df["bg"] + slope * h for h in horizons}, index=df.index)


class SettingsForecaster:
    """Forecast from therapy settings alone, the way oref0 reasons about BG.

    BG(t+h) = BG(t) - ISF * (net insulin absorbed in (t, t+h])
                    + ISF / CR * (carbs absorbed in (t, t+h])

    "Net" insulin is delivered insulin minus the scheduled basal, so with
    correct basal rates and no food BG is predicted flat. Only insulin and
    carbs logged up to t count; future doses and meals are unknown at t.

    Running the same model with different settings (pump profile vs alternatives)
    turns forecast error into a measure of how well each set of settings
    explains what actually happened.
    """

    def __init__(self, settings: TherapySettings | ProfileTimeline) -> None:
        self.settings = settings
        self.name = f"settings[{settings.name}]"

    def fit(self, train: pd.DataFrame) -> None:
        pass

    def predict(self, df: pd.DataFrame, horizons: Sequence[int]) -> pd.DataFrame:
        s = self.settings
        sched = s.lookup(df.index)
        net = (df["insulin_u"] - sched["basal_rate"] * STEP_MINUTES / 60).to_numpy()
        carbs = df["carbs_g"].to_numpy()
        iob_k = insulin.kernel(insulin.iob_fraction, s.dia_hours, dia_hours=s.dia_hours, peak_minutes=s.peak_minutes)
        cob_k = insulin.kernel(insulin.cob_fraction, s.carb_absorption_hours, absorption_hours=s.carb_absorption_hours)
        out = {}
        for h in horizons:
            n = _steps(h)
            # Absorbed in (t, t+n] by a dose given j steps ago: frac[j] - frac[j+n].
            absorbed_ins = insulin.causal_convolve(net, iob_k - _shift(iob_k, n))
            absorbed_carbs = insulin.causal_convolve(carbs, cob_k - _shift(cob_k, n))
            delta = -sched["isf"].to_numpy() * absorbed_ins + (sched["isf"] / sched["carb_ratio"]).to_numpy() * absorbed_carbs
            out[h] = df["bg"].to_numpy() + delta
        return pd.DataFrame(out, index=df.index)


def _shift(k: np.ndarray, n: int) -> np.ndarray:
    """k[j + n], zero past the end."""
    return np.concatenate([k[n:], np.zeros(min(n, len(k)))])


def default_forecasters(*settings: TherapySettings | ProfileTimeline) -> list[Forecaster]:
    return [Persistence(), LinearTrend(15), *(SettingsForecaster(s) for s in settings)]
