"""Run: python tests/test_checkins.py"""
import os
import sys
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import checkins as ci  # noqa: E402
import daily_check as dc  # noqa: E402

BODY = """date: 2026-12-03
flag: AMBER
feel: rough (Rough)
symptoms: throat, fever (Sore throat, Fever or chills)
sleep: woke (Woke up a lot)
context: training (Hard training)
cause: getting_sick (Getting sick)
note: daughter had a cold

— sent from the illness-watch check-in. Only the coded answers are stored."""


def test_parse_body_keeps_codes_and_drops_note():
    c = ci.parse_body(BODY)
    assert c["date"] == "2026-12-03" and c["feel"] == "rough" and c["symptoms"] == ["throat", "fever"]
    assert c["cause"] == "getting_sick" and c["flag"] == "AMBER" and "note" not in c


def test_parse_body_rejects_junk_and_unknown_codes():
    assert ci.parse_body("hello there") is None
    c = ci.parse_body("date: 2026-12-03\nfeel: amazing (Amazing)\ncause: stress (Stress)")
    assert "feel" not in c and c["cause"] == "stress"


def test_none_is_dropped_when_real_symptoms_also_ticked():
    c = ci.parse_body("date: 2026-12-03\nfeel: off\nsymptoms: none, cough\ncause: not_sure")
    assert c["symptoms"] == ["cough"]


def _store(entries):
    return {"by_date": {d: ci.parse_body("date: " + d + "\n" + b) for d, b in entries}, "seen": []}


def test_episode_with_symptoms_becomes_illness():
    store = _store([("2026-12-02", "feel: off\nsymptoms: tired\ncause: not_sure"),
                    ("2026-12-04", "feel: rough\nsymptoms: throat, aches\ncause: getting_sick")])
    lab = ci.label_episode({"since": "2026-12-02", "closed": "2026-12-06"}, store, {"episodes": [], "flags": []}, date(2026, 12, 7))
    assert lab["kind"] == "illness" and lab["start"] == "2026-12-02"


def test_episode_without_symptoms_uses_gut_call():
    store = _store([("2026-10-26", "feel: off\nsymptoms: tired\ncontext: training\ncause: training"),
                    ("2026-10-27", "feel: fine\nsymptoms: none\ncause: training")])
    lab = ci.label_episode({"since": "2026-10-26", "closed": "2026-10-29"}, store, {"episodes": [], "flags": []}, date(2026, 10, 30))
    assert lab["kind"] == "training_fatigue"


def test_manual_label_wins_and_unfinished_waits():
    store = _store([("2026-12-02", "feel: sick\nsymptoms: fever\ncause: getting_sick")])
    log = {"episodes": [{"kind": "illness", "start": "2026-12-03", "end": "2026-12-11"}], "flags": []}
    assert ci.label_episode({"since": "2026-12-02", "closed": "2026-12-06"}, store, log, date(2026, 12, 7)) is None
    assert ci.label_episode({"since": "2026-12-02"}, store, {"episodes": [], "flags": []}, date(2026, 12, 4)) is None


def test_missed_illness_is_captured():
    store = _store([("2026-11-10", "feel: rough\nsymptoms: cough, nose\ncause: getting_sick"),
                    ("2026-11-11", "feel: sick\nsymptoms: fever\ncause: getting_sick")])
    miss = ci.missed_illnesses(store, {"episodes": [], "flags": []}, [])
    assert len(miss) == 1 and miss[0]["start"] == "2026-11-10" and miss[0]["kind"] == "illness"


def test_checkin_prompts_on_day_2_and_3_only_once():
    sig = lambda lvl, d: {"level": lvl, "date": d.isoformat(), "score": 1}
    d0 = date(2026, 12, 2)
    k, st = dc.decide(sig("AMBER", d0), {"open": False}, d0)
    assert k == "alert" and st["episodes"][-1]["since"] == "2026-12-02"
    k, st = dc.decide(sig("AMBER", date(2026, 12, 3)), st, date(2026, 12, 3))
    assert k == "checkin"
    k2, _ = dc.decide(sig("AMBER", date(2026, 12, 3)), st, date(2026, 12, 3))
    assert k2 is None  # already prompted today
    k, st = dc.decide(sig("CLEAR", date(2026, 12, 4)), st, date(2026, 12, 4), checked_in_today=True)
    assert k is None  # already checked in
    k, st = dc.decide(sig("CLEAR", date(2026, 12, 5)), st, date(2026, 12, 5))
    assert k is None  # day 4: no more prompts


def test_fought_off_flag_followed_by_illness_is_folded_in():
    log = {"episodes": [{"kind": "illness", "start": "2026-12-07", "end": "2026-12-10", "source": "checkin", "note": ""}],
           "flags": [{"kind": "fought_off", "start": "2026-12-02", "end": "2026-12-06", "source": "checkin"},
                     {"kind": "training_fatigue", "start": "2026-10-26", "end": "2026-10-27"}]}
    eps = [{"since": "2026-12-02", "labelled": "fought_off"}]
    assert ci.absorb_precursors(log, eps) == 1
    assert log["episodes"][0]["start"] == "2026-12-02" and len(log["flags"]) == 1 and eps[0]["labelled"] == "illness"


def test_page_renders_all_questions():
    html = ci.render_page()
    for q in ci.QUESTIONS:
        assert f'data-q="{q["id"]}"' in html
    assert "__" not in html.replace("__proto__", "")


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
