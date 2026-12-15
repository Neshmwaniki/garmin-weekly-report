"""
Daily morning health check — runs ~08:30 EAT via GitHub Actions.

Pulls the last few days from Garmin, appends them to data/daily_series.json,
scores last night with health_signals.compute_signal, and stays SILENT unless
the signal reaches Early warning (amber) or Strong signal (red):

    • first amber/red day            -> "Early warning" email
    • level goes up (amber -> red)   -> escalation email
    • still elevated 3 days later    -> one reminder
    • back to Clear after an alert   -> "All clear" email asking what it was

It also writes data/latest_signal.json, which the dashboard reads live, so the
Illness Watch panel stays current between Sunday reports.
"""

import json
import os
import re
import smtplib
import sys
from datetime import date, datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

import checkins as ci
import health_signals as hs

REPO_URL = "https://github.com/Neshmwaniki/garmin-weekly-report"
LOG_URL = f"{REPO_URL}/actions/workflows/log-health-event.yml"
DASHBOARD_URL = "https://neshmwaniki.github.io/garmin-weekly-report/"
STATE_PATH = os.path.join(hs.DATA_DIR, "alert_state.json")
LATEST_PATH = os.path.join(hs.DATA_DIR, "latest_signal.json")
TZ = ZoneInfo("Africa/Nairobi")
CLEAR_DAYS_TO_CLOSE = 3

def _last_illness():
    eps = sorted(hs.load_log().get("episodes", []), key=lambda e: e["start"])
    return eps[-1] if eps else None


def guidance(level: str) -> list:
    ep = _last_illness()
    when = date.fromisoformat(ep["start"]).strftime("%b %-d") if ep else None
    if level == "RED":
        return [
            "Skip hard training today; a walk is plenty.",
            "Prioritise sleep, fluids and food.",
            "If you get a fever, chest pain or breathlessness, don't train — talk to a clinician.",
        ]
    return [
        "Make today easy: Zone 1–2 or rest instead of intervals or heavy lifting.",
        "Aim for 8h in bed tonight, and keep fluids up.",
        "Watch for symptoms over the next 48h" + (f" — last time, the warning on {when} came about 4 days before you felt properly ill." if when else "."),
    ]


def _today() -> date:
    override = os.environ.get("CHECK_DATE")
    return date.fromisoformat(override) if override else datetime.now(TZ).date()


def _load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"open": False}


def _save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False)
        f.write("\n")


CHECKIN_PROMPT_DAYS = (1, 2)  # days after a flag opens: prompt on day 2 and day 3


def decide(sig: dict, state: dict, today: date, checked_in_today: bool = False):
    """Pure function: (email kind or None, new state). At most one email a day."""
    kind, new = _decide_alert(sig, state, today)
    eps = [dict(e) for e in state.get("episodes", [])]
    if kind == "alert":
        eps.append({"since": sig["date"], "peak": sig["level"]})
    elif kind == "escalate" and eps:
        eps[-1]["peak"] = sig["level"]
    elif kind == "clear" and eps:
        eps[-1]["closed"] = sig["date"]
    new["episodes"] = eps[-30:]
    # Follow-up check-in prompts on the next two mornings after a flag opens,
    # unless you've already checked in today or another email went out.
    if kind is None and eps and not checked_in_today and new.get("last_prompt") != today.isoformat():
        age = (today - date.fromisoformat(eps[-1]["since"])).days
        if age in CHECKIN_PROMPT_DAYS and not eps[-1].get("labelled"):
            kind = "checkin"
            new["last_prompt"] = today.isoformat()
    return kind, new


def _decide_alert(sig: dict, state: dict, today: date):
    lvl = sig["level"]
    rank = hs.LEVELS[lvl]["rank"]
    new = dict(state)
    new["last_checked"] = today.isoformat()
    new["last_level"] = lvl
    if lvl == "NODATA":
        return None, new
    if rank >= 2:
        new["clear_streak"] = 0
        if not state.get("open"):
            new.update(open=True, since=sig["date"], peak=lvl, last_sent=today.isoformat())
            return "alert", new
        if rank > hs.LEVELS[state.get("peak", "AMBER")]["rank"]:
            new.update(peak=lvl, last_sent=today.isoformat())
            return "escalate", new
        last = date.fromisoformat(state.get("last_sent", today.isoformat()))
        if (today - last).days >= 3:
            new["last_sent"] = today.isoformat()
            return "reminder", new
        return None, new
    # Only call it over after 3 clear mornings in a row: on Dec 4 the numbers
    # bounced back for two days before the flu hit on Dec 7.
    if state.get("open"):
        streak = state.get("clear_streak", 0) + 1 if lvl == "CLEAR" else 0
        new["clear_streak"] = streak
        if streak >= CLEAR_DAYS_TO_CLOSE:
            new.update(open=False, closed=sig["date"], last_sent=today.isoformat(), clear_streak=0)
            return "clear", new
    return None, new


def build_email(kind: str, sig: dict, state: dict) -> tuple:
    lvl = sig["level"]
    meta = hs.LEVELS[lvl]
    bullets = hs.explain(sig)
    titles = {
        "alert": f"{meta['emoji']} {meta['label']}: your recovery numbers look like the start of something",
        "escalate": f"{meta['emoji']} Stepped up to {meta['label'].lower()}",
        "reminder": f"{meta['emoji']} Still elevated since {state.get('since')}",
        "clear": "🟢 All clear — back within your normal range",
        "checkin": None,
    }
    if kind == "checkin":
        eps = state.get("episodes") or [{}]
        n = (date.fromisoformat(sig["date"]) - date.fromisoformat(eps[-1].get("since", sig["date"]))).days + 1
        titles["checkin"] = f"{meta['emoji'] if lvl != 'NODATA' else '📝'} Day {n} check-in — 30 seconds, 5 taps"
    subject = titles[kind]
    if kind == "checkin":
        intro = (f"You were flagged on {date.fromisoformat((state.get('episodes') or [{}])[-1].get('since', sig['date'])).strftime('%a %-d %b')}. "
                 f"Today you're at <b style=\"color:{meta['color']}\">{meta['label'].lower()}</b>. How you actually feel over these "
                 "few days is what tells the model whether a flag like this means illness — 30 seconds on your phone.")
        advice = []
    elif kind == "clear":
        intro = (f"Three mornings back in your normal range after the flag on {state.get('since')}. "
                 "Was it illness, or something else? One tap to tell the model — it uses this to tune itself. "
                 "(Numbers can bounce back briefly before an illness fully lands — they did for 3 days in Dec 2026 — so give it another easy day if you feel off.)")
        advice = []
    else:
        ep = _last_illness()
        ref = (f"It looks like the pattern your numbers showed at the start of your last logged illness ({date.fromisoformat(ep['start']).strftime('%b %-d, %Y')}). "
               if ep else "")
        intro = ref + "It's an early warning from your own baselines, not a diagnosis."
        advice = guidance(lvl)

    survey = ci.checkin_url(sig["date"], lvl if lvl in ("WATCH", "AMBER", "RED") else None, os.environ.get("GMAIL_USER"))
    cta = {"clear": "What was it? 30-sec check-in", "checkin": "Check in now"}.get(kind, "How do you feel? 30-sec check-in")
    li = lambda items: "".join(
        f'<tr><td style="padding:3px 8px 3px 0;vertical-align:top;color:{meta["color"]};">•</td>'
        f'<td style="padding:3px 0;color:#D1D5DB;font-size:14px;line-height:1.5;">{x}</td></tr>' for x in items)

    html = f"""<!DOCTYPE html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="background:#050505;margin:0;padding:20px 0;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;color:#fff;">
 <div style="max-width:520px;margin:0 auto;background:#0D0D0D;border:1px solid #1C1C1C;border-radius:16px;overflow:hidden;">
  <div style="height:4px;background:{meta['color']};"></div>
  <div style="padding:26px 28px 8px;">
   <span style="display:inline-block;border:1px solid {meta['color']};color:{meta['color']};padding:5px 12px;border-radius:20px;font-size:11px;font-weight:bold;letter-spacing:.12em;text-transform:uppercase;font-family:monospace;">{meta['emoji']} Illness watch · {meta['label']}</span>
   <h1 style="font-size:19px;line-height:1.35;margin:14px 0 6px;">{subject.split(' ', 1)[1]}</h1>
   <p style="font-size:14px;line-height:1.55;color:#AAA;margin:0;">{intro}</p>
  </div>
  <div style="padding:14px 28px 4px;">
   <div style="font-size:11px;letter-spacing:.16em;text-transform:uppercase;color:#888;font-family:monospace;margin-bottom:6px;">What moved (night of {sig['date']})</div>
   <table cellpadding="0" cellspacing="0" border="0">{li(bullets)}</table>
  </div>
  {'' if not advice else f'''<div style="padding:14px 28px 4px;">
   <div style="font-size:11px;letter-spacing:.16em;text-transform:uppercase;color:#888;font-family:monospace;margin-bottom:6px;">Suggested today</div>
   <table cellpadding="0" cellspacing="0" border="0">{li(advice)}</table>
  </div>'''}
  <div style="padding:20px 28px 28px;">
   <a href="{survey}" style="display:block;text-align:center;background:{meta['color']};color:#000;text-decoration:none;padding:15px;border-radius:10px;font-weight:800;font-size:13px;letter-spacing:.1em;text-transform:uppercase;font-family:monospace;">📝 {cta} &gt;</a>
   <a href="{DASHBOARD_URL}#illness" style="display:block;text-align:center;color:#888;text-decoration:none;padding:12px 0 0;font-size:12px;font-family:monospace;">Open the dashboard</a>
   <p style="font-size:11px;color:#555;line-height:1.5;margin:14px 0 0;">Score {sig['score']} (early warning ≥ {hs.load_model()['thresholds']['amber']}). Pattern detection on your own Garmin data — not medical advice.</p>
  </div>
 </div>
</body></html>"""
    text = (subject + "\n\n" + re.sub("<[^>]+>", "", intro) + "\n\n" + "\n".join("• " + b for b in bullets + advice)
            + f"\n\nCheck in (30 sec): {survey}\nOr log it manually: {LOG_URL}")
    return subject, html, text


def send(subject, html, text):
    gmail_user = os.environ["GMAIL_USER"]
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, gmail_user, os.environ["RECIPIENT_EMAIL"]
    msg.attach(MIMEText(text, "plain"))
    msg.attach(MIMEText(html, "html"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(gmail_user, os.environ["GMAIL_APP_PASSWORD"])
        smtp.send_message(msg)


def main():
    today = _today()
    series = hs.load_series()
    state = _load_state()

    # The 11:47 backup slot only does work if the 08:29 run missed last night.
    if (state.get("last_checked") == today.isoformat() and state.get("last_level") != "NODATA"
            and os.environ.get("FORCE") != "1"):
        print(f"Already scored {today} ({state.get('last_level')}) — nothing to do.")
        return

    if os.environ.get("SKIP_PULL") != "1":
        from garmin_weekly_report import login  # reuses the rate-limit-aware login
        client = login()
        last = max((date.fromisoformat(k) for k in series), default=today - timedelta(days=35))
        start = max(min(last, today - timedelta(days=2)), today - timedelta(days=35))  # backfill gaps, ≤35 days
        d, rows = start, {}
        while d <= today:
            rows[d.isoformat()] = hs.pull_day(client, d.isoformat())
            d += timedelta(days=1)
        print(f"Pulled {len(rows)} day(s) {start} → {today}; {hs.merge_rows(series, rows)} changed")
        hs.save_series(series)

    # Check-ins you emailed from the phone survey (same Gmail app password).
    store = ci.load()
    if os.environ.get("SKIP_PULL") != "1" and os.environ.get("GMAIL_APP_PASSWORD"):
        try:
            got = ci.fetch_gmail(os.environ["GMAIL_USER"], os.environ["GMAIL_APP_PASSWORD"])
            print(f"Check-in mails found: {len(got)}; new: {ci.ingest(store, got)}")
        except Exception as e:  # never let mail trouble stop the health check
            print(f"  check-in fetch failed: {e}")

    model = hs.load_model()
    sig = hs.compute_signal(series, today, model)
    if sig["level"] == "NODATA":  # watch not synced yet — fall back to yesterday for the dashboard only
        prev = hs.compute_signal(series, today - timedelta(days=1), model)
        print(f"No HRV for {today} yet; yesterday was {prev['level']}")
        _save_json(LATEST_PATH, {**prev, "note": "Today's night not synced yet", "checked": today.isoformat()})
    else:
        recent = hs.run_range(series, today - timedelta(days=27), today, model)
        _save_json(LATEST_PATH, {**sig, "checked": today.isoformat(), "explain": hs.explain(sig),
                                 "strip": [{"date": s["date"], "level": s["level"], "score": s["score"],
                                            "note": ci.summary(store.get("by_date", {}).get(s["date"]))} for s in recent],
                                 "thresholds": model["thresholds"]})
    print(f"{sig['date']}: {sig['level']} score={sig['score']} contrib={sig.get('contrib')}")

    checked_in = today.isoformat() in store.get("by_date", {})
    kind, new_state = decide(sig, state, today, checked_in)
    if kind:
        subject, html, text = build_email(kind, sig, new_state if kind != "clear" else state)
        if os.environ.get("DRY_RUN") == "1":
            with open(f"alert_preview_{kind}.html", "w", encoding="utf-8") as f:
                f.write(html)
            print("DRY RUN — would send:", subject)
        else:
            send(subject, html, text)
            print("Sent:", subject)
    for lab in ci.apply_labels(store, new_state.get("episodes", []), today):
        print(f"Labelled from check-ins: {lab['kind']} {lab['start']}→{lab['end']}")
    ci.save(store)
    _save_json(STATE_PATH, new_state)


if __name__ == "__main__":
    sys.exit(main())
