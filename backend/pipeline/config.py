from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent

# ADR-002: the pipeline keeps all health data in memory and writes nothing to disk.

USER_ID = "default"
GRID = "5min"
STEP_MINUTES = 5

# Insulin/carb model defaults. Peak 75 min is oref0's "rapid-acting" curve
# (Humalog/Novolog); DIA comes from the Nightscout profile.
DEFAULT_PEAK_MINUTES = 75.0
DEFAULT_CARB_ABSORPTION_HOURS = 3.0
