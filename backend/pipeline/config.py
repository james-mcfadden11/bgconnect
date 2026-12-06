from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent

# Everything under data/ is personal health data and is gitignored.
# ADR-002: dataset.py and backtest.py keep everything in memory. Only autotune.py
# still uses these paths, until its rework.
DATA_DIR = BACKEND_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
AUTOTUNE_DIR = DATA_DIR / "autotune"

OREF0_BIN = BACKEND_DIR / "autotune" / "node_modules" / ".bin"

USER_ID = "default"
GRID = "5min"
STEP_MINUTES = 5

# Insulin/carb model defaults. Peak 75 min is oref0's "rapid-acting" curve
# (Humalog/Novolog); DIA comes from the Nightscout profile.
DEFAULT_PEAK_MINUTES = 75.0
DEFAULT_CARB_ABSORPTION_HOURS = 3.0
