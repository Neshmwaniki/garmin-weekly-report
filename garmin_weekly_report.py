"""
Garmin Weekly Report — pulls the last 7 days of health/activity data from
Garmin Connect, computes every number deterministically in Python (averages,
week-over-week deltas, trend-based next-week projections from history),
hands that finished structured summary to Gemini for the qualitative coaching
narrative only, publishes an interactive dark-themed dashboard to GitHub
Pages, and emails a short, visual highlights card that links to it.
Runs every Sunday evening via GitHub Actions.

Design principle: Python owns every number on the page. Gemini never invents
or recomputes a statistic — it only interprets numbers it's handed and writes
the coaching/motivation copy. This keeps the numbers always correct and the
AI's job scoped to what AI is actually good at.

Required environment variables (set as GitHub Actions Secrets):
    GARMIN_EMAIL         — your Garmin Connect login email
    GARMIN_PASSWORD      — your Garmin Connect password
    GMAIL_USER           — gmail address that sends the report
    GMAIL_APP_PASSWORD   — 16-char Google app password (NOT your real password)
    RECIPIENT_EMAIL      — where the report gets sent (can equal GMAIL_USER)
    GEMINI_API_KEY       — Google Gemini API key for the coaching narrative
"""

REPORT_URL = "https://neshmwaniki.github.io/garmin-weekly-report/"

import csv
import io
import json
import os
import smtplib
import sys
import time
import urllib.parse
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from google import genai

import checkins as ci
import health_signals as hs
import ui_assets as ui
from garminconnect import (
    Garmin,
    GarminConnectAuthenticationError,
    GarminConnectConnectionError,
    GarminConnectTooManyRequestsError,
)


# ---------- helpers ----------

def env(name: str, default=None) -> str:
    value = os.environ.get(name)
    if not value:
        if default is not None:
            return default
        sys.exit(f"Missing required env var: {name}")
    return value


def safe_get(d, *keys, default=None):
    cur = d
    for k in keys:
        if cur is None or not isinstance(cur, dict):
            return default
        cur = cur.get(k)
    return cur if cur is not None else default


def seconds_to_hm(seconds):
    if not seconds:
        return "—"
    h = int(seconds) // 3600
    m = (int(seconds) % 3600) // 60
    return f"{h}h {m}m"


def r1(v):
    """Round to 1 decimal, passing through None."""
    return round(v, 1) if isinstance(v, (int, float)) else v


def daily_hrv(row: dict):
    """HRV for one night. Order of preference:
      1. avg_overnight_hrv  (sleep DTO — no longer populated for this watch)
      2. hrv_last_night     (hrvSummary.lastNightAvg — the real nightly value)
      3. hrv_weekly_avg     (Garmin's 7-day rolling average — last resort only)
    Before this fix every report since August was silently on option 3, so
    the "HRV" figure was an average of a rolling average and lagged sharp
    drops (e.g. 63 ms on the night of Dec 9 showed up as 73)."""
    for key in ("avg_overnight_hrv", "hrv_last_night", "hrv_weekly_avg"):
        v = row.get(key)
        if v is not None:
            return v
    return None


# Nights shorter than this are almost always a tracking gap (watch off/flat,
# sleep window not detected) rather than real sleep, so they're excluded from
# the sleep averages instead of dragging the weekly score down.
MIN_PLAUSIBLE_SLEEP_SECONDS = 3 * 3600

LOCAL_TZ = ZoneInfo("Africa/Nairobi")


def report_week() -> tuple:
    """The Mon–Sun week this run reports on, in Nairobi time.

    Pinned to the calendar week rather than "the 7 days before whenever the
    runner happened to start", so a late GitHub run (it fired 14h late on
    Dec 13) still reports the same week instead of silently shifting the
    window and skipping a day. WEEK_END=YYYY-MM-DD overrides for backfills."""
    override = os.environ.get("WEEK_END")
    if override:
        end = date.fromisoformat(override)
    else:
        today = datetime.now(LOCAL_TZ).date()
        end = today - timedelta(days=(today.weekday() - 6) % 7)  # most recent Sunday (today if Sunday)
    return end - timedelta(days=6), end


# ---------- Garmin pulls ----------

def login() -> Garmin:
    """Login to Garmin Connect, backing off on rate-limit errors."""
    last_exc = None
    for attempt in range(3):
        try:
            client = Garmin(env("GARMIN_EMAIL"), env("GARMIN_PASSWORD"))
            client.login()
            return client
        except GarminConnectTooManyRequestsError as e:
            last_exc = e
            wait = 30 * (attempt + 1)
            print(f"Garmin login rate-limited (attempt {attempt + 1}). Waiting {wait}s...")
            time.sleep(wait)
        except (GarminConnectAuthenticationError, GarminConnectConnectionError) as e:
            sys.exit(f"Garmin login failed: {e}")
    sys.exit(f"Garmin login failed after retries: {last_exc}")


def pull_week(client: Garmin, end: date):
    days = [end - timedelta(days=i) for i in range(6, -1, -1)]
    rows = []

    for d in days:
        iso = d.isoformat()
        row = {"date": iso, "weekday": d.strftime("%a")}

        try:
            sleep = client.get_sleep_data(iso)
            dto = safe_get(sleep, "dailySleepDTO", default={})
            row["sleep_score"] = safe_get(dto, "sleepScores", "overall", "value")
            row["sleep_seconds"] = safe_get(dto, "sleepTimeSeconds")
            row["deep_seconds"] = safe_get(dto, "deepSleepSeconds")
            row["light_seconds"] = safe_get(dto, "lightSleepSeconds")
            row["rem_seconds"] = safe_get(dto, "remSleepSeconds")
            row["awake_seconds"] = safe_get(dto, "awakeSleepSeconds")
            row["avg_overnight_hrv"] = safe_get(dto, "avgOvernightHrv")
            row["avg_respiration"] = safe_get(dto, "averageRespirationValue")
            row["avg_sleep_hr"] = safe_get(dto, "avgHeartRate")
            row["sleep_start_local"] = safe_get(dto, "sleepStartTimestampLocal")
        except Exception as e:
            print(f"  sleep pull failed for {iso}: {e}")

        try:
            stats = client.get_stats(iso)
            row["steps"] = stats.get("totalSteps")
            row["resting_hr"] = stats.get("restingHeartRate")
            row["avg_stress"] = stats.get("averageStressLevel")
            row["max_stress"] = stats.get("maxStressLevel")
            row["body_battery_high"] = stats.get("bodyBatteryHighestValue")
            row["body_battery_low"] = stats.get("bodyBatteryLowestValue")
            row["intensity_minutes"] = (
                (stats.get("moderateIntensityMinutes") or 0)
                + 2 * (stats.get("vigorousIntensityMinutes") or 0)
            )
        except Exception as e:
            print(f"  stats pull failed for {iso}: {e}")

        try:
            hrv = client.get_hrv_data(iso)
            row["hrv_last_night"] = safe_get(hrv, "hrvSummary", "lastNightAvg")
            row["hrv_weekly_avg"] = safe_get(hrv, "hrvSummary", "weeklyAvg")
            row["hrv_status"] = safe_get(hrv, "hrvSummary", "status")
        except Exception as e:
            print(f"  hrv pull failed for {iso}: {e}")

        try:
            readiness = client.get_training_readiness(iso)
            # Newer garminconnect versions return a dict, older ones a list.
            if isinstance(readiness, list) and readiness:
                readiness = readiness[0]
            if isinstance(readiness, dict):
                row["training_readiness"] = readiness.get("score")
        except Exception as e:
            print(f"  readiness pull failed for {iso}: {e}")

        rows.append(row)

    activities = []
    try:
        start_iso = days[0].isoformat()
        end_iso = end.isoformat()
        acts = client.get_activities_by_date(start_iso, end_iso)
        for a in acts:
            activities.append({
                "date": a.get("startTimeLocal", "")[:10],
                "type": safe_get(a, "activityType", "typeKey"),
                "name": a.get("activityName"),
                "distance_km": round((a.get("distance") or 0) / 1000, 2),
                "duration_min": round((a.get("duration") or 0) / 60, 1),
                "avg_hr": a.get("averageHR"),
                "max_hr": a.get("maxHR"),
                "calories": a.get("calories"),
            })
    except Exception as e:
        print(f"  activities pull failed: {e}")

    return rows, activities


# ---------- CSV helpers (used for the dashboard's on-request download buttons) ----------

def daily_to_csv(rows) -> str:
    if not rows:
        return ""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def activities_to_csv(acts) -> str:
    if not acts:
        return "no activities recorded\n"
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(acts[0].keys()))
    writer.writeheader()
    writer.writerows(acts)
    return buf.getvalue()


# ---------- deterministic analysis (this is "the analysis" — all code, no AI) ----------

def compute_averages(rows) -> dict:
    """Weekly averages. Keys match the schema already used by 15 weeks of
    history in reports/*.json, so trend calculations work immediately."""

    sleep_fields = {"sleep_score", "sleep_seconds", "deep_seconds", "light_seconds",
                    "rem_seconds", "awake_seconds"}
    valid_sleep = [r for r in rows if (r.get("sleep_seconds") or 0) >= MIN_PLAUSIBLE_SLEEP_SECONDS]

    def avg(field):
        source = valid_sleep if field in sleep_fields else rows
        vals = [r[field] for r in source if r.get(field) is not None]
        return round(sum(vals) / len(vals), 1) if vals else None

    def total(field):
        vals = [r[field] for r in rows if r.get(field) is not None]
        return sum(vals) if vals else None

    hrv_vals = [daily_hrv(r) for r in rows if daily_hrv(r) is not None]
    overnight_hrv = round(sum(hrv_vals) / len(hrv_vals), 1) if hrv_vals else None

    return {
        "sleep_score": avg("sleep_score"),
        "sleep_duration": seconds_to_hm(avg("sleep_seconds")),
        "deep_sleep": seconds_to_hm(avg("deep_seconds")),
        "rem_sleep": seconds_to_hm(avg("rem_seconds")),
        "resting_hr": avg("resting_hr"),
        "overnight_hrv": overnight_hrv,
        "steps": avg("steps"),
        "avg_stress": avg("avg_stress"),
        "body_battery_high": avg("body_battery_high"),
        "body_battery_low": avg("body_battery_low"),
        "hrv_weekly_avg": avg("hrv_weekly_avg"),
        "hrv_status": rows[-1].get("hrv_status") or "N/A",
        "weekly_intensity_minutes": total("intensity_minutes"),
        "training_readiness": rows[-1].get("training_readiness") or "N/A",
        "total_steps": total("steps"),
        "sleep_nights_tracked": len(valid_sleep),
        "sleep_nights_excluded": [r["date"] for r in rows
                                  if r.get("sleep_seconds") is not None and r not in valid_sleep],
    }


# ---------- memory: read/write weekly snapshots for week-over-week comparison ----------

REPORTS_DIR = "reports"


def load_history(before_date: date, max_weeks: int = 10) -> list:
    """Load prior weekly reports (chronological order), oldest first, so
    trend calculations can use them. Excludes the current week itself."""
    if not os.path.isdir(REPORTS_DIR):
        return []

    history = []
    for fname in sorted(os.listdir(REPORTS_DIR)):
        if not fname.startswith("report_") or not fname.endswith(".json"):
            continue
        path = os.path.join(REPORTS_DIR, fname)
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            week_end = date.fromisoformat(data["week_end"])
        except Exception as e:
            print(f"  skipping unreadable history file {fname}: {e}")
            continue
        if week_end < before_date:
            history.append(data)

    history.sort(key=lambda d: d["week_end"])
    return history[-max_weeks:]


def save_report_json(report_data: dict, end: date) -> None:
    os.makedirs(REPORTS_DIR, exist_ok=True)
    path = os.path.join(REPORTS_DIR, f"report_{end.isoformat()}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(report_data, f, indent=2, ensure_ascii=False)
    print(f"Saved weekly snapshot to {path}")


# ---------- trends & next-week projections (deterministic, code-only) ----------

# key -> (display label, higher value is better?, lower clamp, upper clamp)
TREND_METRICS = [
    ("sleep_score", "Sleep Score", True, 0, 100),
    ("overnight_hrv", "HRV", True, 0, None),
    ("resting_hr", "Resting HR", False, 30, 100),
    ("avg_stress", "Stress", False, 0, 100),
    ("steps", "Steps/day", True, 0, None),
    ("weekly_intensity_minutes", "Intensity Minutes", True, 0, None),
    ("body_battery_high", "Body Battery High", True, 0, 100),
    ("body_battery_low", "Body Battery Low", True, 0, 100),
]


def linreg_slope(y: list) -> float:
    n = len(y)
    if n < 2:
        return 0.0
    xs = list(range(n))
    mean_x = sum(xs) / n
    mean_y = sum(y) / n
    num = sum((xs[i] - mean_x) * (y[i] - mean_y) for i in range(n))
    den = sum((xs[i] - mean_x) ** 2 for i in range(n))
    return num / den if den else 0.0


def compute_metric_trends(history: list, current_averages: dict) -> dict:
    """For each tracked metric: delta vs last week, and — once there's
    enough history — a simple trend-line projection for next week."""
    result = {}
    for key, label, higher_is_better, lo, hi in TREND_METRICS:
        series = [
            h["averages"].get(key) for h in history
            if isinstance(h.get("averages", {}).get(key), (int, float))
        ]
        cur = current_averages.get(key)

        entry = {
            "label": label,
            "higher_is_better": higher_is_better,
            "current": cur,
            "history_weeks": len(series),
            "delta_vs_last_week": r1(cur - series[-1]) if (cur is not None and series) else None,
        }

        full_series = series + ([cur] if isinstance(cur, (int, float)) else [])
        if len(full_series) >= 3 and cur is not None:
            slope = linreg_slope(full_series[-6:])
            proj = cur + slope
            if lo is not None:
                proj = max(lo, proj)
            if hi is not None:
                proj = min(hi, proj)
            entry["trend_slope"] = round(slope, 2)
            entry["predicted_next_week"] = r1(proj)
        else:
            entry["trend_slope"] = None
            entry["predicted_next_week"] = None

        result[key] = entry
    return result


# ---------- Gemini coaching narrative (this is "the coaching" — AI only, no numbers invented) ----------

ANALYSIS_PROMPT = """You are an elite, no-nonsense performance coach. Below is a
fully computed weekly physiology summary for an athlete who trains with a Garmin
watch — every number has already been calculated for you. Your only job is to
interpret these numbers and motivate action. Do NOT invent, recompute, or restate
a different number than what's given below — reference the exact figures provided.

DATA (JSON):
{context}

Return ONLY a raw JSON object (no markdown fences, no commentary) with this exact
schema:
{{
  "week_headline": "One punchy, specific sentence capturing the week's shape — reference an actual number.",
  "metrics": {{
    "sleep": "1-2 sentences. Only go beyond one sentence if a sleep metric is in the top 2 of focus_ranking. Name the specific driver from sleep_drivers (e.g. short nights, broken sleep) rather than the score. End with one imperative action tied to that driver.",
    "cardio_recovery": "2 sentences on resting_hr and HRV trend/status. End with one imperative action.",
    "activity_load": "2 sentences on steps/intensity_minutes/activities this week. End with one imperative action.",
    "stress_recovery": "2 sentences on avg_stress and body battery high/low cycling. End with one imperative action."
  }},
  "next_week_outlook": "1-2 sentences interpreting the predicted_next_week numbers given below — do not invent new numbers. If a metric has no prediction yet, say the baseline is still building.",
  "top_actions": ["Imperative action 1, specific and numeric", "Imperative action 2", "Imperative action 3"],
  "coach_take": "1-2 sentence closing line. Direct, energetic, motivating. No hedging, no corporate language."
}}

How to prioritise:
- focus_ranking lists metrics ordered by how unusual they are FOR THIS ATHLETE
  (z vs their own previous 6 weeks). Lead the headline and top_actions with
  the top 1-2 items whose status is "off" or "watch". A metric that is low but
  "normal" for them (e.g. a sleep score that is always ~62) is NOT news.
- Do not repeat the same sleep advice week after week; if sleep is "normal"
  for them, give it at most one line.
- illness_watch is computed by code. Mention it only if the level this week
  reached "Early warning" or "Strong signal", in plain words, without
  diagnosing anything; never invent an illness risk it doesn't state.
- If last_week_headline is given, don't reuse its framing.

Tone: energetic and direct, like a great personal trainer who genuinely cares.
Every sentence should push the athlete toward one clear action. Be honest about
weak spots but frame them as opportunities. Never write generic filler like "it
is important to note."
"""

DEFAULT_ANALYSIS = {
    "week_headline": "Your numbers are in — dig into the dashboard for the full picture.",
    "metrics": {
        "sleep": "Sleep data compiled successfully. Review your sleep score and HRV trend on the dashboard.",
        "cardio_recovery": "Resting HR and HRV pulled successfully. Check the Trends tab for your trajectory.",
        "activity_load": "Steps and intensity minutes compiled. Review your activity load on the dashboard.",
        "stress_recovery": "Stress and Body Battery data compiled. Review your recovery cycles on the dashboard.",
    },
    "next_week_outlook": "Keep logging weeks — predictions sharpen as more history builds up.",
    "top_actions": [
        "Review your Trends tab and pick one metric to focus on this week.",
        "Prioritize consistent sleep and wake times.",
        "Schedule at least one full recovery day.",
    ],
    "coach_take": "The data's solid — now go act on it.",
}

GEMINI_MODEL_FALLBACKS = ["gemini-3.7-flash", "gemini-2.5-flash"]


def _extract_json(text: str) -> dict:
    """Tolerate code fences or stray prose around the JSON object."""
    if not text:
        raise ValueError("empty response (no text returned — possibly blocked or out of tokens)")
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError(f"no JSON object in response: {text[:160]!r}")
    return json.loads(text[start:end + 1])


def get_gemini_analysis(context: dict) -> dict:
    """Coaching narrative. Retries transient errors (429/5xx) with backoff and,
    if everything fails, returns the fallback copy WITH the reason recorded in
    `_gemini_error` — that lands in reports/report_<week>.json, so a failure is
    visible without opening the Actions logs."""
    client = genai.Client(api_key=env("GEMINI_API_KEY"))
    context_json = json.dumps(context, indent=2, default=str)
    prompt = ANALYSIS_PROMPT.format(context=context_json)

    errors = []
    for model_name in GEMINI_MODEL_FALLBACKS:
        for attempt in range(3):
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config={"response_mime_type": "application/json", "temperature": 0.7},
                )
                parsed = _extract_json(getattr(response, "text", None))
                merged = dict(DEFAULT_ANALYSIS)
                merged.update(parsed)
                merged["metrics"] = {**DEFAULT_ANALYSIS["metrics"], **(parsed.get("metrics") or {})}
                if not isinstance(merged.get("top_actions"), list):
                    merged["top_actions"] = DEFAULT_ANALYSIS["top_actions"]
                merged["_model"] = model_name
                return merged
            except Exception as e:
                msg = f"{model_name} attempt {attempt + 1}: {type(e).__name__}: {str(e)[:300]}"
                print("  Gemini " + msg)
                errors.append(msg)
                transient = any(code in str(e) for code in ("429", "500", "502", "503", "504", "RESOURCE_EXHAUSTED", "UNAVAILABLE", "DEADLINE"))
                if not transient:
                    break  # bad model name / bad request: try the next model instead of retrying
                time.sleep(15 * (attempt + 1))

    print("All Gemini models failed; using fallback narrative.")
    fallback = dict(DEFAULT_ANALYSIS)
    fallback["_gemini_error"] = errors[-4:]
    return fallback


# ---------- chart images for the email (email clients can't run JS/canvas) ----------

def get_chart_url(config: dict) -> str:
    encoded = urllib.parse.quote(json.dumps(config))
    return f"https://quickchart.io/chart?w=600&h=220&bkg=050505&c={encoded}"


def build_email_chart_url(rows: list, hrv_normal=None) -> str:
    """One measure, one axis: nightly HRV bars against a dashed 'your normal' line."""
    weekdays = [r.get("weekday", "") for r in rows]
    hrv_values = [daily_hrv(r) for r in rows]
    datasets = [{
        "type": "bar", "label": "Nightly HRV (ms)", "data": hrv_values,
        "backgroundColor": ["rgba(34,197,94,0.8)" if (v or 0) >= (hrv_normal or 0) * 0.9 else "rgba(241,138,89,0.85)" for v in hrv_values],
    }]
    if hrv_normal:
        datasets.append({"type": "line", "label": f"Your normal ({hrv_normal:.0f})", "data": [hrv_normal] * len(rows),
                         "borderColor": "#9CA3AF", "borderDash": [5, 4], "borderWidth": 1.5, "pointRadius": 0, "fill": False})
    vals = [v for v in hrv_values if v] + ([hrv_normal] if hrv_normal else [])
    config = {
        "type": "bar",
        "data": {"labels": weekdays, "datasets": datasets},
        "options": {
            "legend": {"labels": {"fontColor": "#888888", "fontSize": 9}},
            "scales": {
                "yAxes": [{"gridLines": {"color": "#1C1C1C"}, "ticks": {"min": max(0, int(min(vals or [40]) - 15)), "fontColor": "#666", "fontSize": 9}}],
                "xAxes": [{"gridLines": {"display": False}, "ticks": {"fontColor": "#FFFFFF", "fontSize": 9}}],
            },
        },
    }
    return get_chart_url(config)


# ---------- dashboard (GitHub Pages) — dark, interactive, tabs + charts ----------

DASHBOARD_TEMPLATE = """<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>__PAGE_TITLE__</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%2322C55E' stroke-width='2.5' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2'/%3E%3C/svg%3E">
<script src="assets/chart.umd.js"></script>
<style>
  :root { color-scheme: dark; --line:#1C1C1C; --muted:#888; --dim:#555; --green:#22C55E; }
  * { box-sizing: border-box; }
  body {
    background: #050505; color: #FFFFFF; margin: 0; padding: 0 0 60px;
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif;
    -webkit-font-smoothing: antialiased;
  }
  .ico { display:inline-block; vertical-align:-3px; flex-shrink:0; }
  .wrap { max-width: 760px; margin: 0 auto; padding: 0 20px; }
  /* hero */
  .hero { position: relative; max-width: 800px; margin: 0 auto; border-bottom: 1px solid var(--line); overflow: hidden; }
  .hero-art { display:block; width:100%; height:auto; min-height:210px; }
  .hero-cap { position:absolute; right:16px; bottom:10px; font-size:10px; font-family:monospace; letter-spacing:.12em; text-transform:uppercase; color:rgba(255,255,255,.45); }
  .hero-sun { animation: glow 6s ease-in-out infinite; transform-origin: center; }
  .hero-pulse { animation: pulse 2.4s ease-out infinite; transform-box: fill-box; transform-origin: center; }
  @keyframes glow { 50% { opacity:.65; } }
  @keyframes pulse { 0% { transform: scale(.6); opacity:.7; } 100% { transform: scale(2.2); opacity:0; } }
  @media (prefers-reduced-motion: reduce) { .hero-sun, .hero-pulse, .ring-arc { animation: none !important; } }
  .hero-copy { position:absolute; left:0; right:0; top:0; padding: 26px 40px 0; }
  .badge {
    display: inline-flex; align-items:center; gap:6px; background: rgba(5,5,5,0.55); border: 1px solid rgba(34,197,94,0.4);
    padding: 5px 12px; border-radius: 20px; font-size: 10px; color: var(--green); font-weight: bold; backdrop-filter: blur(4px);
    letter-spacing: 0.18em; text-transform: uppercase; font-family: monospace;
  }
  h1 { font-size: 28px; font-weight: 800; letter-spacing: -0.03em; margin: 12px 0 4px; text-transform: uppercase; text-shadow: 0 2px 12px rgba(0,0,0,.6); }
  .subtle { color: #9CA3AF; font-size: 11px; font-family: monospace; text-transform: uppercase; letter-spacing: 0.06em; }
  .status-pill {
    display:inline-flex; align-items:center; gap:7px; margin-top:12px; padding:6px 12px 6px 10px; border-radius:999px;
    background: rgba(5,5,5,.6); border:1px solid currentColor; font-size:11px; font-family:monospace; letter-spacing:.08em;
    text-transform:uppercase; font-weight:bold; text-decoration:none; backdrop-filter: blur(4px);
  }
  .status-pill span.lbl { color:#fff; }
  .headline { display:flex; gap:12px; padding: 22px 0; font-size: 16px; line-height: 1.6; color: #EEEEEE; border-bottom: 1px solid var(--line); }
  .headline .ico { margin-top:4px; }
  /* rings */
  .rings { display:grid; grid-template-columns: repeat(4, 1fr); gap: 8px; padding: 22px 0 18px; border-bottom: 1px solid var(--line); }
  @media (max-width: 600px) { .rings { grid-template-columns: repeat(2, 1fr); } .hero-copy { padding: 20px 22px 0; } h1 { font-size: 22px; } }
  .ring { text-align:center; }
  .ring svg { max-width: 100%; height: auto; }
  .ring-arc { animation: draw 1.2s ease-out both; }
  @keyframes draw { from { stroke-dasharray: 0 400; } }
  .ring-in { height:120px; display:flex; flex-direction:column; align-items:center; justify-content:center; gap:2px; }
  .ring-val { font-size: 24px; font-weight: 800; color:#fff; font-family: -apple-system, 'Segoe UI', sans-serif; }
  .ring-val small { font-size: 10px; color: #777; font-weight: normal; margin-left:2px; }
  .ring-label { font-size: 10px; font-weight: bold; letter-spacing: .12em; text-transform: uppercase; font-family: monospace; color:#CCC; margin-top:4px; }
  .ring-sub { font-size: 11px; font-family: monospace; color: var(--muted); margin-top:3px; min-height: 14px; }
  /* tabs */
  .tabs { display: flex; gap: 4px; padding: 16px 0; border-bottom: 1px solid var(--line); flex-wrap: wrap; position: sticky; top: 0; background: rgba(5,5,5,.92); backdrop-filter: blur(6px); z-index: 5; }
  .tab-btn {
    display:inline-flex; align-items:center; gap:7px;
    background: #0D0D0D; border: 1px solid var(--line); color: var(--muted); padding: 9px 14px; border-radius: 8px;
    font-family: monospace; font-size: 11px; letter-spacing: 0.08em; text-transform: uppercase; cursor: pointer;
  }
  .tab-btn:hover { border-color:#333; color:#ccc; }
  .tab-btn.active { background: var(--green); color: #000; border-color: var(--green); font-weight: bold; }
  .tab-btn .dot { width:8px; height:8px; border-radius:50%; display:inline-block; }
  .tab-panel { display: none; padding: 24px 0; }
  .tab-panel.active { display: block; }
  .section-label {
    display:flex; align-items:center; gap:8px; font-size: 11px; text-transform: uppercase; letter-spacing: 0.18em; color: var(--muted);
    font-weight: bold; margin: 6px 0 16px; font-family: monospace;
  }
  /* focus ("what's off for you") */
  .focus-grid { display:grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; margin-bottom: 26px; }
  .focus { display:flex; gap:12px; align-items:flex-start; background:#0A0A0A; border:1px solid var(--line); border-radius:12px; padding:14px; }
  .focus .badge-ico { width:36px; height:36px; border-radius:10px; display:flex; align-items:center; justify-content:center; background:#141414; }
  .focus h4 { margin:0; font-size:13px; }
  .focus .nums { font-size:12px; color:#BBB; font-family:monospace; margin-top:4px; }
  .chip { display:inline-flex; align-items:center; gap:4px; margin-top:7px; font-size:10px; font-family:monospace; letter-spacing:.08em; text-transform:uppercase; padding:3px 8px; border-radius:999px; border:1px solid currentColor; }
  /* sleep drivers */
  .drivers { background:#0A0A0A; border:1px solid var(--line); border-radius:12px; padding:6px 16px; margin-bottom:26px; }
  .driver { display:flex; gap:12px; padding:12px 0; border-bottom:1px solid var(--line); }
  .driver:last-child { border-bottom:none; }
  .driver b { font-size:13px; display:block; margin-bottom:2px; }
  .driver span { font-size:13px; color:#AAA; line-height:1.5; }
  /* metric cards */
  .card-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 14px; margin-bottom: 20px; }
  .metric-card { background: #050505; border: 1px solid var(--line); border-radius: 12px; padding: 16px; cursor: pointer; transition: border-color .15s, transform .15s; }
  .metric-card:hover { border-color: #333; transform: translateY(-1px); }
  .metric-label { display:flex; align-items:center; gap:7px; font-size: 10px; font-weight: bold; letter-spacing: 0.12em; text-transform: uppercase; font-family: monospace; }
  .metric-value { font-size: 26px; font-weight: 800; color: #fff; padding: 6px 0 2px; }
  .metric-value small { font-size: 12px; color: #666; font-weight: normal; }
  .metric-delta { font-size: 11.5px; font-family: monospace; }
  .metric-detail { display: none; margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--line); font-size: 13px; line-height: 1.55; color: #CCCCCC; }
  .metric-card.open .metric-detail { display: block; }
  .metric-card .chevron { float: right; color: var(--dim); transition: transform .2s; }
  .metric-card.open .chevron { transform: rotate(180deg); }
  .coach-box { display:flex; gap:14px; border-left: 3px solid var(--green); padding: 16px 20px; background: #090909; border-radius: 0 8px 8px 0; margin: 20px 0; }
  .coach-box .kicker { font-size: 11px; text-transform: uppercase; letter-spacing: 0.18em; color: var(--green); font-weight: bold; margin-bottom: 6px; font-family: monospace; }
  .coach-box p { font-style: italic; color: #EEEEEE; margin: 0; line-height: 1.55; }
  .actions { list-style:none; padding:0; margin:0; }
  .actions li { display:flex; gap:10px; margin-bottom: 12px; line-height: 1.5; font-size: 14px; color: #CCCCCC; }
  .actions li .num { flex-shrink:0; width:22px; height:22px; border-radius:50%; background:rgba(34,197,94,.12); color:var(--green); font:bold 11px monospace; display:flex; align-items:center; justify-content:center; margin-top:1px; }
  /* illness watch */
  .watch-card { display:flex; gap:16px; align-items:flex-start; border:1px solid var(--line); border-left:4px solid var(--lvl); border-radius:12px; padding:18px; background:#0A0A0A; margin-bottom:22px; }
  .watch-card .big { width:52px; height:52px; border-radius:14px; display:flex; align-items:center; justify-content:center; background: color-mix(in srgb, var(--lvl) 14%, transparent); color: var(--lvl); flex-shrink:0; }
  .watch-card h3 { margin:0 0 2px; font-size:18px; }
  .watch-card .meta { font-size:11px; font-family:monospace; color:var(--muted); letter-spacing:.06em; text-transform:uppercase; }
  .watch-card ul { margin:10px 0 0; padding-left:18px; color:#CCC; font-size:13.5px; line-height:1.6; }
  .strip-wrap { position:relative; background:#0A0A0A; border:1px solid var(--line); border-radius:12px; padding:16px; margin-bottom:16px; }
  .strip { display:grid; grid-template-columns: repeat(28, 1fr); gap:2px; }
  .strip-cell { position:relative; height:34px; border:none; border-radius:4px; cursor:pointer; padding:0; outline-offset:2px; }
  .ci-dot { position:absolute; left:50%; bottom:4px; width:6px; height:6px; margin-left:-3px; border-radius:50%; background:#fff; box-shadow:0 0 0 1.5px rgba(0,0,0,.5); }
  .cta.primary { background:var(--green); color:#000; border-color:var(--green); font-weight:bold; }
  .cta.primary:hover { color:#000; }
  .cta-row { display:flex; gap:10px; flex-wrap:wrap; align-items:center; }
  .strip-cell:hover, .strip-cell:focus-visible { outline:2px solid #fff; }
  .strip-axis { display:flex; justify-content:space-between; font-size:10px; font-family:monospace; color:var(--dim); margin-top:8px; }
  .legend { display:flex; gap:14px; flex-wrap:wrap; margin-top:12px; font-size:11px; color:#BBB; font-family:monospace; }
  .legend i { display:inline-block; width:10px; height:10px; border-radius:3px; margin-right:5px; vertical-align:-1px; }
  .tip { position:absolute; pointer-events:none; background:#111; border:1px solid #333; border-radius:8px; padding:8px 10px; font-size:12px; font-family:monospace; color:#ddd; width:max-content; max-width:240px; white-space:normal; line-height:1.45; opacity:0; transform:translate(-50%,-110%); transition:opacity .1s; z-index:4; }
  .how { font-size:12.5px; line-height:1.6; color:#999; background:#080808; border:1px dashed #222; border-radius:10px; padding:14px 16px; }
  .how b { color:#ddd; }
  .cta { display:inline-flex; align-items:center; gap:8px; margin-top:14px; background:#0D0D0D; border:1px solid #2a2a2a; color:#ddd; padding:10px 14px; border-radius:8px; text-decoration:none; font-family:monospace; font-size:11px; letter-spacing:.06em; text-transform:uppercase; }
  .cta:hover { border-color: var(--green); color: var(--green); }
  /* charts / tables */
  .chart-card { background: #050505; border: 1px solid var(--line); border-radius: 12px; padding: 16px; margin-bottom: 20px; }
  .chart-card canvas { max-height: 240px; }
  table.workouts { width: 100%; border-collapse: collapse; }
  table.workouts th { text-align: left; padding: 8px; font-size: 11px; text-transform: uppercase; letter-spacing: 0.05em; color: #666; border-bottom: 2px solid var(--line); font-family: monospace; }
  table.workouts td { padding: 10px 8px; font-size: 13px; border-bottom: 1px solid var(--line); color: #ddd; }
  .wk-name { display:flex; align-items:center; gap:10px; }
  .wk-ico { width:32px; height:32px; border-radius:9px; background:rgba(34,197,94,.1); display:flex; align-items:center; justify-content:center; flex-shrink:0; }
  .predict-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 12px; }
  .predict-card { background: #050505; border: 1px solid var(--line); border-radius: 12px; padding: 14px; }
  .predict-arrow { font-family: monospace; font-size: 13px; }
  .download-row { display: flex; gap: 10px; padding: 24px 0; border-top: 1px solid var(--line); flex-wrap: wrap; }
  .dl-btn { display:inline-flex; align-items:center; gap:7px; background: #0D0D0D; border: 1px solid var(--line); color: #ccc; padding: 10px 16px; border-radius: 8px; font-family: monospace; font-size: 11px; letter-spacing: 0.05em; cursor: pointer; }
  .dl-btn:hover { border-color: var(--green); color: var(--green); }
  .footer { padding: 20px 0; color: #444; font-size: 9px; text-transform: uppercase; letter-spacing: 0.12em; font-family: monospace; line-height: 1.7; }
</style>
</head>
<body>
<header class="hero">
  __HERO_SVG__
  <div class="hero-copy">
    <span class="badge">__ICON_SPARKLES__ Weekly physiology</span>
    <h1>__WEEK_RANGE__</h1>
    <div class="subtle">__HISTORY_WEEKS__ weeks of history &bull; Garmin Connect</div>
    <a class="status-pill" id="status-pill" href="#illness" style="color:__LEVEL_COLOR__">
      <span id="status-ico">__LEVEL_ICON__</span><span class="lbl">Illness watch:&nbsp;<span id="status-label">__LEVEL_LABEL__</span></span>
    </a>
  </div>
</header>
<div class="wrap">
  <div class="headline">__ICON_ZAP__<span>__WEEK_HEADLINE__</span></div>

  <div class="rings">
__RINGS__
  </div>

  <div class="tabs">
    <button class="tab-btn active" data-tab="week">__ICON_GAUGE__ This Week</button>
    <button class="tab-btn" data-tab="illness"><span class="dot" id="tab-dot" style="background:__LEVEL_COLOR__"></span> Illness Watch</button>
    <button class="tab-btn" data-tab="trends">__ICON_TRENDING__ Trends</button>
    <button class="tab-btn" data-tab="predictions">__ICON_TARGET__ Predictions</button>
    <button class="tab-btn" data-tab="workouts">__ICON_DUMBBELL__ Workouts</button>
  </div>

  <div class="tab-panel active" id="tab-week">
    <div class="section-label">__ICON_EYE__ What's off — compared with your own last 6 weeks</div>
    <div class="focus-grid">
__FOCUS_HTML__
    </div>
__SLEEP_DRIVERS_HTML__
    <div class="section-label">__ICON_ACTIVITY__ Biometrics — tap a card for the coaching read</div>
    <div class="card-grid">
__METRIC_CARDS__
    </div>
    <div class="coach-box">
      __ICON_SPARKLES_GREEN__
      <div><div class="kicker">Coach takeaway</div><p>"__COACH_TAKE__"</p></div>
    </div>
    <div class="section-label">__ICON_TARGET__ Top actions this week</div>
    <ul class="actions">
__ACTIONS_HTML__
    </ul>
  </div>

  <div class="tab-panel" id="tab-illness">
__ILLNESS_HTML__
  </div>

  <div class="tab-panel" id="tab-trends">
    <div class="section-label">__ICON_TRENDING__ Multi-week trends</div>
__TREND_CHARTS_HTML__
  </div>

  <div class="tab-panel" id="tab-predictions">
    <div class="coach-box">
      __ICON_SPARKLES_GREEN__
      <div><div class="kicker">Next week outlook</div><p>"__NEXT_WEEK_OUTLOOK__"</p></div>
    </div>
    <div class="section-label">__ICON_TARGET__ Projected vs. this week</div>
    <div class="predict-grid">
__PREDICTION_CARDS__
    </div>
  </div>

  <div class="tab-panel" id="tab-workouts">
    <div class="section-label">__ICON_DUMBBELL__ Workouts this week</div>
    <table class="workouts">
      <thead><tr><th>Workout</th><th>Distance</th><th>Duration</th><th>Avg HR</th><th>Calories</th></tr></thead>
      <tbody>
__ACTIVITIES_ROWS__
      </tbody>
    </table>
  </div>

  <div class="download-row">
    <button class="dl-btn" onclick="downloadCSV('daily_metrics.csv', DAILY_CSV)">__ICON_DOWNLOAD__ Daily metrics CSV</button>
    <button class="dl-btn" onclick="downloadCSV('activities.csv', ACTIVITIES_CSV)">__ICON_DOWNLOAD__ Activities CSV</button>
  </div>

  <div class="footer">
    Garmin Connect &bull; Numbers computed in code; narrative by Gemini &bull; Illness watch is pattern detection, not medical advice &bull;
    Generated __GENERATED_AT__ &bull; Icons: Lucide (ISC)
  </div>
</div>

<script>
  // ---- tabs (+ deep link: #illness from the alert email) ----
  function openTab(name) {
    const btn = document.querySelector('.tab-btn[data-tab="' + name + '"]');
    if (!btn) return;
    document.querySelectorAll('.tab-btn').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
    btn.classList.add('active');
    document.getElementById('tab-' + name).classList.add('active');
  }
  document.querySelectorAll('.tab-btn').forEach(btn => btn.addEventListener('click', () => openTab(btn.dataset.tab)));
  document.getElementById('status-pill').addEventListener('click', e => { e.preventDefault(); openTab('illness'); document.querySelector('.tabs').scrollIntoView({behavior:'smooth'}); });
  if (location.hash === '#illness') openTab('illness');

  // ---- metric card accordion ----
  document.querySelectorAll('.metric-card').forEach(card => card.addEventListener('click', () => card.classList.toggle('open')));

  // ---- strip tooltip ----
  function wireStrip(root) {
    const tip = root.querySelector('.tip');
    root.querySelectorAll('.strip-cell').forEach(c => {
      const show = () => {
        const d = new Date(c.dataset.date + 'T00:00:00');
        tip.innerHTML = '<b>' + d.toLocaleDateString(undefined, {weekday:'short', month:'short', day:'numeric'}) + '</b><br>' +
                        c.dataset.level + ' &middot; score ' + c.dataset.score +
                        (c.dataset.note ? '<br><span style="color:#9CA3AF">You said: ' + c.dataset.note + '</span>' : '');
        const r = c.getBoundingClientRect(), p = root.getBoundingClientRect();
        tip.style.left = Math.min(Math.max(r.left - p.left + r.width / 2, 124), p.width - 124) + 'px'; tip.style.top = (r.top - p.top) + 'px'; tip.style.opacity = 1;
      };
      c.addEventListener('mouseenter', show); c.addEventListener('focus', show); c.addEventListener('click', show);
      c.addEventListener('mouseleave', () => tip.style.opacity = 0); c.addEventListener('blur', () => tip.style.opacity = 0);
    });
  }
  document.querySelectorAll('.strip-wrap').forEach(wireStrip);

  // ---- live Illness Watch: the daily check refreshes data/latest_signal.json ----
  const LEVELS = __LEVELS_JSON__;
  const GENERATED = '__GENERATED_AT__';
  fetch('data/latest_signal.json', {cache: 'no-store'}).then(r => r.ok ? r.json() : null).then(sig => {
    if (!sig || !sig.level || !sig.date || sig.date <= GENERATED) return;
    const lv = LEVELS[sig.level] || LEVELS.NODATA;
    const pill = document.getElementById('status-pill');
    pill.style.color = lv.color;
    document.getElementById('status-ico').innerHTML = lv.svg;
    document.getElementById('status-label').textContent = lv.label + ' (' + sig.date.slice(5) + ')';
    document.getElementById('tab-dot').style.background = lv.color;
    const card = document.getElementById('watch-card');
    if (card) {
      card.style.setProperty('--lvl', lv.color);
      card.querySelector('.big').innerHTML = lv.svg_big;
      card.querySelector('h3').textContent = lv.label;
      card.querySelector('.meta').textContent = 'Night of ' + sig.date + ' · score ' + sig.score + ' · updated by the daily check';
      if (sig.explain) card.querySelector('ul').innerHTML = sig.explain.map(x => '<li>' + x + '</li>').join('');
    }
    if (sig.strip) {
      const strip = document.querySelector('#tab-illness .strip');
      strip.innerHTML = sig.strip.map(s => {
        const l = LEVELS[s.level] || LEVELS.NODATA, sc = s.score == null ? '—' : s.score.toFixed(1);
        const note = (s.note || '').replace(/"/g, '&quot;');
        return '<button class="strip-cell" style="background:' + l.color + '" data-date="' + s.date + '" data-level="' + l.label + '" data-score="' + sc + '" data-note="' + note + '" aria-label="' + s.date + ': ' + l.label + ', score ' + sc + '">' + (note ? '<span class="ci-dot"></span>' : '') + '</button>';
      }).join('');
      const ax = document.querySelector('#tab-illness .strip-axis');
      if (ax) ax.innerHTML = '<span>' + sig.strip[0].date.slice(5) + '</span><span>' + sig.strip[sig.strip.length - 1].date.slice(5) + '</span>';
      wireStrip(document.querySelector('#tab-illness .strip-wrap'));
    }
  }).catch(() => {});

  // ---- CSV download on request ----
  const DAILY_CSV = __DAILY_CSV_JSON__;
  const ACTIVITIES_CSV = __ACTIVITIES_CSV_JSON__;
  function downloadCSV(filename, content) {
    const blob = new Blob([content], { type: 'text/csv' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url; a.download = filename;
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    URL.revokeObjectURL(url);
  }

  // ---- trend charts (one measure per chart; hover tooltip on) ----
  Chart.defaults.color = '#888888';
  Chart.defaults.borderColor = '#1C1C1C';
  const trendLabels = __TREND_LABELS_JSON__;
  const trendSeries = __TREND_SERIES_JSON__;
  const chartSpecs = [
    { id: 'chart-sleep', key: 'sleep_score', label: 'Sleep Score', color: '#3B82F6' },
    { id: 'chart-hrv', key: 'overnight_hrv', label: 'HRV (ms)', color: '#22C55E' },
    { id: 'chart-rhr', key: 'resting_hr', label: 'Resting HR (bpm)', color: '#EF4444' },
  ];
  chartSpecs.forEach(spec => {
    const el = document.getElementById(spec.id);
    if (!el || !trendSeries[spec.key]) return;
    new Chart(el, {
      type: 'line',
      data: { labels: trendLabels, datasets: [{
        label: spec.label, data: trendSeries[spec.key], borderColor: spec.color, borderWidth: 2,
        backgroundColor: spec.color + '22', fill: true, tension: 0.25, pointRadius: 4, pointHoverRadius: 6,
      }] },
      options: {
        interaction: { mode: 'index', intersect: false },
        plugins: { legend: { display: false }, tooltip: { backgroundColor: '#111', borderColor: '#333', borderWidth: 1 } },
        scales: { y: { grid: { color: '#1C1C1C' } }, x: { grid: { display: false } } },
      },
    });
  });
</script>
</body>
</html>"""


def _metric_delta_html(entry) -> str:
    delta = entry["delta_vs_last_week"]
    if delta is None:
        return '<span class="metric-delta" style="color:#555;">— no prior week yet</span>'
    good = (delta > 0) == entry["higher_is_better"] if delta != 0 else None
    if delta == 0:
        color, arrow = "#888", "→"
    else:
        color = "#22C55E" if good else "#EF4444"
        arrow = "▲" if delta > 0 else "▼"
    return f'<span class="metric-delta" style="color:{color};">{arrow} {abs(delta)} vs last week</span>'


METRIC_ICONS = {
    "sleep_score": "moon", "overnight_hrv": "heart-pulse", "resting_hr": "heart", "avg_stress": "brain",
    "steps": "footprints", "weekly_intensity_minutes": "flame", "body_battery_high": "battery-charging",
    "body_battery_low": "battery-charging",
}
METRIC_COLORS = {
    "sleep_score": "#3B82F6", "overnight_hrv": "#22C55E", "resting_hr": "#EF4444", "avg_stress": "#F59E0B",
    "steps": "#A78BFA", "weekly_intensity_minutes": "#F97316", "body_battery_high": "#06B6D4", "body_battery_low": "#06B6D4",
}
LOG_EVENT_URL = "https://github.com/Neshmwaniki/garmin-weekly-report/actions/workflows/log-health-event.yml"


def _build_metric_cards_html(trends: dict, averages: dict, ai_metrics: dict) -> str:
    units = {
        "sleep_score": ("", " /100"), "overnight_hrv": ("", " ms"), "resting_hr": ("", " bpm"),
        "avg_stress": ("", " /100"), "steps": ("", "/day"), "weekly_intensity_minutes": ("", " min"),
        "body_battery_high": ("", ""), "body_battery_low": ("", ""),
    }
    detail_map = {
        "sleep_score": ai_metrics.get("sleep", ""), "overnight_hrv": ai_metrics.get("cardio_recovery", ""),
        "resting_hr": ai_metrics.get("cardio_recovery", ""), "avg_stress": ai_metrics.get("stress_recovery", ""),
        "steps": ai_metrics.get("activity_load", ""), "weekly_intensity_minutes": ai_metrics.get("activity_load", ""),
        "body_battery_high": ai_metrics.get("stress_recovery", ""), "body_battery_low": ai_metrics.get("stress_recovery", ""),
    }
    cards = []
    for key, label, *_ in TREND_METRICS:
        entry = trends[key]
        val = entry["current"]
        if val is None:
            val_display = "—"
        elif key in ("steps", "weekly_intensity_minutes"):
            val_display = f"{val:,.0f}"
        else:
            val_display = val
        prefix, suffix = units.get(key, ("", ""))
        color = METRIC_COLORS.get(key, "#888")
        cards.append(
            '      <div class="metric-card">\n'
            f'        <span class="chevron">{ui.icon("chevron-down", 14)}</span>\n'
            f'        <div class="metric-label" style="color:{color};">{ui.icon(METRIC_ICONS.get(key, "activity"), 14, color)} {label}</div>\n'
            f'        <div class="metric-value">{prefix}{val_display}<small>{suffix}</small></div>\n'
            f'        {_metric_delta_html(entry)}\n'
            f'        <div class="metric-detail">{detail_map.get(key, "")}</div>\n'
            '      </div>')
    return "\n".join(cards)


def _build_actions_html(actions: list) -> str:
    items = [f'      <li><span class="num">{i}</span><span>{a}</span></li>' for i, a in enumerate(actions, 1)]
    return "\n".join(items) or "      <li>Review your dashboard for this week's focus areas.</li>"


def _build_activities_rows(activities: list) -> str:
    if not activities:
        return '      <tr><td colspan="5" style="text-align:center;color:#555;font-style:italic;">No activities recorded this week.</td></tr>'
    rows = []
    for a in activities:
        dist = f"{a['distance_km']} km" if a.get("distance_km") else "—"
        try:
            when = date.fromisoformat(a.get("date", "")).strftime("%a %d")
        except ValueError:
            when = ""
        rows.append(
            f'      <tr><td><div class="wk-name"><span class="wk-ico">{ui.activity_icon(a.get("type"))}</span>'
            f'<span>{a.get("name") or a.get("type") or "Activity"}<br><small style="color:#666;font-family:monospace;">{when}</small></span></div></td>'
            f'<td>{dist}</td><td>{a.get("duration_min", "—")} min</td>'
            f'<td>{a.get("avg_hr") or "—"} bpm</td><td>{a.get("calories") or "—"}</td></tr>'
        )
    return "\n".join(rows)


def _rank(health, key):
    return next((m for m in health["ranking"] if m["key"] == key), None)


def _build_rings(averages: dict, health: dict) -> str:
    hrv_n, sl_n = _rank(health, "hrv"), _rank(health, "sleep_score")
    im_n, bb_n = _rank(health, "intensity"), _rank(health, "bb_high")
    hrv = averages.get("overnight_hrv")
    hrv_norm = hrv_n["your_normal"] if hrv_n else None
    usual_week = round(im_n["your_normal"] * 7) if im_n else None
    im = averages.get("weekly_intensity_minutes")
    return "\n".join([
        ui.ring(averages.get("sleep_score"), 100, "#3B82F6", "Sleep score", "", "moon",
                f"your normal {sl_n['your_normal']:.0f}" if sl_n else ""),
        ui.ring(hrv, (hrv_norm or hrv or 100) * 1.25, "#22C55E", "HRV", "ms", "heart-pulse",
                f"your normal {hrv_norm:.0f}" if hrv_norm else ""),
        ui.ring(averages.get("body_battery_high"), 100, "#06B6D4", "Body Battery", "", "battery-charging",
                f"your normal {bb_n['your_normal']:.0f}" if bb_n else "daily peak"),
        ui.ring(im, (usual_week or im or 150) * 1.25, "#F97316", "Intensity", "min", "flame",
                f"your usual {usual_week}" if usual_week else ""),
    ])


# status -> (status colour, icon, label). Colour always ships with icon + words.
STATUS_STYLE = {
    "off":    ("#f18a59", "triangle-alert", "Off for you"),
    "watch":  ("#fbb315", "eye", "Worth watching"),
    "better": ("#0aac23", "trending-up", "Better than usual"),
    "normal": ("#888888", "target", "Normal for you"),
    "high":   ("#888888", "trending-up", "Higher than usual"),
    "low":    ("#888888", "trending-down", "Lower than usual"),
}


def _fmt(m, v):
    if m["key"] == "sleep_h":
        return f"{v:.1f}h"
    if m["key"] == "steps":
        return f"{v:,.0f}"
    unit = m["unit"] if m["unit"] and m["unit"] not in ("min/day", "/day") else ""
    return f"{v:.0f}{(' ' + unit) if unit else ''}"


def _build_focus_html(health: dict) -> str:
    ranking = health["ranking"]
    flagged = [m for m in ranking if m["status"] in ("off", "watch")]
    better = [m for m in ranking if m["status"] == "better"]
    cards = []
    if not flagged:
        cards.append(
            f'      <div class="focus"><div class="badge-ico">{ui.icon("shield-check", 20, "#0aac23")}</div>'
            '<div><h4>Nothing unusual this week</h4><div class="nums">Every tracked metric is within your normal range.</div></div></div>')
    for m in (flagged + better)[:4]:
        color, ic, label = STATUS_STYLE.get(m["status"], STATUS_STYLE["normal"])
        per_day = " / day" if m["key"] in ("intensity", "steps") else ""
        cards.append(
            '      <div class="focus">\n'
            f'        <div class="badge-ico">{ui.icon(m["icon"], 20, color)}</div>\n'
            f'        <div><h4>{m["label"]}</h4>\n'
            f'          <div class="nums">{_fmt(m, m["this_week"])}{per_day} vs your {_fmt(m, m["your_normal"])}</div>\n'
            f'          <span class="chip" style="color:{color}">{ui.icon(ic, 11, color)} {label}</span></div>\n'
            '      </div>')
    return "\n".join(cards)


def _build_sleep_drivers_html(health: dict) -> str:
    sd = health["sleep"]
    if not sd.get("drivers"):
        return ""
    rows = "\n".join(
        f'      <div class="driver">{ui.icon(d["icon"], 18, "#3B82F6")}<div><b>{d["title"]}</b><span>{d["text"]}</span></div></div>'
        for d in sd["drivers"])
    return (f'    <div class="section-label">{ui.icon("moon", 14)} What\'s shaping your sleep</div>\n'
            f'    <div class="drivers">\n{rows}\n    </div>')


def _level_meta_json() -> str:
    out = {}
    for k, v in hs.LEVELS.items():
        out[k] = {"label": v["label"], "color": v["color"],
                  "svg": ui.icon(v["icon"], 15, v["color"]), "svg_big": ui.icon(v["icon"], 28, v["color"])}
    return json.dumps(out)


def _build_illness_html(health: dict) -> str:
    latest = health["latest"]
    lv = hs.LEVELS[latest["level"] if latest else "NODATA"]
    bullets = "".join(f"<li>{b}</li>" for b in health["latest_explain"]) or "<li>Waiting for more nights of data.</li>"
    strip = health["strip"]
    model = health["model"]
    t = model["thresholds"]
    cal = model.get("calibration") or {}
    legend = "".join(f'<span><i style="background:{hs.LEVELS[k]["color"]}"></i>{hs.LEVELS[k]["label"]}</span>'
                     for k in ("CLEAR", "WATCH", "AMBER", "RED", "NODATA"))
    legend += '<span><i style="background:#444;position:relative"><span class="ci-dot" style="bottom:2px"></span></i>You checked in</span>'
    eps = health.get("episodes") or []
    ep_txt = "; ".join(f'{e["start"]} to {e["end"]}' for e in eps) or "none yet"
    meta = f'Night of {latest["date"]} &middot; score {latest["score"]}' if latest else "No data yet"
    return f"""    <div class="watch-card" id="watch-card" style="--lvl:{lv['color']}">
      <div class="big">{ui.icon(lv['icon'], 28, lv['color'])}</div>
      <div><h3>{lv['label']}</h3><div class="meta">{meta}</div><ul>{bullets}</ul></div>
    </div>
    <div class="section-label">{ui.icon('calendar-days', 14)} Last 28 nights — tap a day</div>
    <div class="strip-wrap">
      {ui.risk_strip(strip, hs.LEVELS)}
      <div class="strip-axis"><span>{strip[0]['date'][5:]}</span><span>{strip[-1]['date'][5:]}</span></div>
      <div class="legend">{legend}</div>
      <div class="tip"></div>
    </div>
    <div class="how">
      <b>How it works.</b> Each morning, last night's HRV and resting HR (plus breathing rate and sleeping HR as that history builds)
      are compared with <i>your own</i> previous 4 weeks. Dips that last more than one night count extra; a one-night dip straight after
      a very heavy training day doesn't. Early warning at score &ge; <b>{t['amber']}</b>, strong signal at &ge; <b>{t['red']}</b> &mdash;
      the daily check emails you only at those two levels.<br><br>
      <b>What it has learned.</b> Fitted to {cal.get('illness_episodes', 0)} illness episode(s) ({ep_txt}) and
      {cal.get('not_illness_labels', 0)} "not illness" labels. The early-warning line sits halfway between your weakest real warning
      (score {cal.get('weakest_illness_peak', '—')}) and the strongest day you said wasn't illness ({cal.get('strongest_not_illness', '—')}),
      and re-fits every time you log an event.<br><br>
      <b>Check-ins teach it.</b> After a flag you'll get a 30-second, 5-tap survey that morning and the next two. Your answers
      become labels automatically: symptoms → illness; otherwise your gut call (fighting something off, training, stress, a bad night).
      Check in on a rough morning even without a flag &mdash; illnesses the watch missed are the most useful labels of all.
      {health.get('checkins_28d', 0)} check-in(s) in the last 28 days.
      <div class="cta-row"><a class="cta primary" href="checkin.html">{ui.icon('target', 14, '#000')} Check in now</a>
      <a class="cta" href="{LOG_EVENT_URL}" target="_blank" rel="noopener">Log manually</a></div>
    </div>"""


def _build_trend_charts_html(trends: dict) -> str:
    specs = [("chart-sleep", "sleep_score", "Weekly Sleep Score"), ("chart-hrv", "overnight_hrv", "Overnight HRV"), ("chart-rhr", "resting_hr", "Resting Heart Rate")]
    blocks = []
    for chart_id, key, title in specs:
        if trends[key]["history_weeks"] < 2:
            blocks.append(f'''    <div class="chart-card">
      <div class="section-label">{title}</div>
      <p style="color:#555;font-size:13px;">Building your baseline — check back after a couple more weeks of data.</p>
    </div>''')
        else:
            blocks.append(f'''    <div class="chart-card">
      <div class="section-label">{title}</div>
      <canvas id="{chart_id}"></canvas>
    </div>''')
    return "\n".join(blocks)


def _build_prediction_cards(trends: dict) -> str:
    cards = []
    for key, label, higher_is_better, *_ in TREND_METRICS:
        entry = trends[key]
        cur = entry["current"]
        proj = entry["predicted_next_week"]
        if proj is None:
            body = f'<div style="color:#555;font-size:12px;margin-top:6px;">Need {max(0, 3 - entry["history_weeks"])} more week(s) of data</div>'
        else:
            delta = r1(proj - cur) if cur is not None else None
            good = (delta or 0) >= 0 if higher_is_better else (delta or 0) <= 0
            color = "#22C55E" if good else "#EF4444"
            arrow = "▲" if (delta or 0) > 0 else ("▼" if (delta or 0) < 0 else "→")
            body = f'<div class="predict-arrow" style="color:{color};">{cur} → {proj} {arrow}</div>'
        cards.append(f'''      <div class="predict-card">
        <div class="metric-label" style="color:#888;font-size:10px;font-family:monospace;text-transform:uppercase;letter-spacing:0.1em;">{label}</div>
        {body}
      </div>''')
    return "\n".join(cards)


def build_full_report_html(averages, trends, ai_analysis, history, rows, activities, start: date, end: date, health: dict) -> str:
    trend_labels = [h["week_end"] for h in history] + [end.isoformat()]
    trend_labels_display = [date.fromisoformat(d).strftime("%b %d") for d in trend_labels]
    trend_series = {}
    for key, *_ in TREND_METRICS:
        series = [h["averages"].get(key) for h in history if isinstance(h.get("averages", {}).get(key), (int, float))]
        if trends[key]["history_weeks"] >= 2:
            trend_series[key] = series + ([averages.get(key)] if isinstance(averages.get(key), (int, float)) else [])

    latest = health["latest"]
    lv = hs.LEVELS[latest["level"] if latest else "NODATA"]
    html = DASHBOARD_TEMPLATE
    replacements = {
        "__PAGE_TITLE__": f"Weekly Report — {start.strftime('%b %d')} to {end.strftime('%b %d, %Y')}",
        "__HERO_SVG__": ui.hero_svg(health["hrv28"], lv["color"], "ridge line = your last 28 nights of HRV"),
        "__WEEK_RANGE__": f"{start.strftime('%b %d')} — {end.strftime('%b %d, %Y')}",
        "__HISTORY_WEEKS__": str(len(history)),
        "__LEVEL_COLOR__": lv["color"],
        "__LEVEL_ICON__": ui.icon(lv["icon"], 15, lv["color"]),
        "__LEVEL_LABEL__": lv["label"],
        "__WEEK_HEADLINE__": ai_analysis["week_headline"],
        "__RINGS__": _build_rings(averages, health),
        "__FOCUS_HTML__": _build_focus_html(health),
        "__SLEEP_DRIVERS_HTML__": _build_sleep_drivers_html(health),
        "__METRIC_CARDS__": _build_metric_cards_html(trends, averages, ai_analysis["metrics"]),
        "__COACH_TAKE__": ai_analysis["coach_take"],
        "__ACTIONS_HTML__": _build_actions_html(ai_analysis["top_actions"]),
        "__ILLNESS_HTML__": _build_illness_html(health),
        "__TREND_CHARTS_HTML__": _build_trend_charts_html(trends),
        "__NEXT_WEEK_OUTLOOK__": ai_analysis["next_week_outlook"],
        "__PREDICTION_CARDS__": _build_prediction_cards(trends),
        "__ACTIVITIES_ROWS__": _build_activities_rows(activities),
        "__LEVELS_JSON__": _level_meta_json(),
        "__DAILY_CSV_JSON__": json.dumps(daily_to_csv(rows)),
        "__ACTIVITIES_CSV_JSON__": json.dumps(activities_to_csv(activities)),
        "__TREND_LABELS_JSON__": json.dumps(trend_labels_display),
        "__TREND_SERIES_JSON__": json.dumps(trend_series),
        "__ICON_SPARKLES_GREEN__": ui.icon("sparkles", 20, "#22C55E"),
        "__ICON_SPARKLES__": ui.icon("sparkles", 12, "#22C55E"),
        "__ICON_ZAP__": ui.icon("zap", 18, "#22C55E"),
        "__ICON_GAUGE__": ui.icon("gauge", 14),
        "__ICON_TRENDING__": ui.icon("trending-up", 14),
        "__ICON_TARGET__": ui.icon("target", 14),
        "__ICON_DUMBBELL__": ui.icon("dumbbell", 14),
        "__ICON_EYE__": ui.icon("eye", 14),
        "__ICON_ACTIVITY__": ui.icon("activity", 14),
        "__ICON_DOWNLOAD__": ui.icon("download", 14),
        "__GENERATED_AT__": end.isoformat(),
    }
    for token, value in replacements.items():
        html = html.replace(token, value)
    leftover = [t for t in replacements if t in html]
    assert not leftover, leftover
    return html


def save_report_html(html: str) -> None:
    with open("report.html", "w", encoding="utf-8") as f:
        f.write(html)


# ---------- highlights email — lean, visual, no attachments ----------

def build_highlights_email(averages, trends, ai_analysis, rows, start: date, end: date, health: dict) -> str:
    hrv_rank = next((m for m in health["ranking"] if m["key"] == "hrv"), None)
    chart_url = build_email_chart_url(rows, hrv_rank["your_normal"] if hrv_rank else None)
    ws = health["watch_summary"]
    peak = health["worst"]
    lv = hs.LEVELS[peak["level"] if peak else "NODATA"]
    if peak and peak["level"] in ("AMBER", "RED"):
        watch_line = f'{lv["emoji"]} <b style="color:{lv["color"]}">Illness watch:</b> {lv["label"].lower()} on {date.fromisoformat(peak["date"]).strftime("%a %d")}. Now: {ws["latest_level"].lower()}.'
    elif peak and peak["level"] == "WATCH":
        watch_line = f'{lv["emoji"]} <b style="color:{lv["color"]}">Illness watch:</b> one or two softer dips, nothing that crossed the early-warning line.'
    else:
        watch_line = '🟢 <b style="color:#0aac23">Illness watch:</b> clear all week.'
    off = [m for m in health["ranking"] if m["status"] in ("off", "watch")][:2]
    focus_line = ("🎯 <b>Most unusual for you:</b> " + "; ".join(
        f'{m["label"]} {_fmt(m, m["this_week"])} vs your {_fmt(m, m["your_normal"])}' for m in off)) if off else \
        "🎯 <b>Most unusual for you:</b> nothing — every metric sat within your normal range."
    tile_icons = {"sleep_score": "🌙", "overnight_hrv": "💚", "resting_hr": "❤️", "weekly_intensity_minutes": "🔥"}

    tiles = []
    tile_defs = [("sleep_score", "Sleep Score", ""), ("overnight_hrv", "HRV", "ms"), ("resting_hr", "Resting HR", "bpm"), ("weekly_intensity_minutes", "Intensity Mins", "")]
    for key, label, unit in tile_defs:
        entry = trends[key]
        val = entry["current"] if entry["current"] is not None else "—"
        delta = entry["delta_vs_last_week"]
        if delta is None:
            delta_html = '<span style="color:#555;">first week logged</span>'
        else:
            good = (delta > 0) == entry["higher_is_better"] if delta != 0 else None
            color = "#888" if delta == 0 else ("#22C55E" if good else "#EF4444")
            arrow = "→" if delta == 0 else ("▲" if delta > 0 else "▼")
            delta_html = f'<span style="color:{color};">{arrow} {abs(delta)}</span>'
        tiles.append(f"""        <td width="25%" style="padding:10px 6px;text-align:center;">
          <div style="font-size:16px;line-height:1;">{tile_icons.get(key, "")}</div>
          <div style="font-size:22px;font-weight:800;color:#fff;">{val}<span style="font-size:10px;color:#666;"> {unit}</span></div>
          <div style="font-size:9px;color:#888;text-transform:uppercase;letter-spacing:0.06em;font-family:monospace;margin:2px 0;">{label}</div>
          <div style="font-size:10px;font-family:monospace;">{delta_html}</div>
        </td>""")
    tiles_html = "\n".join(tiles)

    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
</head>
<body style="background-color:#050505;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif;color:#fff;margin:0;padding:20px 0;">
  <div style="max-width:520px;margin:0 auto;background-color:#0D0D0D;border:1px solid #1C1C1C;border-radius:16px;overflow:hidden;">
    <div style="height:4px;background:linear-gradient(90deg,#22C55E,#10B981,#3B82F6);"></div>
    <div style="padding:28px 28px 18px;">
      <span style="display:inline-block;background-color:rgba(34,197,94,0.1);border:1px solid rgba(34,197,94,0.3);padding:5px 12px;border-radius:20px;font-size:10px;color:#22C55E;font-weight:bold;letter-spacing:0.15em;text-transform:uppercase;font-family:monospace;">Weekly Report</span>
      <h1 style="font-size:20px;font-weight:800;letter-spacing:-0.02em;margin:12px 0 4px;text-transform:uppercase;">{start.strftime('%b %d')} — {end.strftime('%b %d, %Y')}</h1>
      <p style="font-size:14px;line-height:1.5;color:#D1D5DB;margin:10px 0 0;">{ai_analysis['week_headline']}</p>
    </div>
    <div style="background-color:#050505;border-top:1px solid #1C1C1C;border-bottom:1px solid #1C1C1C;">
      <table width="100%" cellpadding="0" cellspacing="0" border="0" style="border-collapse:collapse;">
        <tr>
{tiles_html}
        </tr>
      </table>
    </div>
    <div style="padding:16px 28px 4px;font-size:13px;line-height:1.6;color:#D1D5DB;">
      <div style="margin-bottom:6px;">{watch_line}</div>
      <div>{focus_line}</div>
    </div>
    <div style="padding:8px 0 0;text-align:center;background-color:#050505;">
      <img src="{chart_url}" alt="Nightly HRV against your normal" style="max-width:100%;display:block;border:none;">
    </div>
    <div style="padding:22px 28px;border-top:1px solid #1C1C1C;">
      <div style="border-left:3px solid #22C55E;padding-left:14px;">
        <p style="font-size:13.5px;line-height:1.5;color:#EEEEEE;font-style:italic;margin:0;">"{ai_analysis['coach_take']}"</p>
      </div>
    </div>
    <div style="padding:8px 28px 32px;text-align:center;">
      <a href="{REPORT_URL}" target="_blank" style="display:block;background-color:#22C55E;color:#000 !important;text-decoration:none;padding:15px 20px;border-radius:10px;font-weight:800;font-size:12px;letter-spacing:0.12em;text-transform:uppercase;font-family:monospace;">Open Interactive Dashboard &gt;</a>
      <p style="font-size:11px;color:#555;margin:14px 0 0;">Trends, predictions, per-metric coaching &amp; workout logs live there. CSVs are on the dashboard if you need the raw numbers.</p>
    </div>
  </div>
</body>
</html>"""


def send_email(subject: str, html_body: str):
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = env("GMAIL_USER")
    msg["To"] = env("RECIPIENT_EMAIL")
    msg.attach(MIMEText("Your weekly Garmin report is ready. Open in an HTML-capable email client, or visit the dashboard link.", "plain"))
    msg.attach(MIMEText(html_body, "html"))

    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(env("GMAIL_USER"), env("GMAIL_APP_PASSWORD"))
        smtp.sendmail(env("GMAIL_USER"), env("RECIPIENT_EMAIL"), msg.as_string())


# ---------- health context (illness watch, baseline ranking, sleep drivers) ----------

def build_health_context(series: dict, end: date) -> dict:
    model = hs.load_model()
    strip = hs.run_range(series, end - timedelta(days=27), end, model)
    week = strip[-7:]
    scored = [s for s in week if s["level"] != "NODATA"]
    worst = max(scored, key=lambda s: s["score"], default=None)
    latest = next((s for s in reversed(strip) if s["level"] != "NODATA"), None)
    log = hs.load_log()
    store = ci.load()
    hrv28 = [(series.get(s["date"]) or {}).get("hrv") for s in strip]
    return {
        "model": model,
        "strip": [{"date": s["date"], "level": s["level"], "score": s["score"],
                   "note": ci.summary(store.get("by_date", {}).get(s["date"]))} for s in strip],
        "checkins_28d": sum(1 for s in strip if s["date"] in store.get("by_date", {})),
        "latest": latest,
        "latest_explain": hs.explain(latest) if latest else [],
        "worst": worst,
        "ranking": hs.week_vs_baseline(series, end),
        "sleep": hs.sleep_drivers(series, end),
        "hrv28": hrv28,
        "episodes": log.get("episodes", []),
        "watch_summary": {
            "week_peak_level": hs.LEVELS[worst["level"]]["label"] if worst else "No data",
            "week_peak_date": worst["date"] if worst else None,
            "latest_level": hs.LEVELS[latest["level"]]["label"] if latest else "No data",
            "amber_days_this_week": sum(1 for s in week if s["level"] in ("AMBER", "RED")),
        },
    }


# ---------- main ----------

def _set_output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{name}={value}\n")


def main():
    start, end = report_week()
    _set_output("week_end", end.isoformat())

    # The workflow has backup schedule slots; whichever fires first does the
    # work and the rest exit here, so you never get the same week twice.
    already = os.path.join(REPORTS_DIR, f"report_{end.isoformat()}.json")
    if os.path.exists(already) and os.environ.get("FORCE", "").lower() not in ("1", "true", "yes"):
        print(f"Report for week ending {end} already sent ({already}) — skipping.")
        _set_output("skipped", "true")
        return
    _set_output("skipped", "false")

    print(f"Pulling Garmin data {start} -> {end}")

    client = login()
    rows, activities = pull_week(client, end)
    averages = compute_averages(rows)

    history = load_history(before_date=end)
    print(f"Loaded {len(history)} prior week(s) of history for comparison")
    trends = compute_metric_trends(history, averages)

    # Day-level store + illness watch + "what's off for YOU" ranking.
    series = hs.load_series()
    hs.merge_rows(series, {r["date"]: hs.row_from_report(r) for r in rows})
    hs.save_series(series)
    health = build_health_context(series, end)

    context = {
        "week_start": start.isoformat(),
        "week_end": end.isoformat(),
        "averages": averages,
        "trends": {k: {kk: vv for kk, vv in v.items() if kk != "label"} for k, v in trends.items()},
        "daily_breakdown": [
            {
                "date": r["date"], "weekday": r["weekday"], "sleep_score": r.get("sleep_score"),
                "resting_hr": r.get("resting_hr"), "hrv": daily_hrv(r),
                "stress": r.get("avg_stress"), "steps": r.get("steps"),
            }
            for r in rows
        ],
        "activities": activities,
        "focus_ranking": health["ranking"][:5],
        "sleep_drivers": health["sleep"],
        "illness_watch": health["watch_summary"],
        "last_week_headline": (history[-1].get("ai_analysis") or {}).get("week_headline") if history else None,
    }

    print("Running Gemini coaching analysis...")
    ai_analysis = get_gemini_analysis(context)

    # Save this week's snapshot for future weeks' comparisons/predictions.
    report_data = {
        "week_start": start.isoformat(),
        "week_end": end.isoformat(),
        "daily_data": rows,
        "activities": activities,
        "averages": averages,
        "ai_analysis": ai_analysis,
        "health": {k: health[k] for k in ("ranking", "sleep", "watch_summary")},
    }
    save_report_json(report_data, end)

    full_html = build_full_report_html(averages, trends, ai_analysis, history, rows, activities, start, end, health)
    save_report_html(full_html)
    ci.write_page()  # keep the phone survey in step with checkins.QUESTIONS
    print("Interactive dashboard saved to report.html")

    highlights_html = build_highlights_email(averages, trends, ai_analysis, rows, start, end, health)
    subject = f"🏃 Weekly Report — {start.strftime('%b %d')} to {end.strftime('%b %d, %Y')}"
    send_email(subject, highlights_html)
    print("Highlights email sent.")


if __name__ == "__main__":
    main()
