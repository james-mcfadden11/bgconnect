"""Run OpenAPS autotune (oref0) over cached Nightscout data.

This replaces oref0's `oref0-autotune` shell wrapper, which needs GNU date and
downloads its own data. We call its two Node steps directly, one day at a time,
feeding each day's output profile into the next day, as the wrapper does:

    oref0-autotune-prep  treatments.json profile.json entries.json pumpprofile.json
    oref0-autotune-core  autotune.json   profile.json pumpprofile.json

Adjustments to the Tandem/tconnectsync data so oref0 reads it correctly:
- "Combo Bolus" is not an event type oref0 recognises, so boluses would be
  silently dropped. They are relabelled "Meal Bolus" (with carbs) or
  "Correction Bolus" (without).
- The same CGM readings reach Nightscout from both Dexcom Share and the pump.
  Each day uses only the uploader with the most readings that day, so readings
  aren't double-counted and Share outages are covered by the pump's copy.
- Autotune tunes a single ISF and carb ratio, so the pump's schedules are
  flattened to their time-weighted daily mean as the starting point.

Usage (run `npm install` in backend/autotune first):
    python -m pipeline.autotune --start 2026-08-01 --end 2026-09-30
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from pipeline.config import AUTOTUNE_DIR, OREF0_BIN, RAW_DIR
from pipeline.settings import ProfileTimeline, TherapySettings

log = logging.getLogger(__name__)


def load_raw() -> dict[str, list[dict]]:
    def read(kind: str) -> list[dict]:
        rows: dict[str, dict] = {}
        for f in sorted((RAW_DIR / "nightscout" / kind).glob("*.json")):
            rows.update((str(r["_id"]), r) for r in json.loads(f.read_text()))
        return list(rows.values())

    profiles = RAW_DIR / "nightscout" / "profiles.json"
    if not profiles.exists():
        raise FileNotFoundError("No cached Nightscout data. Run `python -m pipeline.dataset` first.")
    return {"entries": read("entries"), "treatments": read("treatments"), "profiles": json.loads(profiles.read_text())}


def prepare_treatments(treatments: list[dict]) -> list[dict]:
    out = []
    for t in treatments:
        t = dict(t)
        if t.get("eventType") == "Combo Bolus":
            t["eventType"] = "Meal Bolus" if t.get("carbs") else "Correction Bolus"
        out.append(t)
    # oref0 walks pump history newest-first and skips out-of-order records.
    return sorted(out, key=lambda t: pd.Timestamp(t["created_at"]), reverse=True)


def single_source(entries: list[dict]) -> list[dict]:
    """Readings from whichever uploader has the most readings in this window."""
    rows = [e for e in entries if e.get("sgv")]
    if not rows:
        return []
    device = Counter(e.get("device") for e in rows).most_common(1)[0][0]
    return sorted((e for e in rows if e.get("device") == device), key=lambda e: e["date"], reverse=True)


def _window(rows: list[dict], key: str, start: pd.Timestamp, end: pd.Timestamp) -> list[dict]:
    if key == "date":
        lo, hi = start.value // 10**6, end.value // 10**6
        return [r for r in rows if lo <= r["date"] <= hi]
    return [r for r in rows if start <= pd.Timestamp(r[key]) <= end]


def _node(script: str, args: list[str], cwd: Path, tz: str) -> str:
    result = subprocess.run(
        [str(OREF0_BIN / script), *args], cwd=cwd, capture_output=True, text=True,
        env={**os.environ, "TZ": tz}, timeout=600,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{script} failed: {result.stderr[-2000:]}")
    return result.stdout


def run_autotune(start: date, end: date, pump: TherapySettings, run_dir: Path,
                 raw: dict[str, list[dict]] | None = None) -> TherapySettings:
    if not (OREF0_BIN / "oref0-autotune-core").exists():
        raise FileNotFoundError(f"oref0 not installed; run `npm install` in {OREF0_BIN.parent.parent}")
    raw = raw or load_raw()
    run_dir.mkdir(parents=True, exist_ok=True)
    tz = pump.timezone
    treatments = prepare_treatments(raw["treatments"])
    entries = raw["entries"]

    pump_profile = pump.to_oref0()
    (run_dir / "profile.pump.json").write_text(json.dumps(pump_profile, indent=2))
    profile = pump_profile
    day = start
    days_used = 0
    while day <= end:
        midnight = pd.Timestamp(day, tz=tz)
        day_entries = single_source(_window(entries, "date", midnight + pd.Timedelta(hours=4), midnight + pd.Timedelta(hours=28)))
        day_treatments = _window(treatments, "created_at", midnight - pd.Timedelta(hours=18), midnight + pd.Timedelta(hours=42))
        tag = day.isoformat()
        if len(day_entries) < 144:  # less than half a day of CGM
            log.info("%s: skipped, only %d CGM readings", tag, len(day_entries))
            day += timedelta(days=1)
            continue
        files = {
            "entries": run_dir / f"ns-entries.{tag}.json",
            "treatments": run_dir / f"ns-treatments.{tag}.json",
            "profile": run_dir / f"profile.{tag}.json",
        }
        files["entries"].write_text(json.dumps(day_entries))
        files["treatments"].write_text(json.dumps(day_treatments))
        files["profile"].write_text(json.dumps(profile))
        prepped = _node("oref0-autotune-prep", [str(files["treatments"]), str(files["profile"]), str(files["entries"]),
                                               str(run_dir / "profile.pump.json")], run_dir, tz)
        (run_dir / f"autotune.{tag}.json").write_text(prepped)
        try:
            new = _node("oref0-autotune-core", [str(run_dir / f"autotune.{tag}.json"), str(files["profile"]),
                                               str(run_dir / "profile.pump.json")], run_dir, tz)
            profile = json.loads(new)
            days_used += 1
            log.info("%s: ISF %.1f  CR %.1f  basal/day %.2f", tag, profile["isfProfile"]["sensitivities"][0]["sensitivity"],
                     profile["carb_ratio"], sum(b["rate"] for b in profile["basalprofile"]))
        except (RuntimeError, json.JSONDecodeError) as e:
            log.warning("%s: autotune-core failed, keeping previous profile (%s)", tag, str(e)[:200])
        day += timedelta(days=1)

    (run_dir / "profile.json").write_text(json.dumps(profile, indent=2))
    tuned = TherapySettings.from_oref0(profile, name=f"autotune:{start}..{end}", timezone=tz,
                                       carb_absorption_hours=pump.carb_absorption_hours)
    tuned = TherapySettings(**{**tuned.__dict__, "notes": {
        "source": "oref0 autotune 0.7.1", "start": str(start), "end": str(end), "days_used": days_used,
        "pump_profile": pump.name,
    }})
    tuned.save(run_dir / "settings.json")
    (run_dir / "recommendations.md").write_text(recommendations(pump, tuned))
    return tuned


def recommendations(pump: TherapySettings, tuned: TherapySettings) -> str:
    def pct(a: float, b: float) -> str:
        return f"{100 * (b - a) / a:+.0f}%" if a else "n/a"

    lines = [
        f"# Autotune: {tuned.notes.get('start')} to {tuned.notes.get('end')}",
        "",
        f"Compared with pump profile `{pump.name}`. Days tuned: {tuned.notes.get('days_used')}.",
        "Advisory only: review with your endocrinologist, and change settings at most ~10% per step.",
        "",
        "| Setting | Pump | Autotune | Change |",
        "| --- | --- | --- | --- |",
    ]
    isf_p, isf_t = pump.isf.time_weighted_mean(), tuned.isf.time_weighted_mean()
    cr_p, cr_t = pump.carb_ratio.time_weighted_mean(), tuned.carb_ratio.time_weighted_mean()
    lines.append(f"| ISF (mg/dL/U, daily mean) | {isf_p:.1f} | {isf_t:.1f} | {pct(isf_p, isf_t)} |")
    lines.append(f"| Carb ratio (g/U, daily mean) | {cr_p:.1f} | {cr_t:.1f} | {pct(cr_p, cr_t)} |")
    bp, bt = sum(pump.basal.hourly()), sum(tuned.basal.hourly())
    lines.append(f"| Total daily basal (U) | {bp:.2f} | {bt:.2f} | {pct(bp, bt)} |")
    lines += ["", "## Basal by hour (U/hr)", "", "| Hour | Pump | Autotune | Change |", "| --- | --- | --- | --- |"]
    for h, (a, b) in enumerate(zip(pump.basal.hourly(), tuned.basal.hourly())):
        lines.append(f"| {h:02d}:00 | {a:.3f} | {b:.3f} | {pct(a, b)} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", required=True, help="first local date to tune, e.g. 2026-08-01")
    parser.add_argument("--end", required=True, help="last local date to tune (inclusive)")
    parser.add_argument("--profile", help="Nightscout profile name to start from (default: latest active)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    raw = load_raw()
    timeline = ProfileTimeline(raw["profiles"])
    pump = timeline.latest
    if args.profile:
        pump = next(s for s in reversed(timeline.settings) if s.name == f"pump:{args.profile}")
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)
    run_dir = AUTOTUNE_DIR / f"{start}_{end}"
    tuned = run_autotune(start, end, pump, run_dir, raw)
    print((run_dir / "recommendations.md").read_text())
    print(f"Settings for the backtest: {run_dir / 'settings.json'}")


if __name__ == "__main__":
    main()
