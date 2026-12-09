"""Flag CGM artifacts: compression lows.

A compression low is a false low from pressure on the sensor (e.g. lying on the
sensor arm), nearly always overnight. Its shape: a sudden step down, a short flat
bottom, and a sudden return to about where BG was, with no carbs to explain the
return. Real lows fall more steadily, and recover in a ramp or overshoot after
treatment.

Two kinds are flagged:
- short: back near the pre-drop level within `return_max_min` of the bottom;
- linger: no return in that time, but readings stay flat while low and then
  return suddenly within `linger_max_min` (night only by default).

Every threshold comes from a CompressionLowRules instance (pipeline/config.py);
none is set here. Rules were tuned on Dec 8, 2026 against the user's labelled
examples (docs/worklog/2026-12-08.md).

Detection reads readings after each event (the rebound), so the flag is a label
for analysis and scoring, not an input a live model could have.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, fields, replace
from typing import Sequence

import numpy as np
import pandas as pd

from pipeline.config import COMPRESSION_LOW_RULES, STEP_MINUTES, CompressionLowRules

SHORT = "compression_low"
LINGER = "compression_low_linger"


@dataclass(frozen=True)
class Episode:
    start: int     # row of the fall start
    bottom: int    # row of the lowest reading
    recovery: int  # row where BG is back near the pre-drop level
    end: int       # last flagged row (recovery + margin)
    kind: str      # SHORT or LINGER
    pre_mg: float  # pre-drop level
    bottom_mg: float


def _steps(minutes: float) -> int:
    return int(minutes // STEP_MINUTES)


def _is_night(hour: float, rules: CompressionLowRules) -> bool:
    if np.isnan(hour):
        return False
    s, e = rules.night_start_hour, rules.night_end_hour
    return (hour >= s or hour < e) if s > e else (s <= hour < e)


def _max(a: np.ndarray, default: float = -np.inf) -> float:
    a = a[~np.isnan(a)]
    return float(a.max()) if len(a) else default


def detect_compression_lows(
    bg: np.ndarray,
    carbs: np.ndarray,
    local_hour: np.ndarray,
    rules: CompressionLowRules = COMPRESSION_LOW_RULES,
) -> list[Episode]:
    """Find compression lows in a regular 5-minute BG series (NaN = no reading)."""
    bg = np.asarray(bg, dtype=float)
    carbs = np.nan_to_num(np.asarray(carbs, dtype=float))
    local_hour = np.asarray(local_hour, dtype=float)
    r = rules
    n = len(bg)
    episodes: list[Episode] = []

    def carbs_between(a: int, b: int) -> bool:
        return carbs[max(0, a): b + 1].sum() > 0

    def overshoots(rec: int, pre: float) -> bool:
        return _max(bg[rec: rec + _steps(r.overshoot_window_min) + 1]) - pre > r.overshoot_max_mg

    def linger_return(fs: int, b: int, pre: float) -> int | None:
        end = min(n - 1, b + _steps(r.linger_max_min))
        hits = [k for k in range(b + 1, end + 1) if bg[k] >= pre - r.return_tol_mg]
        if not hits:
            return None
        ret = hits[0]
        rs = ret  # start of the final rise
        while rs - 1 > b and not np.isnan(bg[rs - 1]) and bg[rs] - bg[rs - 1] >= r.fall_step_mg:
            rs -= 1
        if _max(np.diff(bg[rs - 1: ret + _steps(r.rebound_window_min) + 1])) < r.rebound_step_mg:
            return None  # a ramp, not a sudden return
        plateau = bg[b: rs]
        plateau = plateau[~np.isnan(plateau)]
        if len(plateau) and plateau.max() - plateau.min() > r.linger_range_mg:
            return None  # not flat while low
        if overshoots(ret, pre):
            return None
        if carbs_between(fs - _steps(r.carb_before_min), ret + _steps(r.carb_after_min)):
            return None
        return ret

    i = 2
    while i < n:
        if np.isnan(bg[i]) or np.isnan(bg[i - 2]) or bg[i - 2] - bg[i] < r.drop_10min_mg:
            i += 1
            continue
        fs = i
        while fs - 1 >= 0 and not np.isnan(bg[fs - 1]) and bg[fs - 1] - bg[fs] >= r.fall_step_mg \
                and i - fs <= _steps(r.fall_max_min):
            fs -= 1
        pw = bg[max(0, fs - _steps(r.pre_window_min)): fs + 1]
        jumps = np.where(np.diff(pw) >= r.jump_up_mg)[0]
        if len(jumps):
            pw = pw[jumps[-1] + 1:]
        if np.all(np.isnan(pw)):
            i += 1
            continue
        pre = float(np.nanmedian(pw))
        window = bg[i: i + _steps(r.bottom_search_min) + 1]
        b = i + int(np.nanargmin(window))
        after = bg[b + 1: b + _steps(r.return_max_min) + 1]
        hits = np.where(after >= pre - r.return_tol_mg)[0]
        rec = b + 1 + int(hits[0]) if len(hits) else None

        ok = (b - fs) * STEP_MINUTES <= r.fall_max_min
        ok &= pre - bg[b] >= r.min_depth_mg
        ok &= _max(bg[fs: b] - bg[fs + 1: b + 1]) >= r.max_step_drop_mg
        if not ok:
            i += 1
            continue

        kind = None
        if rec is not None:
            rebound = _max(np.diff(bg[b: rec + _steps(r.rebound_window_min) + 1]))
            if (rebound >= r.rebound_step_mg and not overshoots(rec, pre)
                    and not carbs_between(fs - _steps(r.carb_before_min), b + _steps(r.carb_after_min))):
                kind = SHORT
        elif not carbs_between(fs - _steps(r.carb_before_min), b + _steps(r.carb_after_min)) \
                and (_is_night(local_hour[b], r) or not r.linger_night_only):
            rec = linger_return(fs, b, pre)
            kind = LINGER if rec is not None else None

        if kind is None:
            i += 1
            continue
        end = min(n - 1, rec + _steps(r.margin_min))
        episodes.append(Episode(fs, b, rec, end, kind, pre, float(bg[b])))
        i = rec + 1
    return episodes


def compression_low_frame(df: pd.DataFrame, rules: CompressionLowRules = COMPRESSION_LOW_RULES) -> pd.DataFrame:
    """`cgm_artifact` (bool) and `cgm_artifact_kind` for each row of a dataset with bg, carbs_g, local_hour."""
    episodes = detect_compression_lows(df["bg"].to_numpy(), df["carbs_g"].to_numpy(), df["local_hour"].to_numpy(), rules)
    flag = np.zeros(len(df), dtype=bool)
    kind = np.full(len(df), None, dtype=object)
    for e in episodes:
        flag[e.start: e.end + 1] = True
        kind[e.start: e.end + 1] = e.kind
    return pd.DataFrame({"cgm_artifact": flag, "cgm_artifact_kind": kind}, index=df.index)


def parse_rule_overrides(values: Sequence[str], base: CompressionLowRules = COMPRESSION_LOW_RULES) -> CompressionLowRules:
    """["min_depth_mg=35", "linger_night_only=false"] -> a copy of `base` with those fields changed."""
    types = {f.name: f.type for f in fields(CompressionLowRules)}
    changes: dict[str, object] = {}
    for v in values:
        name, sep, raw = v.partition("=")
        if not sep or name not in types:
            raise ValueError(f"--cl-rule {v!r}: expected NAME=VALUE with NAME one of {sorted(types)}")
        t = types[name]
        if t in (bool, "bool"):
            if raw.lower() not in ("true", "false"):
                raise ValueError(f"--cl-rule {v!r}: expected true or false")
            changes[name] = raw.lower() == "true"
        else:
            try:
                changes[name] = int(raw) if t in (int, "int") else float(raw)
            except ValueError:
                raise ValueError(f"--cl-rule {v!r}: expected a number") from None
    return replace(base, **changes)


def rules_dict(rules: CompressionLowRules) -> dict:
    return asdict(rules)
