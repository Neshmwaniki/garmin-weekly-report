# Garmin Weekly Report → Email

Pulls 7 days of Garmin Connect data every Sunday at 4:30pm Nairobi time (EAT) and emails it to you as a markdown summary + CSV attachments. Forward the markdown to Claude and ask for a Whoop-style report on what you did well and where to improve.

## What's included in the email

- **weekly_summary.md** — weekly averages + daily breakdown table + activities table
- **daily_metrics.csv** — raw daily numbers (sleep stages, HRV, RHR, stress, Body Battery, steps, intensity minutes, training readiness)
- **activities.csv** — every recorded workout/run with distance, duration, HR

## One-time setup

### 1. Create the repo
1. Make a **private** GitHub repo (e.g. `garmin-weekly-report`).
2. Push these files to it: `garmin_weekly_report.py`, `requirements.txt`, `.github/workflows/weekly-report.yml`.

### 2. Generate a Gmail App Password
You can't use your real Gmail password — Google blocks that. You need a 16-character app password.

1. Go to https://myaccount.google.com/security
2. Make sure **2-Step Verification** is ON (required to create app passwords).
3. Go to https://myaccount.google.com/apppasswords
4. Create a new app password named "Garmin Report". Copy the 16 characters (no spaces).

### 3. Add GitHub Actions secrets
In your repo: **Settings → Secrets and variables → Actions → New repository secret**. Add these five:

| Secret name | Value |
|---|---|
| `GARMIN_EMAIL` | your Garmin Connect login email |
| `GARMIN_PASSWORD` | your Garmin Connect password |
| `GMAIL_USER` | the Gmail address that sends the report |
| `GMAIL_APP_PASSWORD` | the 16-char app password from step 2 |
| `RECIPIENT_EMAIL` | where to send the report (can equal `GMAIL_USER`) |

### 4. Test it
- Go to **Actions** tab → **Garmin Weekly Report** → **Run workflow**. This triggers it manually so you don't have to wait until Sunday.
- Check your inbox in ~1–2 minutes. Also check the Actions log if anything fails.

After that, it runs automatically every Sunday afternoon (see "On-time delivery" below for exact-time delivery).

## On-time delivery (optional, recommended)

GitHub's own scheduler is best-effort: in Oct–Dec 2026 this workflow's Sunday
trigger fired anywhere from 2h to 14h late, even though the job itself takes
about a minute. The workflow now has three off-the-hour backup slots and the
script skips a week it has already sent, so a late slot can't double-send or
shift the week. For delivery at 16:30 sharp, have an external scheduler press
the "Run workflow" button for you (manual/API runs start within seconds):

1. GitHub → Settings → Developer settings → Fine-grained tokens → new token,
   repository access **only** `garmin-weekly-report`, permission
   **Actions: Read and write**. Copy it.
2. At https://cron-job.org (free) create a job:
   - URL: `https://api.github.com/repos/Neshmwaniki/garmin-weekly-report/actions/workflows/weekly-report.yml/dispatches`
   - Method: `POST`, schedule: Sundays 16:30, time zone Africa/Nairobi
   - Headers: `Authorization: Bearer <token>`, `Accept: application/vnd.github+json`
   - Body: `{"ref":"main"}`
3. Use "Test run" once and check the Actions tab.

The cron slots stay in place as a safety net if the external call ever fails.

## Illness watch (daily) and how it learns

`daily_check.py` runs every morning (~08:30 EAT, backup 11:47). It scores last
night's HRV, resting HR, breathing rate and sleeping HR against **your own**
previous four weeks (`health_signals.py`) and is **silent unless** the score
reaches *Early warning* or *Strong signal*. It sends one email when a flag
opens, one if it escalates, a reminder after 3 days, and an "all clear" after
3 normal mornings in a row. It also refreshes `data/latest_signal.json`, which
the dashboard's Illness Watch tab reads live.

**Teach it from your phone (main way).** Every flag email has a big
**Check in** button that opens `checkin.html`: five tap questions (how you
feel, symptoms, last night's sleep, the last 48h, your gut call), then **Send**
opens your mail app with the answers filled in, addressed to your own Gmail.
You get the prompt on the flag morning and the next two mornings. The daily
check reads those emails over IMAP (same Gmail app password) and, once a flag
has settled, turns your answers into a label: any real symptoms → illness;
otherwise your gut call. If an illness turns up within 7 days of a flag you'd
called "fighting something off", that flag is folded into the illness, because
it was the early warning. Check in on a rough morning even without a flag —
illnesses the watch missed are captured too. Bookmark
`https://neshmwaniki.github.io/garmin-weekly-report/checkin.html` on your
phone's home screen. Only coded answers are stored (`data/checkins.json`); the
free-text note stays in your inbox.

Manual alternative: **Actions → Log health event → Run workflow** (works from the GitHub
mobile app). Pick what it was (`illness`, `fought_off`, `training_fatigue`,
`work_stress`, `poor_sleep`, `false_alarm`) and the dates. The thresholds re-fit
immediately: the early-warning line is placed halfway between your weakest
real illness warning and the strongest day you said wasn't illness. Labels live
in `data/health_log.json`, the fitted model in `data/signal_model.json`.

Backtest locally: `python health_signals.py backtest 2026-08-01 2026-12-15`.
Tests: `python tests/test_health_signals.py` and `python tests/test_checkins.py`.

It is pattern detection on your own data, not a diagnosis.

## Re-sending or backfilling a week

Actions → Garmin Weekly Report → Run workflow: tick **force** to re-send the
current week, or fill **week_end** with a Sunday (YYYY-MM-DD) to report that
specific Mon–Sun week.

## Using the report with Claude

When the email arrives, open the markdown attachment, paste it into a new Claude chat, and say:

> Here's my weekly Garmin data. Give me a Whoop-style summary: what I did well this week, and the main areas to improve including how. Be specific and direct.

## Notes & limits

- **Garmin login is fragile.** Garmin occasionally blocks programmatic logins. If you get auth errors, log into Garmin Connect in a browser once to clear any captcha, then re-run.
- **MFA on Garmin** will break this. If you have it enabled, the `garminconnect` library supports it but needs a different login flow — let me know and I'll adjust.
- **Schedule timing isn't perfectly precise.** GitHub Actions cron can run a few minutes late under load. If exact-to-the-minute matters, run on a personal server with cron instead.
- **Data freshness** depends on when your watch last synced. Make sure the Garmin app on your phone has synced before the report runs.
