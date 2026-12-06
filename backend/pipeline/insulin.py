"""Insulin and carb action curves, and causal convolution on the 5-minute grid.

The insulin curve is oref0's exponential model (lib/iob/calculate.js), so IOB
here matches what OpenAPS/autotune compute from the same doses.
"""

import numpy as np

from pipeline.config import STEP_MINUTES


def _exp_curve_params(dia_hours: float, peak_minutes: float) -> tuple[float, float, float, float]:
    end = dia_hours * 60.0
    tau = peak_minutes * (1 - peak_minutes / end) / (1 - 2 * peak_minutes / end)
    a = 2 * tau / end
    s = 1 / (1 - a + (1 + a) * np.exp(-end / tau))
    return end, tau, a, s


def iob_fraction(minutes: np.ndarray, dia_hours: float, peak_minutes: float) -> np.ndarray:
    """Fraction of a dose still on board `minutes` after delivery."""
    end, tau, a, s = _exp_curve_params(dia_hours, peak_minutes)
    t = np.asarray(minutes, dtype=float)
    frac = 1 - s * (1 - a) * ((t**2 / (tau * end * (1 - a)) - t / tau - 1) * np.exp(-t / tau) + 1)
    return np.where(t < end, np.where(t <= 0, 1.0, frac), 0.0)


def insulin_activity(minutes: np.ndarray, dia_hours: float, peak_minutes: float) -> np.ndarray:
    """Fraction of a dose absorbed per minute, `minutes` after delivery."""
    end, tau, _, s = _exp_curve_params(dia_hours, peak_minutes)
    t = np.asarray(minutes, dtype=float)
    act = (s / tau**2) * t * (1 - t / end) * np.exp(-t / tau)
    return np.where((t >= 0) & (t < end), act, 0.0)


def cob_fraction(minutes: np.ndarray, absorption_hours: float) -> np.ndarray:
    """Fraction of carbs not yet absorbed, assuming linear absorption."""
    t = np.asarray(minutes, dtype=float)
    return np.clip(1 - t / (absorption_hours * 60.0), 0.0, 1.0)


def kernel(curve, horizon_hours: float, **params: float) -> np.ndarray:
    """Sample a curve at grid steps 0, 5, 10, ... minutes up to the horizon."""
    steps = int(np.ceil(horizon_hours * 60 / STEP_MINUTES)) + 1
    return curve(np.arange(steps) * STEP_MINUTES, **params)


def causal_convolve(x: np.ndarray, k: np.ndarray) -> np.ndarray:
    """y[t] = sum_j x[t-j] * k[j]. Uses only current and past values of x.

    A NaN anywhere in the window (where the kernel is non-zero) makes y[t] NaN,
    so gaps in insulin data show up as unknown IOB rather than as zero insulin.
    """
    x = np.asarray(x, dtype=float)
    n = len(x)
    nan = np.isnan(x)
    y = np.convolve(np.where(nan, 0.0, x), k)[:n]
    if nan.any():
        support = (k != 0).astype(float)
        touched = np.convolve(nan.astype(float), support)[:n] > 0
        y[touched] = np.nan
    return y
