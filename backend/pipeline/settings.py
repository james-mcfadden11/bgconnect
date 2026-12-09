"""Therapy settings (basal, ISF, carb ratio by time of day) and conversions.

Settings come from Nightscout profiles (what the pump was set to) and
hand-written JSON. Both convert to TherapySettings so forecasters and reports
can compare them directly.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from pipeline.config import DEFAULT_CARB_ABSORPTION_HOURS, DEFAULT_PEAK_MINUTES


@dataclass(frozen=True)
class Schedule:
    """Piecewise-constant daily schedule: (minutes since local midnight, value)."""

    entries: tuple[tuple[int, float], ...]

    def __post_init__(self) -> None:
        if not self.entries or self.entries[0][0] != 0:
            raise ValueError("Schedule must start at minute 0")
        starts = [m for m, _ in self.entries]
        if starts != sorted(starts):
            raise ValueError("Schedule entries must be sorted by start time")

    @classmethod
    def constant(cls, value: float) -> Schedule:
        return cls(((0, float(value)),))

    def at(self, minutes_of_day: np.ndarray) -> np.ndarray:
        starts = np.array([m for m, _ in self.entries])
        values = np.array([v for _, v in self.entries], dtype=float)
        idx = np.searchsorted(starts, np.asarray(minutes_of_day), side="right") - 1
        return values[idx]

    def time_weighted_mean(self) -> float:
        bounds = [m for m, _ in self.entries] + [1440]
        return float(sum(v * (bounds[i + 1] - bounds[i]) for i, (_, v) in enumerate(self.entries)) / 1440)

    def hourly(self) -> list[float]:
        return [float(v) for v in self.at(np.arange(24) * 60)]

    def to_list(self) -> list[dict[str, Any]]:
        return [{"time": f"{m // 60:02d}:{m % 60:02d}", "value": v} for m, v in self.entries]

    @classmethod
    def from_list(cls, items: list[dict[str, Any]]) -> Schedule:
        def minutes(item: dict[str, Any]) -> int:
            if "timeAsSeconds" in item:
                return int(item["timeAsSeconds"]) // 60
            h, m = str(item["time"]).split(":")[:2]
            return int(h) * 60 + int(m)

        return cls(tuple(sorted((minutes(i), float(i["value"])) for i in items)))


@dataclass(frozen=True)
class TherapySettings:
    name: str
    basal: Schedule  # U/hr
    isf: Schedule  # mg/dL per U
    carb_ratio: Schedule  # g per U
    dia_hours: float
    timezone: str
    peak_minutes: float = DEFAULT_PEAK_MINUTES
    carb_absorption_hours: float = DEFAULT_CARB_ABSORPTION_HOURS
    notes: dict[str, Any] = field(default_factory=dict, compare=False)

    def lookup(self, index: pd.DatetimeIndex) -> pd.DataFrame:
        """Scheduled basal rate, ISF and carb ratio at each (UTC) timestamp."""
        local = index.tz_convert(self.timezone)
        minutes = np.asarray(local.hour * 60 + local.minute)
        return pd.DataFrame(
            {
                "basal_rate": self.basal.at(minutes),
                "isf": self.isf.at(minutes),
                "carb_ratio": self.carb_ratio.at(minutes),
            },
            index=index,
        )

    def renamed(self, name: str) -> TherapySettings:
        return replace(self, name=name)

    # --- JSON -----------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "basal": self.basal.to_list(),
            "isf": self.isf.to_list(),
            "carb_ratio": self.carb_ratio.to_list(),
            "dia_hours": self.dia_hours,
            "timezone": self.timezone,
            "peak_minutes": self.peak_minutes,
            "carb_absorption_hours": self.carb_absorption_hours,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> TherapySettings:
        return cls(
            name=d["name"],
            basal=Schedule.from_list(d["basal"]),
            isf=Schedule.from_list(d["isf"]),
            carb_ratio=Schedule.from_list(d["carb_ratio"]),
            dia_hours=float(d["dia_hours"]),
            timezone=d["timezone"],
            peak_minutes=float(d.get("peak_minutes", DEFAULT_PEAK_MINUTES)),
            carb_absorption_hours=float(d.get("carb_absorption_hours", DEFAULT_CARB_ABSORPTION_HOURS)),
            notes=d.get("notes", {}),
        )

    def save(self, path: Path) -> None:
        path.write_text(json.dumps(self.to_dict(), indent=2))

    @classmethod
    def load(cls, path: Path) -> TherapySettings:
        return cls.from_dict(json.loads(Path(path).read_text()))

    # --- Nightscout -----------------------------------------------------------

    @classmethod
    def from_nightscout(cls, profile_doc: dict[str, Any], store_name: str | None = None) -> TherapySettings:
        name = store_name or profile_doc["defaultProfile"]
        store = profile_doc["store"][name]
        return cls(
            name=f"pump:{name}",
            basal=Schedule.from_list(store["basal"]),
            isf=Schedule.from_list(store["sens"]),
            carb_ratio=Schedule.from_list(store["carbratio"]),
            dia_hours=float(store.get("dia", 5)),
            timezone=store.get("timezone") or "UTC",
            notes={"nightscout_start": profile_doc.get("startDate")},
        )


class ProfileTimeline:
    """Which Nightscout profile was active when. Profiles apply from their
    startDate until the next one; the earliest profile is assumed to apply
    before its own startDate too (Nightscout only keeps recent history)."""

    name = "pump:as_set"

    def __init__(self, profile_docs: list[dict[str, Any]]) -> None:
        # Nightscout's own placeholder profile is dated at the Unix epoch (1970)
        # and isn't a real pump setting, so it's left out.
        real = [d for d in profile_docs if pd.Timestamp(d["startDate"]).year >= 2000]
        self._init(sorted((TherapySettings.from_nightscout(d) for d in real),
                          key=lambda s: pd.Timestamp(s.notes["nightscout_start"])))

    @classmethod
    def from_settings(cls, settings: list[TherapySettings]) -> ProfileTimeline:
        """Rebuild from TherapySettings whose notes carry nightscout_start."""
        timeline = cls.__new__(cls)
        timeline._init(sorted(settings, key=lambda s: pd.Timestamp(s.notes["nightscout_start"])))
        return timeline

    def _init(self, settings: list[TherapySettings]) -> None:
        if not settings:
            raise ValueError("No Nightscout profiles found")
        self.settings = settings
        self.starts = pd.DatetimeIndex(
            [pd.Timestamp(s.notes["nightscout_start"]) for s in settings]
        ).tz_convert("UTC")

    @property
    def latest(self) -> TherapySettings:
        return self.settings[-1]

    # Curve parameters, so a timeline can stand in for TherapySettings in forecasters.
    @property
    def dia_hours(self) -> float:
        return self.latest.dia_hours

    @property
    def peak_minutes(self) -> float:
        return self.latest.peak_minutes

    @property
    def carb_absorption_hours(self) -> float:
        return self.latest.carb_absorption_hours

    def active_at(self, ts: pd.Timestamp) -> TherapySettings:
        idx = max(int(self.starts.searchsorted(ts, side="right")) - 1, 0)
        return self.settings[idx]

    def lookup(self, index: pd.DatetimeIndex) -> pd.DataFrame:
        idx = np.maximum(self.starts.searchsorted(index, side="right") - 1, 0)
        out = pd.DataFrame(index=index, columns=["basal_rate", "isf", "carb_ratio"], dtype=float)
        names = np.empty(len(index), dtype=object)
        for i in np.unique(idx):
            rows = idx == i
            out.loc[rows] = self.settings[i].lookup(index[rows]).to_numpy()
            names[rows] = self.settings[i].name
        out["profile_name"] = names
        return out
