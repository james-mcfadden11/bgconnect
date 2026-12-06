# Modeling Pipeline

Offline pipeline for the approach in `T1D Companion App Approach & Modeling Options.md`: a clean 5-minute dataset, OpenAPS autotune, and a backtest harness that scores every forecaster the same way. Code lives in `backend/pipeline/`.

> **Status (Dec 6, 2026):** ADR-002 rework done for `dataset.py` and `backtest.py`; `autotune.py` is still pending.
> - `sources.py` fetches fresh and keeps data in memory.
> - `dataset.py` builds the dataset in memory (`dataset.build()`); nothing is saved. `backtest.py` builds it the same way and prints its results.
> - `backend/data/` and everything in it was deleted on Dec 5. `autotune.py` reads the deleted raw files, so it won't run until it's reworked.
> - The first results below are kept as a record.

## Setup

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
(cd autotune && npm install)        # pinned oref0 0.7.1, for autotune only
```

Needs `NIGHTSCOUT_*` and `GARMIN_*` in `backend/.env`. Only autotune still writes to `backend/data/` (gitignored; it's personal health data), until its rework.

## Commands

```bash
# 1. Build the dataset in memory and print its coverage (nothing is saved)
.venv/bin/python -m pipeline.dataset --start 2026-02-21          # add --no-garmin to skip Garmin

# 2. Autotune over a date range (local dates, inclusive)
.venv/bin/python -m pipeline.autotune --start 2026-08-01 --end 2026-09-30

# 3. Backtest: builds the dataset fresh, prints results. Pump settings and baselines are always included; add settings files to compare
.venv/bin/python -m pipeline.backtest --start 2026-02-21 --settings path/to/settings.json
```

## Dataset (`dataset.build()`, in memory)

One row per 5 minutes, indexed by UTC time. **Row timestamps are bin ends: row `t` covers `(t-5min, t]`, so everything in a row is known at time `t`.** Forecast targets come from later rows. Coverage stats are in the returned `meta`.

| Column | Meaning |
| --- | --- |
| `bg`, `bg_source` | Last CGM reading in the bin (mg/dL). Dexcom Share is primary; the pump's copy (tconnectsync) fills gaps. Carried forward at most one bin. |
| `bolus_u`, `basal_u`, `insulin_u` | Insulin delivered in the bin. Basal is integrated from Control-IQ's rate events (one every ~5 min), so it's what was delivered, not what was scheduled. NaN when pump data is missing. |
| `carbs_g` | Carbs entered on the pump. They arrive in the `carbs` field of `Combo Bolus` records; there is no separate carb event (confirmed Dec 6). |
| `iob`, `iob_net`, `insulin_activity` | oref0 exponential curve (DIA from profile, peak 75 min); verified against oref0's own code. `iob_net` is IOB relative to scheduled basal. |
| `cob` | Carbs on board, linear 3 h absorption (simplification). |
| `scheduled_basal_rate`, `profile_isf`, `profile_carb_ratio`, `profile_name` | Pump settings active at the time (from the Nightscout profile history). |
| `hours_since_sensor_start` | From pump events. There is no site-age column: tconnectsync's `Site Change` event is a cartridge/tubing fill (e.g. `notes` "Tubing Filled (15u primed)"), and a site change without a cartridge change leaves no record in Tandem's data (confirmed by the user, Dec 6). The old `hours_since_site_change` was really cartridge age and was removed. Site age will come from the app's site-location annotations. |
| `pump_sleep_mode`, `pump_exercise_mode` | Control-IQ activity modes. |
| `hr`, `asleep`, `last_sleep_score` | Garmin: 5-min mean HR, inside a Garmin sleep window, score of the most recent finished night. |
| `local_hour`, `local_weekday`, `local_date` | America/New_York. |
| `cgm_ok`, `pump_data_ok` | Row usability flags. |

## Backtest

Walk-forward by month: each model is fit on all data before a month and scored on that month. Every model is scored on the same rows (where all of them produced a forecast, actual BG exists, and pump data is present). Reports RMSE, MAE, MARD, bias and % within 20% at 30/60/120 min, overall, by month and by context (`post_meal`, `overnight`, `other`). Results are printed, not saved.

A forecaster implements `fit(train_df)` and `predict(df, horizons)`, and may only use rows `<= t` for row `t`. `tests/test_pipeline.py` checks every model for lookahead with `assert_causal`. Current models:

- `persistence`: BG stays flat.
- `linear_trend_15m`: extrapolates the last 15 min.
- `settings[...]`: oref0-style forecast from settings alone: BG falls by ISF × net insulin absorbed and rises by ISF/CR × carbs absorbed. Run with different settings, its error compares how well each set explains what happened. `pump:as_set` follows the profile timeline; the others use one fixed set for the whole period.

## Autotune

`pipeline/autotune.py` calls oref0's `autotune-prep` and `autotune-core` directly, one day at a time, rather than its shell wrapper (which needs GNU `date`). It adjusts the data so oref0 reads it correctly:

- **Tandem boluses arrive as `Combo Bolus`, which oref0 ignores.** Unfixed, autotune silently sees no bolus insulin. They're relabelled `Meal Bolus` / `Correction Bolus`.
- Each day uses one CGM uploader (whichever has the most readings), avoiding double counting and covering the Jul 2–16 Dexcom Share outage.
- Autotune only tunes one ISF and one carb ratio, so the pump's schedules are flattened to daily means as the starting point. oref0 also caps changes at +20% / −30% of the pump profile.

Each run writes `recommendations.md` and `settings.json` to `data/autotune/<start>_<end>/`.

## First results (Oct 31, 2026)

Data: CGM Feb 21 – Oct 31, pump Feb 21 – Oct 1 (~52k scorable rows).

| RMSE (mg/dL) | 30 min | 60 min | 120 min |
| --- | --- | --- | --- |
| persistence | 28.8 | 42.5 | 55.1 |
| linear trend (15 min) | 41.7 | 82.1 | 158.4 |
| settings: pump as set | 29.6 | 44.9 | 60.6 |
| settings: autotune Jun–Jul | 30.4 | 46.5 | 63.4 |
| settings: autotune Aug–Sep | 32.2 | 50.3 | 71.1 |

- **Nothing beats persistence yet.** That's the bar for the next model.
- **Linear trend is poor because the G7 signal is noisy at 5 min.** Successive 5-min changes are only weakly correlated (r = 0.45 at lag 1, about 0 by 30 min). Trend features need smoothing.
- **Pump settings under-explain the insulin Control-IQ delivers.** Delivered basal averages ~15 U/day against ~11 U scheduled. The settings forecast is biased low by 33 mg/dL at 120 min, at night as well as after meals. This is the Control-IQ feedback caveat in action.
- **Autotune moves in the expected direction.** Both windows suggest more basal (+14–19%), higher ISF (+16–31%) and lower CR (−20–26%). That halves the 120-min bias (−34 → −16), including out of sample: Jun–Jul settings scored on Aug–Sep.
- **The settings-only forecast can't yet tell good settings from bad.** It knows nothing about future meals and boluses, which dominate its error. Use it to compare bias, not RMSE, until the hybrid model (physiological model + ML on residuals) is in place.

## Known limitations

- Extended boluses (~200) arrive without their duration, so they're treated as instant.
- Pump data stops on Oct 1, 2026: tconnectsync appears to have stopped syncing.
- Garmin HR is available from Jun 1 only (58% of rows).
- Profiles before the earliest Nightscout profile record are assumed to match it.
- COB uses fixed linear absorption; real absorption varies by meal.
