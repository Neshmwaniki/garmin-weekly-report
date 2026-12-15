"""
Health signals — the deterministic engine behind the illness early-warning,
the daily morning check and the weekly "what's off" ranking.

Everything here is plain Python over a small day-by-day store kept in the repo:

    data/daily_series.json   one row per calendar day (nightly HRV, RHR, sleep,
                             breathing rate, load...) — grows by a few rows a day
    data/health_log.json     YOUR labels: illness episodes and "that wasn't
                             illness" flags. This is how the model learns.
    data/signal_model.json   weights + thresholds, re-fitted from the labels

The illness signal
------------------
For the night ending on day D, each metric is compared with your own baseline
(days D-30 … D-4, so a brewing dip doesn't drag its own baseline down):

    hrv_z   3-night mean of (HRV - baseline) / SD     -> counts when BELOW normal
    rhr_z   3-day mean of (RHR - baseline) / SD       -> counts when ABOVE normal
    resp_z  sleep breathing rate vs baseline          -> counts when ABOVE normal
    shr_z   average sleeping HR vs baseline           -> counts when ABOVE normal

    score = Σ weight × deficit   (+ a persistence bonus when 2+ of the last 3
                                   nights sit ≥1 SD under your HRV normal)

Levels: CLEAR < WATCH < EARLY WARNING (amber) < STRONG SIGNAL (red).
Only amber/red send a morning email. Thresholds are re-fitted every time you
log an event, choosing the strictest amber line that still catches every
illness you've logged, while dropping as many "not illness" flags as possible.

This is a pattern detector on your own data, not a diagnosis.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics as st
from datetime import date, datetime, timedelta, timezone

DATA_DIR = "data"
SERIES_PATH = os.path.join(DATA_DIR, "daily_series.json")
LOG_PATH = os.path.join(DATA_DIR, "health_log.json")
MODEL_PATH = os.path.join(DATA_DIR, "signal_model.json")

# Status palette (dataviz status roles) — always shown with an icon + label.
LEVELS = {
    "CLEAR":  {"rank": 0, "label": "Clear",          "color": "#0aac23", "emoji": "🟢", "icon": "shield-check"},
    "WATCH":  {"rank": 1, "label": "Watch",          "color": "#fbb315", "emoji": "🟡", "icon": "eye"},
    "AMBER":  {"rank": 2, "label": "Early warning",  "color": "#f18a59", "emoji": "🟠", "icon": "shield-alert"},
    "RED":    {"rank": 3, "label": "Strong signal",  "color": "#dc3c3d", "emoji": "🔴", "icon": "thermometer"},
    "NODATA": {"rank": -1, "label": "No data",       "color": "#474747", "emoji": "⚪", "icon": "circle-dashed"},
}

DEFAULT_MODEL = {
    "version": 1,
    "weights": {"hrv": 1.5, "rhr": 0.75, "resp": 0.75, "shr": 0.5, "persistence": 0.5},
    "thresholds": {"watch": 1.5, "amber": 2.25, "red": 4.0},
    "baseline_window": [4, 30],     # days back: (nearest, farthest)
    "min_baseline_days": 14,
    "sd_floor": {"hrv": 3.0, "rhr": 1.0, "resp": 0.5, "shr": 1.0},
    "calibration": None,
}

LABEL_KINDS = {
    "illness":          "Illness (cold, flu, bug…)",
    "fought_off":       "Felt something coming, fought it off",
    "training_fatigue": "Training fatigue / hard sessions",
    "work_stress":      "Work or life stress",
    "poor_sleep":       "Just a bad night or two",
    "false_alarm":      "No idea — felt fine",
}
NON_ILLNESS = {k for k in LABEL_KINDS if k != "illness"}


# ---------------------------------------------------------------- storage

def _load(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def _save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, sort_keys=True, ensure_ascii=False)
        f.write("\n")


def load_series() -> dict:
    return _load(SERIES_PATH, {})


def save_series(series: dict) -> None:
    _save(SERIES_PATH, series)


def load_log() -> dict:
    return _load(LOG_PATH, {"episodes": [], "flags": []})


def save_log(log: dict) -> None:
    _save(LOG_PATH, log)


def load_model() -> dict:
    m = _load(MODEL_PATH, None)
    if not m:
        return json.loads(json.dumps(DEFAULT_MODEL))
    merged = json.loads(json.dumps(DEFAULT_MODEL))
    for k, v in m.items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k].update(v)
        else:
            merged[k] = v
    return merged


def save_model(model: dict) -> None:
    _save(MODEL_PATH, model)


# ---------------------------------------------------------------- Garmin → day row

def _g(d, *keys):
    for k in keys:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def pull_day(client, iso: str) -> dict:
    """One day's row from Garmin Connect. Every call is independent so a
    single failing endpoint doesn't blank the rest of the day."""
    row = {}
    try:
        hrv = client.get_hrv_data(iso)
        row["hrv"] = _g(hrv, "hrvSummary", "lastNightAvg")
        row["hrv_status"] = _g(hrv, "hrvSummary", "status")
    except Exception as e:
        print(f"  hrv pull failed for {iso}: {e}")
    try:
        s = client.get_stats(iso) or {}
        row["rhr"] = s.get("restingHeartRate")
        row["stress"] = s.get("averageStressLevel")
        row["bb_high"] = s.get("bodyBatteryHighestValue")
        row["steps"] = s.get("totalSteps")
        row["intensity"] = (s.get("moderateIntensityMinutes") or 0) + 2 * (s.get("vigorousIntensityMinutes") or 0)
    except Exception as e:
        print(f"  stats pull failed for {iso}: {e}")
    try:
        dto = _g(client.get_sleep_data(iso), "dailySleepDTO") or {}
        row["sleep_s"] = dto.get("sleepTimeSeconds")
        row["sleep_score"] = _g(dto, "sleepScores", "overall", "value")
        row["awake_s"] = dto.get("awakeSleepSeconds")
        row["rem_s"] = dto.get("remSleepSeconds")
        row["deep_s"] = dto.get("deepSleepSeconds")
        row["resp"] = dto.get("averageRespirationValue")
        row["sleep_hr"] = dto.get("avgHeartRate")
        row["sleep_start_local"] = dto.get("sleepStartTimestampLocal")
    except Exception as e:
        print(f"  sleep pull failed for {iso}: {e}")
    return {k: v for k, v in row.items() if v is not None}


def row_from_report(r: dict) -> dict:
    """Map a weekly report's daily_data row onto the series schema."""
    hrv = r.get("avg_overnight_hrv") or r.get("hrv_last_night")
    out = {
        "hrv": hrv, "hrv_status": r.get("hrv_status"), "rhr": r.get("resting_hr"),
        "stress": r.get("avg_stress"), "bb_high": r.get("body_battery_high"),
        "steps": r.get("steps"), "intensity": r.get("intensity_minutes"),
        "sleep_s": r.get("sleep_seconds"), "sleep_score": r.get("sleep_score"),
        "awake_s": r.get("awake_seconds"), "rem_s": r.get("rem_seconds"),
        "deep_s": r.get("deep_seconds"), "resp": r.get("avg_respiration"),
        "sleep_hr": r.get("avg_sleep_hr"), "sleep_start_local": r.get("sleep_start_local"),
    }
    return {k: v for k, v in out.items() if v is not None}


def merge_rows(series: dict, rows: dict) -> int:
    """Upsert {iso: row}. Newer non-null values win. Returns rows touched."""
    n = 0
    for iso, row in rows.items():
        cur = series.setdefault(iso, {})
        before = dict(cur)
        cur.update({k: v for k, v in row.items() if v is not None})
        n += cur != before
    return n


# ---------------------------------------------------------------- signal

def _d(iso: str) -> date:
    return date.fromisoformat(iso)


def _val(series, d: date, field):
    v = (series.get(d.isoformat()) or {}).get(field)
    if field == "sleep_s" and v is not None and v < 3 * 3600:
        return None  # tracking gap, not a night
    return v


def baseline(series: dict, d: date, field: str, model: dict):
    lo, hi = model["baseline_window"]
    vals = [_val(series, d - timedelta(days=k), field) for k in range(lo, hi + 1)]
    vals = [v for v in vals if isinstance(v, (int, float))]
    if len(vals) < model["min_baseline_days"]:
        return None, None, len(vals)
    sd = max(st.pstdev(vals), model["sd_floor"].get(field, 1.0))
    return st.mean(vals), sd, len(vals)


FIELD_OF = {"hrv": "hrv", "rhr": "rhr", "resp": "resp", "shr": "sleep_hr"}
SIGN = {"hrv": -1, "rhr": +1, "resp": +1, "shr": +1}  # direction that means "worse"


def compute_signal(series: dict, day, model: dict | None = None) -> dict:
    """Illness/under-recovery signal for the night ending on `day`."""
    model = model or load_model()
    d = _d(day) if isinstance(day, str) else day
    w = model["weights"]
    comps, detail = {}, {}

    # Training-load context. A single-night HRV crash right after a very big
    # training day (Oct 25: 539 intensity-min, then 69 ms) looks exactly like
    # illness onset, so after a heavy 48h we only trust a dip that persists.
    load48 = sum((_val(series, d - timedelta(days=k), "intensity") or 0) for k in (1, 2))
    loads = [sum((_val(series, d - timedelta(days=k + j), "intensity") or 0) for j in (1, 2)) for k in range(4, 31)]
    usual = st.median(loads) if loads else None
    heavy = bool(usual is not None and load48 >= 2 * max(usual, 60))
    for key, field in FIELD_OF.items():
        mean, sd, n = baseline(series, d, field, model)
        if mean is None:
            continue
        zs, raw = [], []
        for k in range(3):
            v = _val(series, d - timedelta(days=k), field)
            if isinstance(v, (int, float)):
                zs.append((v - mean) / sd)
                raw.append(v)
        if not zs:
            continue
        z3 = st.mean(zs)
        # A sudden one-night crash (Dec 7: 65 ms after 89) gets diluted by a
        # 3-night mean, so let a strong single night count at 75% strength.
        today_raw = _val(series, d, field)
        if isinstance(today_raw, (int, float)) and not heavy:
            z1 = 0.75 * (today_raw - mean) / sd
            z3 = min(z3, z1) if SIGN[key] < 0 else max(z3, z1)
        comps[key] = round(z3, 2)
        today_v = _val(series, d, field)
        detail[key] = {"today": today_v, "baseline": round(mean, 1), "sd": round(sd, 1), "z3": round(z3, 2), "n": n}

    if "hrv" not in comps:
        return {"date": d.isoformat(), "level": "NODATA", "score": None, "components": comps, "detail": detail,
                "reason": "No HRV yet for this night (watch not synced, or baseline still building)."}

    score = 0.0
    contrib = {}
    for key, z in comps.items():
        c = w.get(key, 0) * max(0.0, SIGN[key] * z)
        contrib[key] = round(c, 2)
        score += c

    # persistence: 2+ of the last 3 nights ≥1 SD under HRV normal
    mean, sd, _ = baseline(series, d, "hrv", model)
    low_nights = sum(
        1 for k in range(3)
        if isinstance(_val(series, d - timedelta(days=k), "hrv"), (int, float))
        and (_val(series, d - timedelta(days=k), "hrv") - mean) / sd <= -1.0
    )
    if low_nights >= 2:
        contrib["persistence"] = w.get("persistence", 0)
        score += contrib["persistence"]

    t = model["thresholds"]
    level = "RED" if score >= t["red"] else "AMBER" if score >= t["amber"] else "WATCH" if score >= t["watch"] else "CLEAR"

    return {
        "date": d.isoformat(), "level": level, "score": round(score, 2),
        "components": comps, "contrib": contrib, "detail": detail, "low_nights": low_nights,
        "load_48h": load48, "usual_load_48h": usual,
        "heavy_load": heavy,
    }


def explain(sig: dict) -> list:
    """Plain-language bullets for the email/dashboard — numbers only, no AI."""
    out = []
    det = sig.get("detail", {})
    if "hrv" in det and det["hrv"]["today"] is not None:
        h = det["hrv"]
        diff = h["today"] - h["baseline"]
        out.append(f"HRV {h['today']:.0f} ms vs your normal {h['baseline']:.0f} ms ({diff:+.0f})"
                   + (f" — {sig['low_nights']} of the last 3 nights well below normal" if sig.get("low_nights", 0) >= 2 else ""))
    if "rhr" in det and det["rhr"]["today"] is not None:
        r = det["rhr"]
        out.append(f"Resting HR {r['today']:.0f} bpm vs normal {r['baseline']:.0f} ({r['today'] - r['baseline']:+.0f})")
    if "resp" in det and det["resp"]["today"] is not None:
        r = det["resp"]
        out.append(f"Breathing rate asleep {r['today']:.0f}/min vs normal {r['baseline']:.1f}")
    if "shr" in det and det["shr"]["today"] is not None:
        r = det["shr"]
        out.append(f"Sleeping HR {r['today']:.0f} bpm vs normal {r['baseline']:.0f}")
    if sig.get("heavy_load"):
        out.append(f"Context: {sig['load_48h']} intensity min in the previous 48h (≈{sig['load_48h'] / max(sig['usual_load_48h'], 1):.1f}× your usual). "
                   "Hard training can cause a dip like this too; one-night dips after a big day are ignored, so this one has lasted more than a night.")
    return out


def run_range(series: dict, start, end, model: dict | None = None) -> list:
    model = model or load_model()
    d, e = (_d(start) if isinstance(start, str) else start), (_d(end) if isinstance(end, str) else end)
    out = []
    while d <= e:
        out.append(compute_signal(series, d, model))
        d += timedelta(days=1)
    return out


# ---------------------------------------------------------------- learning from labels

def add_label(log: dict, kind: str, start: str, end: str | None = None, note: str = "") -> dict:
    if kind not in LABEL_KINDS:
        raise SystemExit(f"Unknown kind {kind!r}. Use one of: {', '.join(LABEL_KINDS)}")
    entry = {"kind": kind, "start": start, "end": end or start, "note": note,
             "logged": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
    (log["episodes"] if kind == "illness" else log["flags"]).append(entry)
    return entry


def _dates(a: str, b: str):
    d, e = _d(a), _d(b)
    while d <= e:
        yield d.isoformat()
        d += timedelta(days=1)


def calibrate(series: dict, log: dict, model: dict, lead_days: int = 4) -> dict:
    """Re-fit thresholds from your labels.

    Hit   = an illness episode with a score ≥ amber somewhere in
            [start - lead_days, start + 1]  (early enough to act on).
    Miss  = an illness episode with no such day.
    False = an amber+ day inside a labelled not-illness window (weight 1) or
            on an unlabelled day far from any illness (weight 0.25 — unknown).

    Threshold placement is max-margin: the amber line sits halfway between the
    highest score on a day you labelled "not illness" and the lowest peak among
    your illness episodes' early windows — so it isn't balanced on a knife
    edge at the single example. If the two overlap, every illness is kept
    (the line goes just under the weakest one) and the overlap is reported.
    Weights are left alone until there are 3+ illness episodes to learn from."""
    episodes = log.get("episodes", [])
    flags = log.get("flags", [])
    if not series:
        return model

    first = min(series)
    sigs = {s["date"]: s for s in run_range(series, first, max(series), model)}
    scores = {k: (v["score"] or 0) for k, v in sigs.items()}

    ill_windows = []
    for ep in episodes:
        s = _d(ep["start"])
        ill_windows.append([(s + timedelta(days=k)).isoformat() for k in range(-lead_days, 2)])
    near_illness = set()
    for ep in episodes:
        s, e = _d(ep["start"]) - timedelta(days=lead_days + 2), _d(ep["end"]) + timedelta(days=3)
        near_illness.update(_dates(s.isoformat(), e.isoformat()))
    not_ill = set()
    for f in flags:
        not_ill.update(_dates(f["start"], f["end"]))

    def evaluate(amber):
        hits = sum(1 for w in ill_windows if any(scores.get(x, 0) >= amber for x in w))
        fa_labelled = sum(1 for x in not_ill if scores.get(x, 0) >= amber)
        fa_unknown = sum(1 for x, sc in scores.items() if sc >= amber and x not in not_ill and x not in near_illness)
        return hits, fa_labelled, fa_unknown

    weakest_illness = min((max(scores.get(x, 0) for x in w) for w in ill_windows), default=None)
    strongest_not_ill = max((scores.get(x, 0) for x in not_ill), default=None)
    overlap = False
    if weakest_illness is None:
        amber = DEFAULT_MODEL["thresholds"]["amber"]
    elif strongest_not_ill is None or strongest_not_ill < weakest_illness:
        lower = strongest_not_ill if strongest_not_ill is not None else weakest_illness * 0.7
        amber = (lower + weakest_illness) / 2
    else:
        overlap = True
        amber = weakest_illness * 0.95
    amber = round(max(1.75, amber), 2)
    model["thresholds"] = {"watch": round(amber - 0.75, 2), "amber": amber,
                           "red": round(max(amber + 1.5, DEFAULT_MODEL["thresholds"]["red"]), 2)}
    hits, fal, fau = evaluate(amber)
    model["calibration"] = {
        "fitted_on": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "illness_episodes": len(ill_windows), "illness_caught": hits,
        "not_illness_labels": len(flags), "labelled_false_alarm_days": fal,
        "unlabelled_amber_days": fau, "days_scored": len(scores),
        "weakest_illness_peak": weakest_illness and round(weakest_illness, 2),
        "strongest_not_illness": strongest_not_ill and round(strongest_not_ill, 2),
        "labels_overlap": overlap,
    }
    return model


# ---------------------------------------------------------------- weekly "what's off"

RANK_METRICS = [
    # key, label, field, higher_is_better, unit, icon
    ("hrv", "HRV", "hrv", True, "ms", "heart-pulse"),
    ("rhr", "Resting HR", "rhr", False, "bpm", "heart"),
    ("sleep_h", "Sleep duration", "sleep_s", True, "h", "moon"),
    ("sleep_score", "Sleep score", "sleep_score", True, "", "bed"),
    ("stress", "Stress", "stress", False, "", "brain"),
    ("bb_high", "Body Battery peak", "bb_high", True, "", "battery-charging"),
    ("intensity", "Training load", "intensity", None, "min/day", "flame"),
    ("steps", "Steps", "steps", True, "/day", "footprints"),
]


def _mean_over(series, days, field):
    vals = [_val(series, x, field) for x in days]
    vals = [v for v in vals if isinstance(v, (int, float))]
    return (st.mean(vals), len(vals)) if vals else (None, 0)


def week_vs_baseline(series: dict, end, weeks_baseline: int = 6) -> list:
    """Rank this week's metrics by how unusual they are FOR YOU (z vs the
    previous `weeks_baseline` weeks of daily values). Sorted worst first."""
    e = _d(end) if isinstance(end, str) else end
    week = [e - timedelta(days=k) for k in range(7)]
    base = [e - timedelta(days=k) for k in range(7, 7 + 7 * weeks_baseline)]
    out = []
    for key, label, field, hib, unit, icon in RANK_METRICS:
        cur, n = _mean_over(series, week, field)
        vals = [_val(series, x, field) for x in base]
        vals = [v for v in vals if isinstance(v, (int, float))]
        if cur is None or len(vals) < 14:
            continue
        mean = st.mean(vals)
        # SD of a 7-day mean ≈ daily SD / sqrt(7): compare like with like
        sd = max(st.pstdev(vals) / math.sqrt(max(n, 1)), 1e-6)
        z = (cur - mean) / sd
        conv = (lambda v: v / 3600) if field == "sleep_s" else (lambda v: v)
        badness = -z if hib is True else z if hib is False else 0.0
        out.append({
            "key": key, "label": label, "icon": icon, "unit": unit,
            "this_week": round(conv(cur), 1), "your_normal": round(conv(mean), 1),
            "diff": round(conv(cur) - conv(mean), 1), "z": round(z, 2), "badness": round(badness, 2),
            "status": ("off" if badness >= 1.5 else "watch" if badness >= 0.75 else
                       "better" if badness <= -1.0 else "normal") if hib is not None else
                      ("high" if z >= 1.5 else "low" if z <= -1.5 else "normal"),
        })
    out.sort(key=lambda m: -abs(m["badness"]) if m["key"] != "intensity" else -abs(m["z"]) * 0.5)
    return out


def sleep_drivers(series: dict, end) -> dict:
    """Why sleep looks the way it does this week — named drivers, not a score."""
    e = _d(end) if isinstance(end, str) else end
    days = [e - timedelta(days=k) for k in range(7)]
    rows = [series.get(x.isoformat()) or {} for x in days]
    nights = [r for r in rows if (r.get("sleep_s") or 0) >= 3 * 3600]
    gaps = [x.isoformat() for x, r in zip(days, rows) if r.get("sleep_s") is not None and r["sleep_s"] < 3 * 3600]
    if not nights:
        return {"drivers": [], "nights": 0, "gaps": gaps}
    hrs = [r["sleep_s"] / 3600 for r in nights]
    awake = [(r.get("awake_s") or 0) / 60 for r in nights]
    rem = [(r.get("rem_s") or 0) / r["sleep_s"] * 100 for r in nights]
    starts = [r.get("sleep_start_local") for r in nights if r.get("sleep_start_local")]
    drivers = []
    short = sum(h < 6 for h in hrs)
    if st.mean(hrs) < 6.75:
        drivers.append({"id": "short", "icon": "clock", "title": "Short nights",
                        "text": f"Averaging {st.mean(hrs):.1f}h; {short} of {len(hrs)} nights under 6h."})
    if st.mean(awake) >= 40:
        drivers.append({"id": "restless", "icon": "activity", "title": "Broken sleep",
                        "text": f"~{st.mean(awake):.0f} min awake per night; {sum(a >= 60 for a in awake)} nights over an hour."})
    if st.mean(rem) < 15:
        drivers.append({"id": "rem", "icon": "sparkles", "title": "Low REM",
                        "text": f"REM ~{st.mean(rem):.0f}% of sleep (Garmin's range is 21–31%). REM is concentrated in the last hours of the night, so short nights cut it first."})
    if len(starts) >= 4:
        mins = []
        for ts in starts:
            t = datetime.fromtimestamp(ts / 1000, timezone.utc)  # "local" epoch stored as if UTC
            m = t.hour * 60 + t.minute
            mins.append(m + 1440 if m < 12 * 60 else m)  # after-midnight bedtimes sort late
        spread = max(mins) - min(mins)
        if spread >= 120:
            drivers.append({"id": "irregular", "icon": "calendar-clock", "title": "Irregular bedtime",
                            "text": f"Bedtimes varied by {spread // 60}h{spread % 60:02d} across the week."})
    if gaps:
        drivers.append({"id": "gaps", "icon": "watch", "title": "Tracking gaps",
                        "text": f"{len(gaps)} night(s) under 3h recorded — treated as watch-off, not sleep."})
    return {"drivers": drivers, "nights": len(nights), "gaps": gaps,
            "avg_hours": round(st.mean(hrs), 2), "avg_awake_min": round(st.mean(awake)), "avg_rem_pct": round(st.mean(rem))}


# ---------------------------------------------------------------- CLI

def _cli():
    p = argparse.ArgumentParser(description="Health signal tools")
    sub = p.add_subparsers(dest="cmd", required=True)
    lg = sub.add_parser("log", help="Label a day or episode, then re-fit thresholds")
    lg.add_argument("--kind", required=True, choices=list(LABEL_KINDS))
    lg.add_argument("--date", default="")
    lg.add_argument("--end", default="")
    lg.add_argument("--note", default="")
    sub.add_parser("calibrate", help="Re-fit thresholds from data/health_log.json")
    bt = sub.add_parser("backtest", help="Print daily levels for a date range")
    bt.add_argument("start")
    bt.add_argument("end")
    a = p.parse_args()

    series, log, model = load_series(), load_log(), load_model()
    if a.cmd == "log":
        from zoneinfo import ZoneInfo
        start = a.date or datetime.now(ZoneInfo("Africa/Nairobi")).date().isoformat()
        e = add_label(log, a.kind, start, a.end or None, a.note)
        save_log(log)
        print("Logged:", e)
    if a.cmd in ("log", "calibrate"):
        model = calibrate(series, log, model)
        save_model(model)
        print("Thresholds:", model["thresholds"], "| fit:", model["calibration"])
    if a.cmd == "backtest":
        for s in run_range(series, a.start, a.end, model):
            print(s["date"], f"{s['level']:7}", s["score"], s.get("contrib"))


if __name__ == "__main__":
    _cli()
