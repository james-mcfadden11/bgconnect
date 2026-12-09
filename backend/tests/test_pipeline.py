"""Unit tests for the modeling pipeline (no network access needed)."""

import numpy as np
import pandas as pd
import pytest

from pipeline import insulin
from pipeline.artifacts import LINGER, SHORT, compression_low_frame, detect_compression_lows, parse_rule_overrides
from pipeline.backtest import assert_causal, assert_respects_lag, fixed_profile, monthly_folds, parse_lags, run_backtest
from pipeline.dataset import approximate_profile_name, basal_delivered, basal_reason, bin_events, bolus_events, glucose_frame, hours_since, insulin_frame, make_grid
from pipeline.forecasters import LinearTrend, Persistence, SettingsForecaster
from pipeline.settings import ProfileTimeline, Schedule, TherapySettings

TZ = "America/New_York"


def profile_doc(name: str, start: str, basal: float) -> dict:
    store = {"basal": [{"time": "00:00", "value": basal}], "sens": [{"time": "00:00", "value": 40}],
             "carbratio": [{"time": "00:00", "value": 15}], "dia": "5", "timezone": TZ}
    return {"defaultProfile": name, "startDate": start, "store": {name: store}}


def settings(**kw) -> TherapySettings:
    base = dict(
        name="test",
        basal=Schedule(((0, 0.4), (360, 0.6))),
        isf=Schedule.constant(40),
        carb_ratio=Schedule.constant(15),
        dia_hours=5.0,
        timezone=TZ,
    )
    return TherapySettings(**{**base, **kw})


def grid(hours: float, start: str = "2026-09-01 00:00") -> pd.DatetimeIndex:
    s = pd.Timestamp(start, tz="UTC")
    return make_grid(s, s + pd.Timedelta(hours=hours))


# -----------------------------------------------------------------------------
# Insulin curve
# -----------------------------------------------------------------------------


class TestInsulinCurve:
    def test_matches_oref0_exponential(self):
        # Reference values from oref0 0.7.1 lib/iob/calculate.js (dia 5h, peak 75m).
        minutes = np.array([0, 30, 75, 120, 180, 299])
        expected_iob = [1.0, 0.92497, 0.67264, 0.41058, 0.158796, 0.000007]
        expected_act = [0.0, 0.0043972, 0.00614068, 0.00526877, 0.0030909, 0.00001486]
        np.testing.assert_allclose(insulin.iob_fraction(minutes, 5, 75), expected_iob, atol=1e-6)
        np.testing.assert_allclose(insulin.insulin_activity(minutes, 5, 75), expected_act, atol=1e-8)

    def test_zero_after_dia(self):
        assert insulin.iob_fraction(np.array([300, 400]), 5, 75).tolist() == [0.0, 0.0]

    def test_causal_convolve_only_uses_past(self):
        x = np.array([0, 0, 1.0, 0, 0, 0])
        k = np.array([1.0, 0.5, 0.25])
        np.testing.assert_allclose(insulin.causal_convolve(x, k), [0, 0, 1, 0.5, 0.25, 0])

    def test_causal_convolve_nan_propagates_for_kernel_length(self):
        x = np.array([1.0, np.nan, 1.0, 1.0, 1.0])
        y = insulin.causal_convolve(x, np.array([1.0, 1.0]))
        assert np.isnan(y[1]) and np.isnan(y[2])
        assert y[3] == 2.0


# -----------------------------------------------------------------------------
# Dataset building
# -----------------------------------------------------------------------------


class TestBinning:
    def test_event_goes_in_bin_ending_after_it(self):
        g = grid(1)
        t = pd.Series([g[2] - pd.Timedelta(minutes=2), g[2]])  # both in (g[1], g[2]]
        out = bin_events(t, pd.Series([1.0, 2.0]), g)
        assert out[g[2]] == 3.0 and out[g[1]] == 0.0 and out[g[3]] == 0.0

    def test_glucose_prefers_main_uploader_and_fills_gaps(self):
        g = grid(1)
        ms = lambda ts: int(ts.timestamp() * 1000)  # noqa: E731
        entries = [
            {"_id": f"s{i}", "date": ms(g[i] - pd.Timedelta(minutes=1)), "sgv": 100 + i, "device": "share2"}
            for i in range(1, 8) if i != 4
        ] + [
            {"_id": f"p{i}", "date": ms(g[i] - pd.Timedelta(minutes=2)), "sgv": 200 + i, "device": "pump"}
            for i in (3, 4)
        ]
        df = glucose_frame(entries, g)
        assert df.loc[g[3], "bg"] == 103 and df.loc[g[3], "bg_source"] == "share2"
        assert df.loc[g[4], "bg"] == 204 and df.loc[g[4], "bg_source"] == "pump"

    def test_glucose_prefers_share_even_when_pump_has_more_readings(self):
        g = grid(1)
        ms = lambda ts: int(ts.timestamp() * 1000)  # noqa: E731
        entries = [
            {"_id": f"s{i}", "date": ms(g[i] - pd.Timedelta(minutes=1)), "sgv": 100 + i, "device": "share2"}
            for i in (2, 3)
        ] + [
            {"_id": f"p{i}", "date": ms(g[i] - pd.Timedelta(minutes=2)), "sgv": 200 + i, "device": "Pump (tconnectsync)"}
            for i in range(1, 8)
        ]
        df = glucose_frame(entries, g)
        assert (df.loc[g[2]:g[3], "bg_source"] == "share2").all()
        assert df.loc[g[2], "bg"] == 102 and df.loc[g[3], "bg"] == 103
        assert df.loc[g[1], "bg_source"] == "Pump (tconnectsync)" and df.loc[g[5], "bg"] == 205

    def test_hours_since_is_nan_before_first_event(self):
        g = grid(2)
        out = hours_since(pd.Series([g[6]]), g)
        assert out.iloc[:6].isna().all()
        assert out[g[6]] == 0 and out[g[12]] == pytest.approx(0.5)


class TestBasalDelivered:
    def test_rate_holds_until_next_event(self):
        g = grid(1)
        tb = pd.DataFrame({"t": [g[0] - pd.Timedelta(minutes=5), g[3]], "rate": [1.2, 0.0], "duration": [5, 5]})
        units = basal_delivered(tb, g)
        assert units[g[1]] == pytest.approx(0.1)  # 1.2 U/hr * 5 min
        assert units[g[3]] == pytest.approx(0.1)
        assert units[g[4]] == pytest.approx(0.0)

    def test_long_silence_is_unknown_not_zero(self):
        g = grid(3)
        tb = pd.DataFrame({"t": [g[0] - pd.Timedelta(minutes=5), g[30]], "rate": [0.6, 0.6], "duration": [5, 5]})
        units = basal_delivered(tb, g)
        assert units[g[0]] == pytest.approx(0.05)
        assert units[g[10]:g[29]].isna().all()
        assert units[g[31]] == pytest.approx(0.05)

    def test_basal_reason_follows_rate_events_and_is_none_when_unknown(self):
        g = grid(3)
        tb = pd.DataFrame({"t": [g[0] - pd.Timedelta(minutes=5), g[2], g[30]], "rate": [0.6, 0.0, 0.6],
                           "duration": [5, 5, 5], "reason": ["Algorithm", "Suspended", "Profile"]})
        reason = basal_reason(tb, g, basal_delivered(tb, g))
        assert reason[g[1]] == "Algorithm" and reason[g[3]] == "Suspended"
        assert reason[g[10]:g[29]].isna().all()  # long silence: basal unknown
        assert reason[g[31]] == "Profile"


def bolus(at: str, units: float, notes: str = "Standard Bolus", carbs=None) -> dict:
    return {"_id": at, "eventType": "Combo Bolus", "created_at": at, "insulin": units, "carbs": carbs, "notes": notes}


class TestExtendedBolus:
    def test_pair_spreads_extended_part_over_the_gap(self):
        ev = bolus_events([
            bolus("2026-11-09T05:34:00Z", 1.8, "Extended Bolus", carbs=50),
            bolus("2026-11-09T06:34:00Z", 1.2, "Extended Bolus"),
        ])
        assert ev["units"].sum() == pytest.approx(3.0)
        start = ev[ev["t"] == pd.Timestamp("2026-11-09T05:34:00Z")]
        assert start["units"].tolist() == [1.8]  # immediate part stays a single dose
        later = ev[ev["t"] > pd.Timestamp("2026-11-09T05:34:00Z")]
        assert len(later) == 60 and later["units"].nunique() == 1
        assert later["t"].max() == pd.Timestamp("2026-11-09T06:34:00Z")

    def test_binned_on_the_grid(self):
        g = pd.date_range("2026-11-09T05:30:00Z", periods=16, freq="5min")
        df = insulin_frame([
            bolus("2026-11-09T05:35:00Z", 1.0, "Extended Bolus (Override)", carbs=40),
            bolus("2026-11-09T06:05:00Z", 0.6, "Extended Bolus"),
        ], g)
        assert df.loc[g[1], "bolus_u"] == pytest.approx(1.0)
        assert df.loc[g[2]:g[7], "bolus_u"].tolist() == pytest.approx([0.1] * 6)  # 0.6 U over 30 min
        assert df.loc[g[8]:, "bolus_u"].sum() == 0

    def test_unpaired_extended_stays_instant(self):
        ev = bolus_events([bolus("2026-11-17T06:50:00Z", 1.36, "Extended Bolus")])
        assert ev["units"].tolist() == [1.36]

    def test_not_paired_when_second_has_carbs_or_gap_too_long(self):
        ev = bolus_events([
            bolus("2026-11-01T10:00:00Z", 1.0, "Extended Bolus", carbs=30),
            bolus("2026-11-01T11:00:00Z", 1.0, "Extended Bolus", carbs=20),
            bolus("2026-11-01T20:00:00Z", 1.0, "Extended Bolus"),
        ])
        assert len(ev) == 3

    def test_standard_bolus_between_pair_is_untouched(self):
        ev = bolus_events([
            bolus("2026-11-01T10:00:00Z", 1.0, "Extended Bolus", carbs=30),
            bolus("2026-11-01T10:10:00Z", 2.0),
            bolus("2026-11-01T10:30:00Z", 0.6, "Extended Bolus"),
        ])
        assert ev["units"].sum() == pytest.approx(3.6)
        assert (ev["units"] == 2.0).sum() == 1 and len(ev) == 32


# -----------------------------------------------------------------------------
# Settings
# -----------------------------------------------------------------------------


class TestSettings:
    def test_schedule_lookup_uses_local_time(self):
        s = settings()
        # 09:00 UTC is 05:00 EDT (before the 06:00 change); 11:00 UTC is 07:00 EDT.
        idx = pd.DatetimeIndex(["2026-09-01 09:00", "2026-09-01 11:00"], tz="UTC")
        assert s.lookup(idx)["basal_rate"].tolist() == [0.4, 0.6]

    def test_time_weighted_mean(self):
        assert Schedule(((0, 10), (720, 20))).time_weighted_mean() == 15

    def test_json_round_trip(self):
        s = settings(notes={"nightscout_start": "2026-01-01T00:00:00Z"})
        assert TherapySettings.from_dict(s.to_dict()) == s

    def test_timeline_picks_profile_by_start_date(self):
        tl = ProfileTimeline([profile_doc("B", "2026-06-01T00:00:00Z", 0.7), profile_doc("A", "2026-01-01T00:00:00Z", 0.5)])
        idx = pd.DatetimeIndex(["2026-05-01", "2026-07-01"], tz="UTC")
        out = tl.lookup(idx)
        assert out["basal_rate"].tolist() == [0.5, 0.7]
        assert out["profile_name"].tolist() == ["pump:A", "pump:B"]

    def test_timeline_skips_epoch_placeholder(self):
        tl = ProfileTimeline([profile_doc("Default", "1970-01-01T00:00:00Z", 0.1),
                              profile_doc("A", "2026-01-01T00:00:00Z", 0.5)])
        assert [s.name for s in tl.settings] == ["pump:A"]

    def test_approximate_profile_name_unknown_before_first_and_while_sync_off(self):
        tl = ProfileTimeline([profile_doc("A", "2026-06-01T00:00:00Z", 0.5),
                              profile_doc("B", "2026-11-14T21:53:00Z", 0.7)])
        g = pd.DatetimeIndex(["2026-05-01", "2026-06-15", "2026-07-03", "2026-08-01", "2026-11-15"], tz="UTC")
        assert approximate_profile_name(tl, g).tolist() == [None, "A", "A", None, "B"]


# -----------------------------------------------------------------------------
# Forecasters and backtest
# -----------------------------------------------------------------------------


def synthetic(days: int = 70, seed: int = 1) -> pd.DataFrame:
    g = grid(24 * days, "2026-04-01 00:00")
    rng = np.random.default_rng(seed)
    s = settings()
    df = pd.DataFrame(index=g)
    df["bg"] = 120 + 30 * np.sin(np.arange(len(g)) / 40) + rng.normal(0, 5, len(g))
    df["insulin_u"] = s.lookup(g)["basal_rate"] * 5 / 60
    df["carbs_g"] = 0.0
    df.loc[df.index[::288], "carbs_g"] = 45.0
    df.loc[df.index[::288], "insulin_u"] += 3.0
    df["pump_data_ok"] = True
    local = g.tz_convert(TZ)
    df["local_hour"] = local.hour + local.minute / 60
    return df


class TestForecasters:
    @pytest.mark.parametrize("model", [Persistence(), LinearTrend(15), SettingsForecaster(settings())])
    def test_no_lookahead(self, model):
        assert_causal(model, synthetic(days=3), cut=400)

    def test_linear_trend_extrapolates_line(self):
        g = grid(4)
        df = pd.DataFrame({"bg": 100 + 2.0 * np.arange(len(g))}, index=g)
        assert LinearTrend(15).predict(df, [30]).iloc[20, 0] == pytest.approx(152)

    def test_settings_forecast_flat_on_scheduled_basal(self):
        df = synthetic(days=2)
        df["carbs_g"] = 0.0
        df["insulin_u"] = settings().lookup(df.index)["basal_rate"] * 5 / 60
        pred = SettingsForecaster(settings()).predict(df, [60, 120])
        rows = pred.index[100:]
        np.testing.assert_allclose(pred.loc[rows, 120], df.loc[rows, "bg"], atol=1e-9)

    @pytest.mark.parametrize("model", [Persistence(), LinearTrend(15), SettingsForecaster(settings())])
    @pytest.mark.parametrize("source,lag", [("pump", 45), ("cgm", 10), ("garmin", 60)])
    def test_respects_data_lags(self, model, source, lag):
        # garmin: the synthetic data has no Garmin columns, so this only checks a source can be named.
        assert_respects_lag(model, synthetic(days=3), source, lag, cut=400)

    def test_lag_check_catches_a_model_that_ignores_the_lag(self):
        class UsesLatestInsulin:
            name = "cheater"

            def predict(self, df, horizons, lags=None):
                return pd.DataFrame({h: df["bg"] - 10 * df["insulin_u"] for h in horizons}, index=df.index)

        with pytest.raises(AssertionError):
            assert_respects_lag(UsesLatestInsulin(), synthetic(days=3), "pump", 45, cut=400)

    def test_settings_forecast_ignores_doses_inside_pump_lag(self):
        df = synthetic(days=1)
        df["carbs_g"] = 0.0
        df["insulin_u"] = settings().lookup(df.index)["basal_rate"] * 5 / 60
        with_bolus = df.copy()
        with_bolus.iloc[100, with_bolus.columns.get_loc("insulin_u")] += 1.0
        model, lags = SettingsForecaster(settings()), {"pump": 30}
        a, b = model.predict(df, [60], lags), model.predict(with_bolus, [60], lags)
        assert a.iloc[103, 0] == pytest.approx(b.iloc[103, 0])  # 15 min after: bolus not known yet
        assert b.iloc[110, 0] < a.iloc[110, 0] - 1  # 50 min after: known, lowers the forecast

    def test_settings_forecast_bolus_drops_bg_by_isf(self):
        df = synthetic(days=1)
        df["carbs_g"] = 0.0
        df["insulin_u"] = settings().lookup(df.index)["basal_rate"] * 5 / 60
        df.iloc[100, df.columns.get_loc("insulin_u")] += 1.0
        # Over a horizon longer than DIA, the whole 1 U acts: BG falls by ISF (40).
        pred = SettingsForecaster(settings()).predict(df, [300])
        assert pred.iloc[100, 0] - df["bg"].iloc[100] == pytest.approx(-40, abs=1e-6)


class TestBacktest:
    def test_folds_start_after_min_training(self):
        df = synthetic()
        folds = monthly_folds(df.index, min_train_days=28)
        assert folds[0][0] == pd.Timestamp("2026-05-01", tz="UTC")
        assert folds[-1][1] > df.index[-1]

    def test_unknown_lag_source_rejected(self):
        with pytest.raises(ValueError, match="Unknown data source"):
            run_backtest(synthetic(days=40), [Persistence()], lags={"pumps": 30})

    def test_parse_lags(self):
        assert parse_lags(["pump=45", "garmin=60"]) == {"pump": 45, "garmin": 60}
        for bad in ["pump=7", "pumps=30", "pump"]:
            with pytest.raises(ValueError):
                parse_lags([bad])

    def test_fixed_profile_uses_latest_version(self):
        old = settings(name="pump:Default", notes={"nightscout_start": "2026-03-01T00:00:00Z"}, isf=Schedule.constant(40))
        new = settings(name="pump:Default", notes={"nightscout_start": "2026-11-01T00:00:00Z"}, isf=Schedule.constant(50))
        other = settings(name="pump:Hip20", notes={"nightscout_start": "2026-12-01T00:00:00Z"})
        meta = {"profiles": [new.to_dict(), old.to_dict(), other.to_dict()]}
        fixed = fixed_profile(meta, "Default")
        assert fixed.isf == Schedule.constant(50) and fixed.name == "pump:Default (fixed)"
        with pytest.raises(ValueError, match="not found"):
            fixed_profile(meta, "Nope")

    def test_all_models_scored_on_same_rows(self):
        df = synthetic()
        df.iloc[5000:5010, df.columns.get_loc("insulin_u")] = np.nan  # settings model can't forecast here
        result = run_backtest(df, [Persistence(), SettingsForecaster(settings())])
        n = result.summary.pivot(index="model", columns="horizon", values="n")
        assert (n.nunique() == 1).all()
        assert set(result.summary["horizon"]) == {30, 60, 120}



    def test_cgm_artifacts_not_scored_unless_asked(self):
        df = synthetic()
        df["cgm_artifact"] = False
        df.iloc[12000:12600, df.columns.get_loc("cgm_artifact")] = True  # inside a scored fold
        skip = run_backtest(df, [Persistence()]).summary.set_index("horizon")["n"]
        keep = run_backtest(df, [Persistence()], exclude_cgm_artifacts=False).summary.set_index("horizon")["n"]
        assert (skip < keep).all()
        # 600 flagged rows, each lost as a start or a target (plus the h/5 rows whose target lands in the block).
        assert keep[30] - skip[30] == 600 + 6


# -----------------------------------------------------------------------------
# CGM artifacts: compression lows
# -----------------------------------------------------------------------------
# Synthetic shapes modelled on the user's labelled examples (worklog 2026-12-08).
# Readings every 5 min; "hours" is local time (3 = night, 14 = day).

FLAT = [140] * 10


def detect(values, hours=3.0, carbs_at=None, rules=None):
    bg = np.array(values, dtype=float)
    carbs = np.zeros(len(bg))
    if carbs_at is not None:
        carbs[carbs_at] = 20.0
    kw = {"rules": rules} if rules else {}
    return detect_compression_lows(bg, carbs, np.full(len(bg), hours), **kw)


SHORT_CL = FLAT + [138, 112, 88, 86, 87, 130, 145, 142] + FLAT * 2           # like A-D
LINGER_CL = FLAT + [138, 110, 70, 72, 75, 74, 73, 76, 72, 71, 74, 77, 73, 75, 100, 128, 138] + FLAT  # like Dec 7


class TestCompressionLows:
    def test_short_episode_flagged_from_fall_start_to_recovery_plus_margin(self):
        (e,) = detect(SHORT_CL)
        assert e.kind == SHORT
        assert (e.start, e.bottom, e.recovery, e.end) == (10, 13, 15, 17)
        assert e.pre_mg == 140 and e.bottom_mg == 86

    def test_flagged_in_daytime_too(self):
        assert [e.kind for e in detect(SHORT_CL, hours=14.0)] == [SHORT]

    def test_steady_fall_and_ramp_back_is_a_real_low(self):  # like G
        values = FLAT + [127, 114, 101, 88, 75, 62, 58, 60, 66, 74, 82, 90, 98, 106, 114, 122, 130] + FLAT
        assert detect(values) == []

    def test_overshoot_after_rebound_is_a_real_low(self):  # like E: fast carbs, not logged
        values = [100] * 10 + [98, 72, 60, 62, 100, 140, 160, 165] + [150] * 10
        assert detect(values) == []

    def test_carbs_logged_means_a_real_low(self):  # like H
        assert detect(SHORT_CL, carbs_at=14) == []

    def test_back_to_back_episode_measured_from_after_the_jump_up(self):  # like B
        values = [110] * 10 + [106, 164, 165, 150, 141, 116, 112, 144, 172, 172] + [170] * 10
        (e,) = detect(values)
        assert e.kind == SHORT and e.pre_mg == 157  # median of 164, 165, 150, 141

    def test_lingering_episode_at_night(self):
        (e,) = detect(LINGER_CL)
        assert e.kind == LINGER
        assert LINGER_CL[e.recovery] == 128 and e.end == e.recovery + 2

    def test_lingering_not_flagged_in_daytime_unless_configured(self):
        assert detect(LINGER_CL, hours=14.0) == []
        rules = parse_rule_overrides(["linger_night_only=false"])
        assert [e.kind for e in detect(LINGER_CL, hours=14.0, rules=rules)] == [LINGER]

    def test_lingering_must_stay_flat_while_low(self):  # like Jan 5 / Feb 28: drift
        values = FLAT + [138, 110, 70, 72, 68, 64, 60, 56, 52, 50, 48, 47, 46, 45, 100, 128, 138] + FLAT
        assert detect(values) == []

    def test_lingering_return_must_be_sudden(self):
        values = FLAT + [138, 110, 70, 72, 75, 74, 73, 76, 72, 71, 80, 88, 96, 104, 112, 120, 128, 136] + FLAT
        assert detect(values) == []

    def test_thresholds_come_from_the_rules(self):
        assert detect(SHORT_CL, rules=parse_rule_overrides(["min_depth_mg=60"])) == []
        assert len(detect(SHORT_CL, rules=parse_rule_overrides(["min_depth_mg=50"]))) == 1

    def test_parse_rule_overrides(self):
        r = parse_rule_overrides(["return_max_min=45", "overshoot_max_mg=30.5", "linger_night_only=False"])
        assert (r.return_max_min, r.overshoot_max_mg, r.linger_night_only) == (45, 30.5, False)
        for bad in ["nope=1", "min_depth_mg", "min_depth_mg=x", "linger_night_only=yes"]:
            with pytest.raises(ValueError):
                parse_rule_overrides([bad])

    def test_gaps_and_short_series_are_safe(self):
        assert detect([]) == [] and detect([120.0]) == []
        values = [np.nan] * 5 + SHORT_CL[5:]
        assert [e.kind for e in detect(values)] == [SHORT]

    def test_frame_marks_rows_and_kind(self):
        g = grid(len(SHORT_CL) * 5 / 60)[: len(SHORT_CL)]
        df = pd.DataFrame({"bg": SHORT_CL, "carbs_g": 0.0, "local_hour": 3.0}, index=g)
        out = compression_low_frame(df)
        assert out["cgm_artifact"].sum() == 8 and out["cgm_artifact"].iloc[10:18].all()
        assert set(out["cgm_artifact_kind"].dropna()) == {SHORT}

    def test_dataset_build_adds_flag_and_rules(self):
        from pipeline.dataset import LOOKAHEAD_COLUMNS, SOURCE_COLUMNS, build_dataset

        start = pd.Timestamp("2026-09-02 06:00", tz="UTC")  # 2 AM ET
        times = [start + pd.Timedelta(minutes=5 * k + 4) for k in range(len(SHORT_CL))]
        entries = [{"_id": f"e{k}", "date": int(t.timestamp() * 1000), "sgv": v, "device": "share2"}
                   for k, (t, v) in enumerate(zip(times, SHORT_CL))]
        ns = {"entries": entries, "treatments": [], "profiles": [profile_doc("Default", "2026-08-01T00:00:00Z", 0.5)]}
        df, meta = build_dataset(ns, start, start + pd.Timedelta(minutes=5 * len(SHORT_CL)))
        assert df["cgm_artifact"].sum() == 8
        assert meta["coverage"]["cgm_artifact_stretches"] == {SHORT: 1}
        assert meta["compression_low_rules"]["min_depth_mg"] == 30
        assert not set(LOOKAHEAD_COLUMNS) & {c for cols in SOURCE_COLUMNS.values() for c in cols}
