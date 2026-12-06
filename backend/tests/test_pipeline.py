"""Unit tests for the modeling pipeline (no network access needed)."""

import numpy as np
import pandas as pd
import pytest

from pipeline import insulin
from pipeline.autotune import prepare_treatments, single_source
from pipeline.backtest import assert_causal, monthly_folds, run_backtest
from pipeline.dataset import basal_delivered, bin_events, glucose_frame, hours_since, make_grid
from pipeline.forecasters import LinearTrend, Persistence, SettingsForecaster
from pipeline.settings import ProfileTimeline, Schedule, TherapySettings

TZ = "America/New_York"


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

    def test_oref0_round_trip_keeps_basal(self):
        s = settings()
        back = TherapySettings.from_oref0(s.to_oref0(), name="x", timezone=TZ)
        assert back.basal == s.basal and back.isf == s.isf

    def test_json_round_trip(self):
        s = settings(notes={"nightscout_start": "2026-01-01T00:00:00Z"})
        assert TherapySettings.from_dict(s.to_dict()) == s

    def test_timeline_picks_profile_by_start_date(self):
        def doc(name, start, basal):
            store = {"basal": [{"time": "00:00", "value": basal}], "sens": [{"time": "00:00", "value": 40}],
                     "carbratio": [{"time": "00:00", "value": 15}], "dia": "5", "timezone": TZ}
            return {"defaultProfile": name, "startDate": start, "store": {name: store}}

        tl = ProfileTimeline([doc("B", "2026-06-01T00:00:00Z", 0.7), doc("A", "1970-01-01T00:00:00Z", 0.5)])
        idx = pd.DatetimeIndex(["2026-05-01", "2026-07-01"], tz="UTC")
        out = tl.lookup(idx)
        assert out["basal_rate"].tolist() == [0.5, 0.7]
        assert out["profile_name"].tolist() == ["pump:A", "pump:B"]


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

    def test_all_models_scored_on_same_rows(self):
        df = synthetic()
        df.iloc[5000:5010, df.columns.get_loc("insulin_u")] = np.nan  # settings model can't forecast here
        result = run_backtest(df, [Persistence(), SettingsForecaster(settings())])
        n = result.summary.pivot(index="model", columns="horizon", values="n")
        assert (n.nunique() == 1).all()
        assert set(result.summary["horizon"]) == {30, 60, 120}


# -----------------------------------------------------------------------------
# Autotune input preparation
# -----------------------------------------------------------------------------


class TestAutotunePrep:
    def test_combo_bolus_relabelled_and_sorted_newest_first(self):
        out = prepare_treatments([
            {"eventType": "Combo Bolus", "insulin": 2, "carbs": 30, "created_at": "2026-09-01T10:00:00Z"},
            {"eventType": "Combo Bolus", "insulin": 1, "carbs": None, "created_at": "2026-09-01T12:00:00Z"},
            {"eventType": "Temp Basal", "rate": 0.5, "created_at": "2026-09-01T11:00:00Z"},
        ])
        assert [t["eventType"] for t in out] == ["Correction Bolus", "Temp Basal", "Meal Bolus"]

    def test_single_source_picks_busiest_uploader(self):
        rows = [{"device": "a", "sgv": 100, "date": i} for i in range(3)] + [{"device": "b", "sgv": 100, "date": 9}]
        out = single_source(rows)
        assert {r["device"] for r in out} == {"a"} and [r["date"] for r in out] == [2, 1, 0]
