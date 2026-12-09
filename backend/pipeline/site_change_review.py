"""Site-change backfill review (rules v3). Read-only: prints only, saves nothing.

Lists past site changes inferred from Nightscout, for the user to review by hand:
  - confirmed: tconnectsync "Cannula Filled" records, plus site changes logged in the app
  - likely: manual 0.7 U boluses with no carbs, chained between confirmed changes
    (48-108 h after the previous change, closest to 72 h; time of day counts a little)
  - pairs: a 0.7 U bolus within 24 h of a cannula fill (set aside for review)
  - gaps: more than 108 h between changes, with evenly spaced proposed times and the
    manual no-carb boluses within 12 h of each as evidence

The user's decisions on these lists are recorded in docs/worklog/2026-12-08.md
("Site-change backfill"); they are not applied here.

Run from backend/ (pulls from Nightscout, so ask first):
    PYTHONDONTWRITEBYTECODE=1 .venv/bin/python -m pipeline.site_change_review
"""
import hashlib
import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv

ET = ZoneInfo("America/New_York")
START = datetime(2025, 12, 8, tzinfo=timezone.utc)  # pump data complete from here
EVENT_TYPES = ["Site Change", "Combo Bolus", "Bolus", "Correction Bolus", "Meal Bolus"]
NOT_MANUAL = ("Automatic Bolus", "Extended Bolus")  # Control-IQ / extended, not a site-change bolus
SITE_BOLUS_U = 0.7

LO_H, HI_H, TARGET_H = 48, 108, 72  # chain window and target spacing
AMBIGUOUS_H = 126                   # gaps up to this: one change or a long wear
PAIR_H = 24                         # 0.7 U bolus this close to a cannula fill -> review
MERGE_H = 2                         # same event

# Site changes logged in the app (production annotations, ET).
LOGGED = [
    datetime(2026, 12, 2, 22, 16, tzinfo=ET),
    datetime(2026, 12, 5, 22, 16, tzinfo=ET),
]


def hrs(a: datetime, b: datetime) -> float:
    return (b - a).total_seconds() / 3600


def fmt(dt: datetime) -> str:
    return f"{dt.astimezone(ET):%a %b %d %H:%M}"


def ts(t: dict) -> datetime:
    return datetime.fromisoformat(t["created_at"].replace("Z", "+00:00"))


def tod(dt: datetime) -> float:
    h = dt.astimezone(ET).hour
    if h >= 20 or h < 2:
        return 0.5
    if 13 <= h < 20:
        return 0.3
    if 7 <= h < 11:
        return 0.2
    return 0.0


def fetch(event_type: str, start: datetime, end: datetime) -> list[dict]:
    url = os.environ["NIGHTSCOUT_URL"].rstrip("/") + "/api/v1/treatments.json"
    headers = {"api-secret": hashlib.sha1(os.environ["NIGHTSCOUT_API_SECRET"].encode()).hexdigest()}
    out: list[dict] = []
    s = start
    with httpx.Client(timeout=60) as client:
        while s < end:  # monthly chunks keep each response under the count cap
            e = min(s + timedelta(days=31), end)
            r = client.get(url, headers=headers, params={
                "find[eventType]": event_type,
                "find[created_at][$gte]": s.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "find[created_at][$lt]": e.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                "count": 10000,
            })
            r.raise_for_status()
            chunk = r.json()
            if len(chunk) >= 10000:
                raise RuntimeError(f"hit the count cap for {event_type} at {s}")
            out += chunk
            s = e
    return out


def main() -> None:
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    end = datetime.now(timezone.utc)
    treatments = {et: fetch(et, START, end) for et in EVENT_TYPES}
    print("fetched:", {k: len(v) for k, v in treatments.items()})

    site = treatments.pop("Site Change")
    boluses = [t for v in treatments.values() for t in v if t.get("insulin")]
    manual_nocarb = [t for t in boluses if not t.get("carbs")
                     and not any(n in (t.get("notes") or "") for n in NOT_MANUAL)]

    # Confirmed: cannula fills + logged entries, merged when within MERGE_H.
    conf = [{"t": ts(t), "src": "cannula"} for t in site if "Cannula" in (t.get("notes") or "")]
    conf += [{"t": l, "src": "logged"} for l in LOGGED]
    conf.sort(key=lambda c: c["t"])
    anchors: list[dict] = []
    for c in conf:
        if anchors and hrs(anchors[-1]["t"], c["t"]) < MERGE_H:
            anchors[-1]["src"] += "+" + c["src"]
        else:
            anchors.append(c)

    site_boluses = sorted(
        ({"t": ts(t), "note": (t.get("notes") or "")[:28]} for t in manual_nocarb
         if abs(float(t["insulin"]) - SITE_BOLUS_U) < 0.005),
        key=lambda b: b["t"],
    )
    pairs, free = [], []
    for b in site_boluses:
        near = min(anchors, key=lambda a: abs(hrs(a["t"], b["t"])))
        d = hrs(near["t"], b["t"])
        if abs(d) < MERGE_H:
            near["src"] += "+bolus0.7"
        elif abs(d) < PAIR_H:
            pairs.append((b, near, d))
        else:
            free.append(b)

    # Chain 0.7 U boluses between consecutive confirmed changes.
    seq = [dict(a, kind="confirmed") for a in anchors]
    bounds = anchors + [{"t": end, "src": "now"}]
    used: set[int] = set()
    for a, b in zip(bounds, bounds[1:]):
        prev = a["t"]
        while hrs(prev, b["t"]) > HI_H:
            win = [x for x in free if LO_H <= hrs(prev, x["t"]) <= HI_H and hrs(x["t"], b["t"]) >= 36]
            if win:
                pick = max(win, key=lambda x: tod(x["t"]) - abs(hrs(prev, x["t"]) - TARGET_H) / 12)
            else:
                later = [x for x in free if hrs(prev, x["t"]) > HI_H and hrs(x["t"], b["t"]) >= 36]
                if not later:
                    break
                pick = later[0]
            used.add(id(pick))
            seq.append({"t": pick["t"], "src": "bolus0.7", "kind": "likely"})
            prev = pick["t"]
    seq.sort(key=lambda s: s["t"])
    unused = [x for x in free if id(x) not in used]

    print(f"\nconfirmed {len(anchors)}, likely {len(seq) - len(anchors)}, "
          f"pairs {len(pairs)}, unused 0.7 U {len(unused)}")
    print(f"\n{'ET time':<17} {'kind':<10} {'h since prev':>12}  source")
    prev_t = None
    for s in seq:
        d = hrs(prev_t, s["t"]) if prev_t else None
        flag = "   <-- GAP" if d and d > HI_H else ""
        print(f"{fmt(s['t'])}  {s['kind']:<10} {'' if d is None else f'{d:.1f}':>12}  {s['src']}{flag}")
        prev_t = s["t"]
    g = sorted(hrs(a["t"], b["t"]) for a, b in zip(seq, seq[1:]))
    print("\nspacing (h): min %.1f p25 %.1f median %.1f p75 %.1f max %.1f"
          % (g[0], g[len(g) // 4], g[len(g) // 2], g[3 * len(g) // 4], g[-1]))
    print("by hour (ET):", sorted(Counter(s["t"].astimezone(ET).hour for s in seq).items()))

    print(f"\nPAIRS: 0.7 U bolus within {PAIR_H} h of a cannula fill (bolus not in the sequence)")
    for b, a, d in pairs:
        print(f"  bolus {fmt(b['t'])}  {d:+.1f} h from cannula {fmt(a['t'])}  ({b['note']})")

    print("\nUNUSED 0.7 U boluses (not chosen, not near a cannula fill)")
    for b in unused:
        print(f"  {fmt(b['t'])}  ({b['note']})")

    print("\nGAP REVIEW")
    n_gap = n_missing = 0
    for a, b in zip(seq, seq[1:]):
        gap = hrs(a["t"], b["t"])
        if gap <= HI_H:
            continue
        n_gap += 1
        n = max(1, round(gap / TARGET_H) - 1)
        n_missing += n
        tag = "  [one change or a long wear]" if gap <= AMBIGUOUS_H else ""
        print(f"\nG{n_gap}: {fmt(a['t'])} ({a['kind']}) -> {fmt(b['t'])} ({b['kind']})  "
              f"{gap:.0f} h = {gap / 24:.1f} d, est. missing {n}{tag}")
        for k in range(1, n + 1):
            p = a["t"] + (b["t"] - a["t"]) * k / (n + 1)
            ev = sorted((t for t in manual_nocarb if abs(hrs(p, ts(t))) <= 12), key=ts)
            evs = "; ".join(f"{ts(t).astimezone(ET):%a %H:%M} {float(t['insulin']):.2f}U" for t in ev) or "nothing"
            print(f"   proposed {fmt(p)}   nearby manual no-carb boluses: {evs}")
    print(f"\n{n_gap} gaps, about {n_missing} missing changes")


if __name__ == "__main__":
    main()
