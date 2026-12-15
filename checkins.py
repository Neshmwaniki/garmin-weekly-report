"""
Morning check-ins — the 30-second phone survey that teaches the illness watch.

Flow
----
1. A flag (or you, any morning) opens  checkin.html  on GitHub Pages.
2. Five tap questions -> one "Send" -> your mail app opens a pre-filled email
   to your own Gmail with subject  [illness-watch check-in] YYYY-MM-DD.
3. Next morning daily_check.py reads those emails over IMAP (same Gmail app
   password the report already uses), stores the coded answers in
   data/checkins.json, and turns finished flags into labels in
   data/health_log.json — then the thresholds re-fit.

Privacy: only coded answers are stored in the repo. The free-text note stays in
your inbox and is never written to the repo.
"""

from __future__ import annotations

import email
import imaplib
import json
import os
import re
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from email.header import decode_header, make_header

import health_signals as hs

CHECKINS_PATH = os.path.join(hs.DATA_DIR, "checkins.json")
SUBJECT_TAG = "[illness-watch check-in]"
PAGE_URL = "https://neshmwaniki.github.io/garmin-weekly-report/checkin.html"

# The survey. Order = order on the page. `multi` questions accept several codes.
QUESTIONS = [
    {"id": "feel", "title": "How do you feel right now?", "multi": False, "options": [
        ("great", "😀", "Great"), ("fine", "🙂", "Fine"), ("off", "😐", "A bit off"),
        ("rough", "😣", "Rough"), ("sick", "🤒", "Sick")]},
    {"id": "symptoms", "title": "Any of these?", "hint": "Tap all that apply", "multi": True, "options": [
        ("none", "✅", "None"), ("throat", "🗣️", "Sore throat"), ("nose", "🤧", "Runny / blocked nose"),
        ("cough", "😮‍💨", "Cough"), ("fever", "🌡️", "Fever or chills"), ("aches", "🦴", "Body aches"),
        ("headache", "🤕", "Headache"), ("stomach", "🤢", "Stomach upset"), ("tired", "🥱", "Unusually tired")]},
    {"id": "sleep", "title": "Last night's sleep", "multi": False, "options": [
        ("fine", "😴", "Slept fine"), ("late", "🌙", "Went to bed late"), ("woke", "🔁", "Woke up a lot"),
        ("disturbed", "👶", "Woken by family / noise"), ("ill", "🤒", "Felt ill in the night")]},
    {"id": "context", "title": "Anything in the last 48 hours?", "hint": "Tap all that apply", "multi": True, "options": [
        ("nothing", "➖", "Nothing unusual"), ("training", "🏋️", "Hard training"), ("stress", "💼", "Work / life stress"),
        ("alcohol", "🍷", "Alcohol"), ("late_meal", "☕", "Late meal or caffeine"), ("travel", "✈️", "Travel")]},
    {"id": "cause", "title": "Your gut call — what is this?", "multi": False, "options": [
        ("getting_sick", "🤒", "Getting sick"), ("fighting_off", "🛡️", "Fighting something off"),
        ("training", "🏃", "Training fatigue"), ("stress", "💼", "Stress"),
        ("bad_night", "🌙", "Just a bad night"), ("not_sure", "🤷", "Not sure")]},
]
VALID = {q["id"]: {o[0] for o in q["options"]} for q in QUESTIONS}
MULTI = {q["id"] for q in QUESTIONS if q["multi"]}
REAL_SYMPTOMS = {"throat", "nose", "cough", "fever", "aches", "headache", "stomach"}
CAUSE_TO_KIND = {"fighting_off": "fought_off", "training": "training_fatigue", "stress": "work_stress",
                 "bad_night": "poor_sleep", "not_sure": "false_alarm", "getting_sick": "illness"}
LABELS = {q["id"]: {o[0]: o[2] for o in q["options"]} for q in QUESTIONS}


# ------------------------------------------------------------------ store

def load() -> dict:
    try:
        with open(CHECKINS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {"by_date": {}, "seen": []}


def save(store: dict) -> None:
    store["seen"] = store.get("seen", [])[-300:]
    hs._save(CHECKINS_PATH, store)


# ------------------------------------------------------------------ parse

LINE = re.compile(r"^\s*([a-z_]+)\s*:\s*(.*?)\s*$", re.I)


def parse_body(text: str) -> dict | None:
    """Parse the e-mail body the page writes. Lines look like
    'feel: rough (Rough)' or 'symptoms: throat, fever (Sore throat, Fever...)'.
    Unknown codes are dropped; the note is ignored on purpose."""
    out = {}
    for raw in text.splitlines():
        m = LINE.match(raw)
        if not m:
            continue
        key, val = m.group(1).lower(), m.group(2)
        if key == "date":
            try:
                out["date"] = date.fromisoformat(val[:10]).isoformat()
            except ValueError:
                pass
            continue
        if key == "flag":
            out["flag"] = val.split()[0].upper() if val else None
            continue
        if key not in VALID:
            continue
        codes = re.split(r"[,\s]+", val.split("(")[0].strip().lower())
        codes = [c for c in codes if c in VALID[key]]
        if not codes:
            continue
        out[key] = codes if key in MULTI else codes[0]
    if "date" not in out or not any(k in out for k in VALID):
        return None
    for k in MULTI:
        if k in out and len(out[k]) > 1:
            out[k] = [c for c in out[k] if c not in ("none", "nothing")] or out[k][:1]
    return out


def summary(ci: dict) -> str:
    """Short human line for tooltips: 'Rough · Sore throat, Fever · gut: Getting sick'."""
    if not ci:
        return ""
    parts = []
    if ci.get("feel"):
        parts.append(LABELS["feel"][ci["feel"]])
    sy = [LABELS["symptoms"][s] for s in ci.get("symptoms", []) if s != "none"]
    if sy:
        parts.append(", ".join(sy))
    if ci.get("cause"):
        parts.append("gut: " + LABELS["cause"][ci["cause"]])
    return " · ".join(parts)


# ------------------------------------------------------------------ Gmail (IMAP)

def _text_of(msg) -> str:
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition", "")):
                return part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                html = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
                return re.sub(r"<br\s*/?>|</p>|</div>", "\n", html, flags=re.I)
        return ""
    return msg.get_payload(decode=True).decode(msg.get_content_charset() or "utf-8", "replace")


def fetch_gmail(user: str, app_password: str, days: int = 14) -> list:
    """Return [(message_id, body_text)] for check-in mails from the last `days`.
    Looks in All Mail so it works whether the mail landed in Inbox or Sent."""
    found = []
    imap = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    try:
        imap.login(user, app_password)
        for box in ('"[Gmail]/All Mail"', '"[Google Mail]/All Mail"', "INBOX"):
            typ, _ = imap.select(box, readonly=True)
            if typ == "OK":
                break
        since = (date.today() - timedelta(days=days)).strftime("%d-%b-%Y")
        typ, data = imap.search(None, f'(SINCE {since} SUBJECT "illness-watch check-in")')
        for num in (data[0].split() if typ == "OK" and data and data[0] else []):
            typ, msg_data = imap.fetch(num, "(RFC822)")
            if typ != "OK":
                continue
            msg = email.message_from_bytes(msg_data[0][1])
            subject = str(make_header(decode_header(msg.get("Subject", ""))))
            if SUBJECT_TAG not in subject.lower():
                continue
            found.append((msg.get("Message-ID") or f"{subject}|{msg.get('Date')}", _text_of(msg)))
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    return found


def ingest(store: dict, messages: list) -> int:
    """Add parsed check-ins; a later check-in for the same date replaces an earlier one."""
    added = 0
    seen = set(store.setdefault("seen", []))
    for mid, body in messages:
        if mid in seen:
            continue
        store["seen"].append(mid)
        ci = parse_body(body)
        if not ci:
            continue
        d = ci.pop("date")
        ci["received"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        store["by_date"][d] = ci
        added += 1
    return added


# ------------------------------------------------------------------ check-ins -> labels

def _is_sick(ci: dict) -> bool:
    sy = set(ci.get("symptoms") or [])
    return ("fever" in sy) or (ci.get("feel") in ("rough", "sick") and bool(sy & REAL_SYMPTOMS)) \
        or (ci.get("cause") == "getting_sick" and bool(sy & REAL_SYMPTOMS))


def _covered(log: dict, start: str, end: str) -> bool:
    for e in log.get("episodes", []) + log.get("flags", []):
        if not (e["end"] < start or e["start"] > end):
            return True
    return False


def label_episode(ep: dict, store: dict, log: dict, today: date) -> dict | None:
    """Turn one finished flag episode + its check-ins into a label, or None if
    there's nothing to go on yet. Manual labels on overlapping dates win."""
    since = date.fromisoformat(ep["since"])
    end = date.fromisoformat(ep.get("closed") or ep["since"])
    finished = ep.get("closed") or (today - since).days >= 5
    if not finished:
        return None
    window = [(since + timedelta(days=k)).isoformat() for k in range(-1, (end - since).days + 4)]
    cis = {d: store["by_date"][d] for d in window if d in store.get("by_date", {})}
    if not cis or _covered(log, ep["since"], end.isoformat()):
        return None
    sick_days = sorted(d for d, c in cis.items() if _is_sick(c))
    gut = Counter(c["cause"] for c in cis.values() if c.get("cause"))
    if sick_days or (gut.get("getting_sick", 0) >= 2):
        start = min(ep["since"], sick_days[0]) if sick_days else ep["since"]
        stop = max(end.isoformat(), sick_days[-1]) if sick_days else end.isoformat()
        return {"kind": "illness", "start": start, "end": stop, "source": "checkin",
                "note": f"From {len(cis)} check-in(s); symptoms on {len(sick_days)} day(s)."}
    gut.pop("getting_sick", None)
    if gut:
        kind = CAUSE_TO_KIND[gut.most_common(1)[0][0]]
    else:
        ctx = Counter(x for c in cis.values() for x in c.get("context", []))
        kind = "training_fatigue" if ctx.get("training") else "work_stress" if ctx.get("stress") else "false_alarm"
    return {"kind": kind, "start": ep["since"], "end": end.isoformat(), "source": "checkin",
            "note": f"From {len(cis)} check-in(s), no illness symptoms reported."}


def missed_illnesses(store: dict, log: dict, episodes: list) -> list:
    """Self-started check-ins reporting illness on 2+ days within 3 days, with no
    flag and no label nearby = the watch MISSED one. Those are the most useful
    labels of all, so record them."""
    sick = sorted(d for d, c in store.get("by_date", {}).items() if _is_sick(c))
    out, i = [], 0
    while i < len(sick):
        j = i
        while j + 1 < len(sick) and (date.fromisoformat(sick[j + 1]) - date.fromisoformat(sick[j])).days <= 2:
            j += 1
        if j > i:
            start, end = sick[i], sick[j]
            near = any(not (ep.get("closed", ep["since"]) < start or ep["since"] > end) for ep in episodes)
            if not near and not _covered(log, start, end):
                out.append({"kind": "illness", "start": start, "end": end, "source": "checkin",
                            "note": "Reported in check-ins but not flagged — a miss the model should learn from."})
        i = j + 1
    return out


def apply_labels(store: dict, episodes: list, today: date) -> list:
    """Label finished episodes + misses, re-fit thresholds if anything changed.
    Returns the new label entries."""
    log = hs.load_log()
    new = []
    for ep in episodes:
        if ep.get("labelled"):
            continue
        lab = label_episode(ep, store, log, today)
        if lab:
            ep["labelled"] = lab["kind"]
            new.append(lab)
            (log["episodes"] if lab["kind"] == "illness" else log["flags"]).append({**lab, "logged": today.isoformat()})
    for lab in missed_illnesses(store, log, episodes):
        new.append(lab)
        log["episodes"].append({**lab, "logged": today.isoformat()})
    merged = absorb_precursors(log, episodes)
    if new or merged:
        hs.save_log(log)
        model = hs.calibrate(hs.load_series(), log, hs.load_model())
        hs.save_model(model)
    return new


PRECURSOR_DAYS = 7


def absorb_precursors(log: dict, episodes: list) -> int:
    """An early warning often FEELS like 'fighting something off' at the time
    (Dec 2-4 did, 5 days before the flu). If an illness follows within
    PRECURSOR_DAYS of a check-in-labelled non-illness flag, that flag was the
    illness starting: fold it into the illness so the model keeps learning to
    fire early. Manual labels are never touched."""
    changed = 0
    for ill in log.get("episodes", []):
        s = date.fromisoformat(ill["start"])
        for f in list(log.get("flags", [])):
            if f.get("source") != "checkin":
                continue
            fe = date.fromisoformat(f["end"])
            if fe < s and (s - fe).days <= PRECURSOR_DAYS or (f["start"] < ill["start"] <= f["end"]):
                log["flags"].remove(f)
                ill["note"] = (ill.get("note", "") + f" Includes the early warning from {f['start']}, "
                               f"labelled '{f['kind']}' at the time.").strip()
                ill["start"] = min(ill["start"], f["start"])
                for ep in episodes:
                    if ep.get("since") == f["start"]:
                        ep["labelled"] = "illness"
                changed += 1
    return changed


def checkin_url(day: str, flag: str | None, to: str | None) -> str:
    from urllib.parse import urlencode
    q = {"d": day}
    if flag:
        q["flag"] = flag
    if to:
        q["to"] = to
    return PAGE_URL + "?" + urlencode(q)


# ------------------------------------------------------------------ the page

PAGE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="robots" content="noindex">
<meta name="theme-color" content="#050505">
<title>Morning check-in</title>
<style>
  :root { color-scheme: dark; --line:#1f1f1f; --green:#22C55E; --muted:#8a8a8a; }
  * { box-sizing: border-box; -webkit-tap-highlight-color: transparent; }
  body { margin:0; background:#050505; color:#fff; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif; -webkit-font-smoothing:antialiased; }
  .wrap { max-width:520px; margin:0 auto; padding:22px 16px 140px; }
  .top { display:flex; align-items:center; gap:10px; }
  .badge { display:inline-flex; align-items:center; gap:6px; padding:5px 11px; border-radius:999px; border:1px solid rgba(34,197,94,.4); color:var(--green); font:bold 10px monospace; letter-spacing:.16em; text-transform:uppercase; }
  h1 { font-size:24px; margin:14px 0 4px; letter-spacing:-.02em; }
  .sub { color:var(--muted); font-size:14px; line-height:1.5; margin:0 0 6px; }
  .flag { display:none; margin:14px 0 4px; padding:12px 14px; border-radius:12px; background:#0d0d0d; border:1px solid var(--line); border-left:4px solid var(--fc,#f18a59); font-size:13.5px; line-height:1.5; color:#ddd; }
  .progress { height:4px; background:#151515; border-radius:4px; margin:18px 0 6px; overflow:hidden; }
  .progress i { display:block; height:100%; width:0; background:var(--green); transition:width .25s; }
  .q { background:#0b0b0b; border:1px solid var(--line); border-radius:16px; padding:16px; margin:14px 0; }
  .q h2 { display:flex; gap:10px; align-items:baseline; font-size:16px; margin:0 0 4px; }
  .q h2 .n { flex-shrink:0; width:22px; height:22px; border-radius:50%; background:#161616; color:#bbb; font:bold 11px monospace; display:inline-flex; align-items:center; justify-content:center; }
  .q.answered h2 .n { background:var(--green); color:#000; }
  .hint { color:#666; font-size:12px; margin:0 0 10px 32px; }
  .opts { display:flex; flex-wrap:wrap; gap:8px; margin-top:10px; }
  .feel .opts { display:grid; grid-template-columns:repeat(5,1fr); gap:6px; }
  .chip { appearance:none; border:1px solid #2a2a2a; background:#121212; color:#ddd; border-radius:12px; padding:11px 13px; font-size:14.5px; display:inline-flex; align-items:center; gap:8px; cursor:pointer; min-height:46px; transition:all .12s; }
  .feel .chip { flex-direction:column; gap:4px; padding:10px 2px; font-size:11.5px; text-align:center; }
  .feel .chip .e { font-size:28px; }
  .chip[aria-pressed="true"] { background:rgba(34,197,94,.14); border-color:var(--green); color:#fff; }
  .chip:active { transform:scale(.97); }
  textarea, input[type=email] { width:100%; margin-top:10px; background:#0f0f0f; border:1px solid #2a2a2a; color:#eee; border-radius:12px; padding:12px; font-family:inherit; font-size:15px; line-height:1.4; }
  .private { color:#666; font-size:12px; margin-top:6px; }
  .bar { position:fixed; left:0; right:0; bottom:0; padding:12px 16px calc(12px + env(safe-area-inset-bottom)); background:linear-gradient(transparent, #050505 30%); }
  .bar .in { max-width:520px; margin:0 auto; }
  .send { width:100%; border:none; border-radius:14px; padding:17px; background:var(--green); color:#000; font:800 14px monospace; letter-spacing:.12em; text-transform:uppercase; cursor:pointer; }
  .send:disabled { background:#1d1d1d; color:#555; }
  .need { text-align:center; color:#666; font-size:12px; margin-top:7px; }
  .done { display:none; text-align:center; padding:40px 10px; }
  .done .big { font-size:56px; }
  .done h2 { margin:10px 0 6px; }
  .done p { color:#aaa; line-height:1.55; font-size:14.5px; }
  .copy { margin-top:14px; background:#111; border:1px solid #2a2a2a; color:#ddd; border-radius:10px; padding:10px 14px; font:12px monospace; cursor:pointer; }
  pre { text-align:left; white-space:pre-wrap; background:#0b0b0b; border:1px solid var(--line); border-radius:10px; padding:12px; font-size:12px; color:#bbb; }
</style>
</head>
<body>
<div class="wrap" id="form">
  <div class="top"><span class="badge">__ICON__ Illness watch</span></div>
  <h1>Morning check-in</h1>
  <p class="sub" id="when">30 seconds · 5 taps · teaches your illness watch</p>
  <div class="flag" id="flag"></div>
  <div class="progress"><i id="prog"></i></div>
__QUESTIONS__
  <div class="q" id="q-note">
    <h2><span class="n">+</span>Anything else? <span style="color:#666;font-weight:normal;font-size:13px;">(optional)</span></h2>
    <textarea id="note" rows="2" placeholder="e.g. daughter had a cold, long-haul flight…"></textarea>
    <div class="private">Stays in your email only — never saved to the repo.</div>
  </div>
  <div class="q" id="q-to" style="display:none">
    <h2><span class="n">@</span>Your Gmail (one-time)</h2>
    <input type="email" id="to" placeholder="the Gmail the report comes from" autocomplete="email">
    <div class="private">Remembered on this phone only. Open the check-in from a report email and this fills itself in.</div>
  </div>
</div>
<div class="done" id="done">
  <div class="big">📨</div>
  <h2>Almost done — hit Send</h2>
  <p>Your mail app should be open with the answers filled in. Tap <b>Send</b> and tomorrow morning's check picks it up.</p>
  <p style="font-size:13px;color:#777">Nothing opened? Copy this and email it to yourself with the subject shown.</p>
  <pre id="preview"></pre>
  <button class="copy" id="copy">Copy text</button>
</div>
<div class="bar" id="bar"><div class="in">
  <button class="send" id="send" disabled>Send check-in</button>
  <div class="need" id="need">Answer “How do you feel” and “Your gut call” to send</div>
</div></div>
<script>
const Q = __QUESTIONS_JSON__;
const LEVELS = { WATCH:["#fbb315","Watch"], AMBER:["#f18a59","Early warning"], RED:["#dc3c3d","Strong signal"] };
const p = new URLSearchParams(location.search);
const today = new Date(); today.setMinutes(today.getMinutes() - today.getTimezoneOffset());
const day = /^\d{4}-\d{2}-\d{2}$/.test(p.get('d') || '') ? p.get('d') : today.toISOString().slice(0, 10);
const flag = (p.get('flag') || '').toUpperCase();
let to = p.get('to') || '';
try { if (to) localStorage.setItem('iw_to', to); else to = localStorage.getItem('iw_to') || ''; } catch (e) {}
if (!to) document.getElementById('q-to').style.display = 'block';
document.getElementById('when').textContent = new Date(day + 'T12:00:00').toLocaleDateString(undefined, {weekday:'long', month:'short', day:'numeric'}) + ' · 30 seconds · 5 taps';
if (LEVELS[flag]) {
  const f = document.getElementById('flag');
  f.style.display = 'block'; f.style.setProperty('--fc', LEVELS[flag][0]);
  f.innerHTML = '<b style="color:' + LEVELS[flag][0] + '">' + LEVELS[flag][1] + '</b> — your HRV / resting HR moved away from your normal. Your answers tell the model whether that meant illness.';
}
const ans = {};
document.querySelectorAll('.chip').forEach(btn => btn.addEventListener('click', () => {
  const q = btn.closest('.q'), id = q.dataset.q, multi = q.dataset.multi === '1', v = btn.dataset.v;
  const excl = (v === 'none' || v === 'nothing');
  if (!multi) {
    q.querySelectorAll('.chip').forEach(c => c.setAttribute('aria-pressed', c === btn ? 'true' : 'false'));
    ans[id] = [v];
  } else {
    const on = btn.getAttribute('aria-pressed') !== 'true';
    btn.setAttribute('aria-pressed', on);
    if (on && excl) q.querySelectorAll('.chip').forEach(c => { if (c !== btn) c.setAttribute('aria-pressed', 'false'); });
    if (on && !excl) q.querySelectorAll('.chip[data-v="none"],.chip[data-v="nothing"]').forEach(c => c.setAttribute('aria-pressed', 'false'));
    ans[id] = [...q.querySelectorAll('.chip[aria-pressed="true"]')].map(c => c.dataset.v);
  }
  q.classList.toggle('answered', (ans[id] || []).length > 0);
  if (!multi) { const next = q.nextElementSibling; if (next && next.classList.contains('q')) setTimeout(() => next.scrollIntoView({behavior:'smooth', block:'center'}), 180); }
  refresh();
}));
function refresh() {
  const answered = Q.filter(q => (ans[q.id] || []).length).length;
  document.getElementById('prog').style.width = (answered / Q.length * 100) + '%';
  const ok = (ans.feel || []).length && (ans.cause || []).length;
  document.getElementById('send').disabled = !ok;
  document.getElementById('need').style.visibility = ok ? 'hidden' : 'visible';
}
function body() {
  const lines = ['date: ' + day];
  if (flag) lines.push('flag: ' + flag);
  Q.forEach(q => {
    const v = ans[q.id] || [];
    if (!v.length) return;
    const names = v.map(x => (q.options.find(o => o[0] === x) || [x, '', x])[2]);
    lines.push(q.id + ': ' + v.join(', ') + ' (' + names.join(', ') + ')');
  });
  const note = document.getElementById('note').value.trim();
  if (note) lines.push('note: ' + note.replace(/\n/g, ' '));
  lines.push('', '— sent from the illness-watch check-in. Only the coded answers are stored.');
  return lines.join('\n');
}
document.getElementById('send').addEventListener('click', () => {
  const t = (to || document.getElementById('to').value || '').trim();
  if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(t)) { document.getElementById('q-to').style.display = 'block'; document.getElementById('to').focus(); return; }
  try { localStorage.setItem('iw_to', t); } catch (e) {}
  const subject = '[illness-watch check-in] ' + day;
  const b = body();
  document.getElementById('preview').textContent = 'To: ' + t + '\nSubject: ' + subject + '\n\n' + b;
  document.getElementById('form').style.display = 'none';
  document.getElementById('bar').style.display = 'none';
  document.getElementById('done').style.display = 'block';
  window.scrollTo(0, 0);
  location.href = 'mailto:' + encodeURIComponent(t) + '?subject=' + encodeURIComponent(subject) + '&body=' + encodeURIComponent(b);
});
document.getElementById('copy').addEventListener('click', e => {
  navigator.clipboard && navigator.clipboard.writeText(document.getElementById('preview').textContent).then(() => e.target.textContent = 'Copied ✓');
});
refresh();
</script>
</body>
</html>
"""


def render_page() -> str:
    import html as _h
    import ui_assets as ui
    blocks = []
    for i, q in enumerate(QUESTIONS, 1):
        chips = "".join(
            f'<button class="chip" type="button" data-v="{v}" aria-pressed="false"><span class="e">{e}</span><span>{_h.escape(lbl)}</span></button>'
            for v, e, lbl in q["options"])
        hint = f'<div class="hint">{_h.escape(q["hint"])}</div>' if q.get("hint") else ""
        blocks.append(f'  <div class="q {q["id"]}" data-q="{q["id"]}" data-multi="{1 if q["multi"] else 0}">'
                      f'<h2><span class="n">{i}</span>{_h.escape(q["title"])}</h2>{hint}<div class="opts">{chips}</div></div>')
    qjson = json.dumps([{"id": q["id"], "options": [list(o) for o in q["options"]]} for q in QUESTIONS], ensure_ascii=False)
    return (PAGE_TEMPLATE.replace("__QUESTIONS__", "\n".join(blocks))
            .replace("__QUESTIONS_JSON__", qjson)
            .replace("__ICON__", ui.icon("shield-check", 12, "#22C55E")))


def write_page(path: str = "checkin.html") -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(render_page())


if __name__ == "__main__":
    write_page()
    print("wrote checkin.html")
