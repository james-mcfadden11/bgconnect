# Modeling Pipeline

Offline pipeline for the approach in `T1D Companion App Approach & Modeling Options.md`: a clean 5-minute dataset and a backtest harness that scores every forecaster the same way. Code lives in `backend/pipeline/`.

> **Status (Dec 7, 2026):** ADR-002 rework done. Nothing in the pipeline writes to disk.
> - `sources.py` fetches fresh and keeps data in memory.
> - `dataset.py` builds the dataset in memory (`dataset.build()`); nothing is saved. Checked end to end against Nightscout on Dec 7. `backtest.py` builds it the same way and prints its results.
> - Autotune was retired on Dec 7 (see "Autotune (retired)" below).
> - The first results below are kept as a record.

## Setup

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
```

Needs `NIGHTSCOUT_*` and `GARMIN_*` in `backend/.env`.

## Commands

```bash
# 1. Build the dataset in memory and print its coverage (nothing is saved)
.venv/bin/python -m pipeline.dataset --start 2026-02-21          # add --no-garmin to skip Garmin

# 2. Backtest: builds the dataset fresh, prints results. Pump settings and baselines are always included; add settings files to compare
.venv/bin/python -m pipeline.backtest --start 2026-02-21 --lag pump=45      # --profile Default, --settings path/to/settings.json

# Both accept compression-low threshold overrides (pipeline/config.py CompressionLowRules); backtest also --keep-cgm-artifacts
.venv/bin/python -m pipeline.backtest --start 2025-12-08 --no-garmin --cl-rule min_depth_mg=35 --cl-rule linger_night_only=false
```

## Dataset (`dataset.build()`, in memory)

One row per 5 minutes, indexed by UTC time. **Row timestamps are bin ends: row `t` covers `(t-5min, t]`, so everything in a row is known at time `t`.** Forecast targets come from later rows. Coverage stats are in the returned `meta`.

| Column | Meaning |
| --- | --- |
| `bg`, `bg_source` | Last CGM reading in the bin (mg/dL). Dexcom Share is primary; the pump's copy (tconnectsync) fills gaps. Carried forward at most one bin. |
| `bolus_u`, `basal_u`, `insulin_u` | Insulin delivered in the bin. Basal is integrated from Control-IQ's rate events (one every ~5 min), so it's what was delivered, not what was scheduled. NaN when pump data is missing. Extended boluses are spread over their duration (Dec 7). |
| `basal_reason` | Why the pump ran the basal rate in force at the end of the bin, from the rate event: `Algorithm` (Control-IQ), `Profile`, `Suspended`, `TempRate`, `TempRateAndAlgorithm`. None where basal is unknown. Control-IQ drives 89–97% of the time. |
| `carbs_g` | Carbs entered on the pump. They arrive in the `carbs` field of `Combo Bolus` records; there is no separate carb event (confirmed Dec 6). |
| `iob`, `insulin_activity` | oref0 exponential curve (DIA 5 h, fixed by Tandem; peak 75 min, Humalog); verified against oref0's own code. From delivered insulin only. |
| `cob` | Carbs on board, linear 3 h absorption (simplification). |
| `profile_name` | **Approximate context only.** The profile probably active, from tconnectsync's snapshots: up to one sync (25–75 min) late, short switches missed. None before Feb 22, 2026 and from Jul 4 to Nov 14, 2026. Since Dec 7, no column is derived from profile settings (`scheduled_basal_rate`, `iob_net`, `profile_isf` and `profile_carb_ratio` were removed): the dataset relies on delivered insulin only. |
| `hours_since_sensor_start` | From pump events. There is no site-age column: tconnectsync's `Site Change` event is a cartridge/tubing fill (e.g. `notes` "Tubing Filled (15u primed)"), and a site change without a cartridge change leaves no record in Tandem's data (confirmed by the user, Dec 6). The old `hours_since_site_change` was really cartridge age and was removed. Site age will come from the app's site-location annotations. Correction (Dec 7): Nightscout also holds 41 `Cannula Filled` records since Dec 2025, next to 116 `Tubing Filled` (`Cartridge Filled` records are lost because Nightscout keeps one record per timestamp and type, and they share the tubing fill's time). A cannula fill may mark a site change, but not every one: there's none near the logged site changes of Dec 2 and Dec 5. Input for the site-change backfill. |
| `pump_sleep_mode`, `pump_exercise_mode` | Control-IQ activity modes. |
| `hr`, `asleep`, `last_sleep_score` | Garmin: 5-min mean HR, inside a Garmin sleep window, score of the most recent finished night. |
| `local_hour`, `local_weekday`, `local_date` | America/New_York. |
| `cgm_ok`, `pump_data_ok` | Row usability flags. |
| `cgm_artifact`, `cgm_artifact_kind` | **Lookahead label, not a model input** (`dataset.LOOKAHEAD_COLUMNS`). True where the CGM reading is part of a compression low (Dec 8); kind `compression_low` (short) or `compression_low_linger`. Raw `bg` is kept. See "CGM artifacts" below. |

## CGM artifacts: compression lows (Dec 8, 2026)

A compression low is a false low from pressure on the sensor (lying on the sensor arm), nearly always overnight. `pipeline/artifacts.py` flags them; every threshold is in `CompressionLowRules` in `pipeline/config.py`, overridable per run with `--cl-rule NAME=VALUE`. Nothing is hard-coded in the detection.

- **Short episode:** a sudden fall (≥ 25 mg/dL within 10 min, with one 5-min step down ≥ 18) reaching the bottom within 20 min of the fall start, ≥ 30 below the pre-drop level; back within 20 of that level within 30 min of the bottom, with one 5-min rise ≥ 20; no more than 25 above the pre-drop level in the 15 min after; no carbs logged from 30 min before to 60 min after.
- **Lingering episode** (night only by default): the same fall, no return within 30 min, but readings stay within a 25 mg/dL range while low and then return suddenly within 2 h. Same overshoot and carb checks.
- **Pre-drop level:** median of the 30 min before the fall start, counting only readings after the last sudden jump up (≥ 25 in 5 min) in that window, so back-to-back episodes are measured right.
- **Flagged rows:** from the fall start to recovery + 10 min. Night is 10 PM–9 AM local (reporting and the lingering rule).
- **Why each check:** real lows fall in steady 10–16 mg/dL steps and recover in a ramp or overshoot after (sometimes unlogged) carbs; compression lows step down and back up suddenly to about where BG was.
- **Lookahead:** detection needs the rebound, so the flag is a label for analysis and scoring, never a model input. Real-time handling of compression lows is a separate, later problem.
- **Tuning (worklog 2026-12-08):** labelled by the user: 4 short compression lows, 1 lingering (Dec 7, 2026 23:15 ET), 4 real lows. Over Dec 8, 2025 → Dec 8, 2026, v5 of the rules flagged about 105 episodes (83 at night, 13 of those with a bottom below 70, in line with the user's 10–20 alarming compression lows a year) and 0.85% of rows. The built rules tighten v5's lingering check (range while low, not just height above the bottom), which dropped 2 of its 5 lingering episodes: the built version flags 103 (100 short, 3 lingering), 0.81% of rows. Excluding them from scoring barely changes backtest RMSE (persistence 28.88 → 28.81 at 30 min). The 22 daytime episodes haven't been reviewed.

## Backtest

**CGM artifacts (Dec 8).** Rows flagged `cgm_artifact` aren't scored, as a forecast's starting point or as its target. Models still see them in their history, as they would live. `run_backtest(..., exclude_cgm_artifacts=False)` (CLI: `--keep-cgm-artifacts`) scores them anyway.

**Data lags (Dec 7).** In real time, each source arrives late: CGM through Share is near live, pump data through tconnectsync is 25–75 min behind, and Garmin depends on watch syncs. Every dataset column is tagged with its source (`dataset.SOURCE_COLUMNS`). `run_backtest(..., lags={"pump": 45})` (CLI: `--lag pump=45`, repeatable) hides each source's last N minutes from every model, so scores reflect live use. Each forecaster must honour the lag of every source it reads. `backtest.assert_respects_lag` checks this for any model and any source, and the tests run it for every model. A new input (more Garmin data, annotations, anything else) only needs an entry in `SOURCE_COLUMNS` and a lag value. The real pump lag can be measured later: a Nightscout record's `_id` holds its upload time, so upload time minus `created_at` gives the delay.

Walk-forward by month: each model is fit on all data before a month and scored on that month. Every model is scored on the same rows (where all of them produced a forecast, actual BG exists, and pump data is present). Reports RMSE, MAE, MARD, bias and % within 20% at 30/60/120 min, overall, by month and by context (`post_meal`, `overnight`, `other`). Results are printed, not saved.

A forecaster implements `fit(train_df)` and `predict(df, horizons)`, and may only use rows `<= t` for row `t`. `tests/test_pipeline.py` checks every model for lookahead with `assert_causal`. Current models:

- `persistence`: BG stays flat.
- `linear_trend_15m`: extrapolates the last 15 min.
- `settings[...]`: oref0-style forecast from settings alone: BG falls by ISF × net insulin absorbed and rises by ISF/CR × carbs absorbed. Run with different settings, its error compares how well each set explains what happened. Since Dec 7 it uses one fixed set for the whole period: by default the latest `Default` profile (`--profile` picks another), plus any `--settings` files. The profile timeline is no longer used, because switches aren't reliably known. It's a reference for "what the pump's settings would predict", not ground truth.

## Autotune (retired Dec 7, 2026)

`pipeline/autotune.py` ran oref0 0.7.1 autotune day by day. It was removed along with `backend/autotune/` (the pinned oref0 install) rather than reworked for ADR-002. The reasons:
- **It doesn't serve the end goal.** It returns one ISF and one carb ratio for the whole day, has no notion of context (site, exercise, sleep), and tunes a single profile, so it says nothing about which profile to activate.
- **Profile switches break it.** It measures everything against the profile that was running. Across a stretch with profile changes, its insulin baseline is wrong unless the history is cut at every switch.
- **Control-IQ feedback biases it.** The loop corrects errors as they happen, so autotune tends to understate how far the settings are off.
- **Reworking it cost too much.** oref0 only takes file paths, so keeping it meant a temporary directory or a Node wrapper, plus Node on the Droplet if it ever ran there.

What carries forward is the idea of a deviation: observed BG change minus what insulin and carbs predict. The dataset and the `settings[...]` forecaster already compute this in Python, and settings estimation (roadmap priority 4) builds on it. If a third-party baseline is needed later, autotune can come back from git history (last present in commit `8484256`).

Notes from when it ran, for the record:
- Tandem boluses arrive as `Combo Bolus`, which oref0 ignores. They had to be relabelled `Meal Bolus` / `Correction Bolus`, or autotune silently saw no bolus insulin.
- It used one CGM uploader per day (whichever had the most readings), to avoid double counting.
- oref0 caps changes at +20% / −30% of the pump profile.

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

- Extended boluses arrive without their duration. **Handled since Dec 7** (`dataset.bolus_events`): the extended part is spread evenly over the gap between its two records. An unpaired record stays a single dose. How they arrive: tconnectsync writes each one as two `Combo Bolus` records 30 or 60 min apart. The first holds the carbs and the "now" part, the second the extended part. The second sits at the time the extension finished, so the gap is the duration (the user confirmed this matches their usual durations).
- **DIA is fixed at 5 h by Tandem** and can't be changed, so the dataset uses 5 h too. Humalog may act for less than that in practice. The user's other settings may compensate for it, or it may be a built-in error source in dosing. Keep this in mind when estimating ISF. A shorter DIA is worth testing later.
- Insulin is Humalog (since starting on Tandem), so the curve's 75-min peak fits.
- The pump's own IOB isn't in Nightscout (no `devicestatus` records; tconnectsync's IOB feature isn't enabled), so our IOB can't be checked against it from the data.
- Pump data stops on Oct 1, 2026: tconnectsync appears to have stopped syncing.
- Garmin HR is available from Jun 1 only (58% of rows).
- Profiles before the earliest Nightscout profile record are assumed to match it. The earliest record was a 1970 placeholder `Default` (2.4 U/day basal) that applied to Dec 8, 2025 → Feb 22, 2026. Fixed Dec 7: `ProfileTimeline` skips it. The backtest no longer uses the timeline (Dec 7): its settings model uses one fixed profile.
- **How profiles reach Nightscout (checked Dec 7):** tconnectsync doesn't log profile switches as events. Each sync (every 25–75 min) it reads the pump's current settings from Tandem Source and adds a new profile document if anything differs. Its `startDate` is the upload time, not the switch time, and a switch shorter than one sync is missed. There are 96 documents. Switches are frequent (often to an exercise profile for about 2 hours), and `Default` and `Active` each have two versions under the same name. Gaps: nothing before Feb 22, 2026 except the placeholder, and nothing from Jul 2 to Nov 14, 2026.
- The pump's own log has exact data that tconnectsync drops: each basal delivery event carries `profileBasalRate` and `algorithmRate`, and `LID_BASAL_RATE_CHANGE` marks "new profile" activations with the profile id. Nightscout's `Temp Basal` records only keep the delivered rate and a reason (`Algorithm`, `Profile`, `Suspended`).
- COB uses fixed linear absorption; real absorption varies by meal.
