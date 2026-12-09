from dataclasses import dataclass
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent

# ADR-002: the pipeline keeps all health data in memory and writes nothing to disk.

USER_ID = "default"
GRID = "5min"
STEP_MINUTES = 5

# Times when tconnectsync stopped saving profile snapshots (its PROFILES feature
# was off from Jul 4 to Nov 14, 2026). From each of these until the next
# snapshot, the active profile is unknown.
PROFILE_SYNC_OFF = ["2026-07-04T04:00:00Z"]

# CGM uploader used first. Dexcom Share is the direct, near-real-time feed. The
# pump's copy of the same sensor (tconnectsync, device "Pump (tconnectsync)")
# arrives 25-75 min late and only fills bins Share missed: before Share was set
# up (Dec 8, 2025 - Feb 20, 2026), Share outages, or weeks on a CGM that only
# reaches the pump.
PRIMARY_CGM_DEVICE = "share2"

# Insulin/carb model defaults. Peak 75 min is oref0's "rapid-acting" curve
# (Humalog/Novolog); DIA comes from the Nightscout profile.
DEFAULT_PEAK_MINUTES = 75.0
DEFAULT_CARB_ABSORPTION_HOURS = 3.0


@dataclass(frozen=True)
class CompressionLowRules:
    """Thresholds for flagging CGM compression lows (pipeline/artifacts.py).

    A compression low is a false low from pressure on the sensor, nearly always
    overnight: a sudden step down, a short flat bottom, and a sudden return to
    about where BG was, with no carbs. Tuned on Dec 8, 2026 against the user's
    labelled examples (worklog 2026-12-08). Override per run with
    `--cl-rule NAME=VALUE` (dataset and backtest CLIs) or by passing your own
    instance; never change thresholds inside the detection code.

    Detection uses readings after the event (the rebound), so it is a label for
    analysis and scoring only, not an input a live model could have.
    """

    # The fall
    drop_10min_mg: float = 25        # a candidate starts with a fall of at least this much within 10 min
    fall_step_mg: float = 10         # fall start: walk back while each 5-min step falls at least this much
    max_step_drop_mg: float = 18     # the fall must contain one 5-min step down of at least this much
    fall_max_min: int = 20           # bottom reached within this long of the fall start
    bottom_search_min: int = 20      # look for the bottom this long after the candidate step
    min_depth_mg: float = 30         # pre-drop level minus bottom
    # The pre-drop level
    pre_window_min: int = 30         # median of this window before the fall start...
    jump_up_mg: float = 25           # ...counting only readings after the last 5-min jump up of this much
    #                                  (back-to-back episodes)
    # The return
    return_tol_mg: float = 20        # recovered = back within this of the pre-drop level...
    return_max_min: int = 30         # ...within this long of the bottom (short episode)
    rebound_step_mg: float = 20      # the return must contain one 5-min rise of at least this much...
    rebound_window_min: int = 15     # ...up to this long after recovering
    overshoot_max_mg: float = 25     # the rebound may go no more than this above the pre-drop level...
    overshoot_window_min: int = 15   # ...within this long after recovering
    # Lingering episodes (e.g. lying on the sensor arm overnight): no return within
    # return_max_min, but a sudden return later while readings stayed flat
    linger_max_min: int = 120        # sudden return within this long of the bottom
    linger_range_mg: float = 25      # max - min of readings while low, before the final rise
    linger_night_only: bool = True
    # Carbs: no carbs logged in this window means the return isn't a treated real low
    carb_before_min: int = 30        # from this long before the fall start...
    carb_after_min: int = 60         # ...to this long after the bottom (or return, if lingering)
    # Flagging
    margin_min: int = 10             # flag from the fall start to this long after recovering
    night_start_hour: float = 22     # local time; night = [start, end) across midnight
    night_end_hour: float = 9


COMPRESSION_LOW_RULES = CompressionLowRules()
