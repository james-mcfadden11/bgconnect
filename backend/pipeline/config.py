from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent

# Everything under data/ is personal health data and is gitignored.
DATA_DIR = BACKEND_DIR / "data"
RAW_DIR = DATA_DIR / "raw"
DATASET_PATH = DATA_DIR / "dataset.parquet"
AUTOTUNE_DIR = DATA_DIR / "autotune"
BACKTEST_DIR = DATA_DIR / "backtests"

OREF0_BIN = BACKEND_DIR / "autotune" / "node_modules" / ".bin"

USER_ID = "default"
GRID = "5min"
STEP_MINUTES = 5

# Insulin/carb model defaults. Peak 75 min is oref0's "rapid-acting" curve
# (Humalog/Novolog); DIA comes from the Nightscout profile.
DEFAULT_PEAK_MINUTES = 75.0
DEFAULT_CARB_ABSORPTION_HOURS = 3.0
