"""Run: python -m pytest tests/ (or python tests/test_health_signals.py)."""
import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import daily_check as dc  # noqa: E402
import health_signals as hs  # noqa: E402


def _series(hrv_tail, rhr_tail=None, days=40, base_hrv=85, base_rhr=47, load=60):
    start = date(2026, 1, 1)
    s = {}
    for i in range(days):
        s[(start + timedelta(days=i)).isoformat()] = {"hrv": base_hrv + 3 * ((i % 5) - 2), "rhr": base_rhr + (i % 3) - 1, "intensity": load}
    end = start + timedelta(days=days - 1)
    for k, v in enumerate(reversed(hrv_tail)):
        s[(end - timedelta(days=k)).isoformat()]["hrv"] = v
    for k, v in enumerate(reversed(rhr_tail or [])):
        s[(end - timedelta(days=k)).isoformat()]["rhr"] = v
    return s, end


def test_flat_week_is_clear():
    s, end = _series([85, 86, 84])
    assert hs.compute_signal(s, end, hs.DEFAULT_MODEL)["level"] == "CLEAR"


def test_sustained_dip_with_rhr_rise_is_flagged():
    s, end = _series([72, 66, 63], [52, 54, 55])
    assert hs.compute_signal(s, end, hs.DEFAULT_MODEL)["level"] in ("AMBER", "RED")


def test_one_night_dip_after_huge_training_day_is_not_amber():
    s, end = _series([86, 69])
    s[(end - timedelta(days=1)).isoformat()]["intensity"] = 540
    assert hs.compute_signal(s, end, hs.DEFAULT_MODEL)["level"] in ("CLEAR", "WATCH")


def test_missing_hrv_is_nodata():
    s, end = _series([85])
    del s[end.isoformat()]["hrv"]
    s[(end - timedelta(days=1)).isoformat()].pop("hrv")
    s[(end - timedelta(days=2)).isoformat()].pop("hrv")
    assert hs.compute_signal(s, end, hs.DEFAULT_MODEL)["level"] == "NODATA"


def test_alert_lifecycle_needs_three_clear_days_to_close():
    d0 = date(2026, 12, 2)
    sig = lambda lvl, d: {"level": lvl, "date": d.isoformat(), "score": 1}
    kind, st = dc.decide(sig("AMBER", d0), {"open": False}, d0)
    assert kind == "alert"
    kind, st = dc.decide(sig("RED", d0 + timedelta(1)), st, d0 + timedelta(1))
    assert kind == "escalate"
    for i in (2, 3):
        kind, st = dc.decide(sig("CLEAR", d0 + timedelta(i)), st, d0 + timedelta(i), checked_in_today=True)
        assert kind is None
    kind, st = dc.decide(sig("CLEAR", d0 + timedelta(4)), st, d0 + timedelta(4))
    assert kind == "clear" and not st["open"]


def test_calibration_places_line_between_labels():
    series = hs.load_series()
    log = hs.load_log()
    model = hs.calibrate(series, log, hs.load_model())
    cal = model["calibration"]
    assert cal["illness_caught"] == cal["illness_episodes"]
    if not cal["labels_overlap"]:
        assert cal["strongest_not_illness"] < model["thresholds"]["amber"] <= cal["weakest_illness_peak"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
