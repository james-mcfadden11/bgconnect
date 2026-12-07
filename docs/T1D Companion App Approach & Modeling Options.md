# T1D Companion App: Approach & Modeling Options

Oct 31, 2026 · @James McFadden

## High-level approach

Treat it as two problems running at different speeds, with an LLM layer on top.

1. **Settings estimation (offline, daily/weekly).** Fit ISF, carb ratio, and basal by time of day from historical data. This is where recommendations come from; it doesn't need real-time data.
2. **Glucose forecasting (real time, 30–120 min ahead).** Predict where BG is heading from CGM, insulin on board (IOB), carbs on board (COB), and activity. Forecast accuracy also validates settings: better settings should forecast better.
3. **LLM interpretation layer.** Give the LLM tools that query model outputs and summaries (fitted parameters, residuals, forecast errors by context), not raw CGM streams. It interprets; it doesn't do the math.

## Modeling options

Start with autotune as the benchmark; a hybrid physiological + ML model is likely the best end state.

> **Update (Dec 7, 2026):** autotune was retired. It tunes one ISF and one carb ratio, ignores context, and breaks across profile switches. Persistence and the pump-settings forecast are the baselines now. See `06_modeling_pipeline.md`.

| Approach | What it is | Strengths | Weaknesses |
| --- | --- | --- | --- |
| Heuristic baseline (OpenAPS autotune) | Produces basal, ISF, and CR recommendations from Nightscout data | Already works with the existing Nightscout setup; gives every later model a benchmark | Heuristic, limited context (no activity/sleep) |
| Physiological models (Bergman minimal, Hovorka, UVA/Padova via `simglucose`) | Compartmental ODE models of glucose–insulin dynamics | Parameters map directly to ISF and CR; interpretable; fit per time-of-day block with Bayesian inference (PyMC/Stan) | Simplified physiology; fitting can be unstable |
| State-space / Kalman filtering | UKF or EKF on a minimal model, insulin sensitivity as a slowly drifting hidden state | Natural way to track real-time sensitivity; Garmin features (HR, stress, sleep, exercise) enter as covariates on the drift | More engineering; needs tuning of noise models |
| Statistical time series (ARX/ARIMAX) | Linear models with IOB, COB, HR as exogenous inputs | Cheap; strong at 30-min horizons; good sanity baseline | Degrades at longer horizons |
| Machine learning (gradient boosting, LSTM/Transformer) | Predict future BG deltas; see OhioT1DM benchmarks, GluPredKit | Most accurate short-term | Opaque; weak for producing settings |
| Hybrid | Physiological model + ML on its residuals | Interpretable parameters, with ML capturing exercise, sleep, and stress patterns | Two models to maintain |

## Data caveats

- **Control-IQ.** If enabled, delivered basal differs from programmed basal and the controller reacts to BG. Model delivered insulin, and expect the feedback loop to bias sensitivity estimates.
- **Pump sync lag (\~30 min).** The forecaster will sometimes miss a recent bolus. Widen forecast uncertainty when pump data is stale, or add quick manual logging.
- **CGM-only history.** Useful for baseline dynamics and circadian patterns, not for settings, since there's no insulin data to pair with it.
- **Safety.** Keep the app advisory: cap recommended changes at about 10% per step and review them with the endocrinologist.

## Next steps

- [x] Build a clean dataset on a 5-minute grid: CGM, delivered insulin, computed IOB/COB, and Garmin HR/sleep aligned to it. Pull from Nightscout/Mongo into Parquet.
- [x] Run autotune on it, and set up a backtest harness that scores forecast error at 30, 60, and 120 minutes, so every later model is compared the same way.

Both done Oct 31, 2026. See `06_modeling_pipeline.md` for how to run them and first results.
