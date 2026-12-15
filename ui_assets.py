"""
Visual assets for the dashboard: an icon set, a personalised hero illustration,
ring gauges and the Illness Watch day strip. Pure SVG/HTML strings so the page
stays self-contained (no CDN, works on GitHub Pages and offline).

Icons: Lucide v1.92.0 (https://lucide.dev), ISC licence — paths vendored below.
"""

import html
import math

ICONS = {
 "activity": "<path d=\"M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2\" />",
 "battery-charging": "<path d=\"m11 7-3 5h4l-3 5\" /> <path d=\"M14.856 6H16a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.935\" /> <path d=\"M22 14v-4\" /> <path d=\"M5.14 18H4a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h2.936\" />",
 "bed": "<path d=\"M2 4v16\" /> <path d=\"M2 8h18a2 2 0 0 1 2 2v10\" /> <path d=\"M2 17h20\" /> <path d=\"M6 8v9\" />",
 "bike": "<path d=\"M12 17.5v-2.672a2 2 0 0 0-.586-1.414l-2.006-2.006a.5.5 0 0 1 .053-.754l3.116-2.337a.5.5 0 0 1 .716.123l1.113 1.67a2 2 0 0 0 1.664.89H17\" /> <circle cx=\"16\" cy=\"5\" r=\"1\" fill=\"currentColor\" /> <circle cx=\"18.5\" cy=\"17.5\" r=\"3.5\" /> <circle cx=\"5.5\" cy=\"17.5\" r=\"3.5\" />",
 "brain": "<path d=\"M12 18V5\" /> <path d=\"M15 13a4.17 4.17 0 0 1-3-4 4.17 4.17 0 0 1-3 4\" /> <path d=\"M17.707 6.294A3 3 0 1 0 12 5a3 3 0 1 0-5.707 1.294\" /> <path d=\"M17.996 5.125a4 4 0 0 1 2.526 5.77\" /> <path d=\"M18 18a4 4 0 0 0 2-7.465\" /> <path d=\"M19.967 17.482a4 4 0 1 1-7.967.517 4 4 0 1 1-7.967-.517\" /> <path d=\"M6 18a4 4 0 0 1-2-7.465\" /> <path d=\"M6.004 5.125a4 4 0 0 0-2.526 5.77\" />",
 "calendar-clock": "<path d=\"M16 2v3\" /> <path d=\"M17 15.5v1.7l1 .625\" /> <path d=\"M21 8.936V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h3.935\" /> <path d=\"M3 9h9.873\" /> <path d=\"M8 2v3\" /> <circle cx=\"17\" cy=\"17\" r=\"5\" />",
 "calendar-days": "<path d=\"M8 2v3\" /> <path d=\"M16 2v3\" /> <rect x=\"3\" y=\"3\" width=\"18\" height=\"18\" rx=\"2\" /> <path d=\"M3 9h18\" /> <path d=\"M8 13h.01\" /> <path d=\"M12 13h.01\" /> <path d=\"M16 13h.01\" /> <path d=\"M8 17h.01\" /> <path d=\"M12 17h.01\" /> <path d=\"M16 17h.01\" />",
 "chevron-down": "<path d=\"m6 9 6 6 6-6\" />",
 "circle-dashed": "<path d=\"M10.1 2.182a10 10 0 0 1 3.8 0\" /> <path d=\"M13.9 21.818a10 10 0 0 1-3.8 0\" /> <path d=\"M17.609 3.721a10 10 0 0 1 2.69 2.7\" /> <path d=\"M2.182 13.9a10 10 0 0 1 0-3.8\" /> <path d=\"M20.279 17.609a10 10 0 0 1-2.7 2.69\" /> <path d=\"M21.818 10.1a10 10 0 0 1 0 3.8\" /> <path d=\"M3.721 6.391a10 10 0 0 1 2.7-2.69\" /> <path d=\"M6.391 20.279a10 10 0 0 1-2.69-2.7\" />",
 "clock": "<circle cx=\"12\" cy=\"12\" r=\"10\" /> <path d=\"M12 6v6l4 2\" />",
 "download": "<path d=\"M12 15V3\" /> <path d=\"M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4\" /> <path d=\"m7 10 5 5 5-5\" />",
 "dumbbell": "<path d=\"M17.596 12.768a2 2 0 1 0 2.829-2.829l-1.768-1.767a2 2 0 0 0 2.828-2.829l-2.828-2.828a2 2 0 0 0-2.829 2.828l-1.767-1.768a2 2 0 1 0-2.829 2.829z\" /> <path d=\"m2.5 21.5 1.4-1.4\" /> <path d=\"m20.1 3.9 1.4-1.4\" /> <path d=\"M5.343 21.485a2 2 0 1 0 2.829-2.828l1.767 1.768a2 2 0 1 0 2.829-2.829l-6.364-6.364a2 2 0 1 0-2.829 2.829l1.768 1.767a2 2 0 0 0-2.828 2.829z\" /> <path d=\"m9.6 14.4 4.8-4.8\" />",
 "eye": "<path d=\"M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0\" /> <circle cx=\"12\" cy=\"12\" r=\"3\" />",
 "flame": "<path d=\"M12 3q1 4 4 6.5t3 5.5a1 1 0 0 1-14 0 5 5 0 0 1 1-3 1 1 0 0 0 5 0c0-2-1.5-3-1.5-5q0-2 2.5-4\" />",
 "footprints": "<path d=\"M4 16v-2.38C4 11.5 2.97 10.5 3 8c.03-2.72 1.49-6 4.5-6C9.37 2 10 3.8 10 5.5c0 3.11-2 5.66-2 8.68V16a2 2 0 1 1-4 0\" /> <path d=\"M20 20v-2.38c0-2.12 1.03-3.12 1-5.62-.03-2.72-1.49-6-4.5-6C14.63 6 14 7.8 14 9.5c0 3.11 2 5.66 2 8.68V20a2 2 0 1 0 4 0\" /> <path d=\"M16 17h4\" /> <path d=\"M4 13h4\" />",
 "gauge": "<path d=\"m12 14 4-4\" /> <path d=\"M3.34 19a10 10 0 1 1 17.32 0\" />",
 "heart": "<path d=\"M2 9.5a5.5 5.5 0 0 1 9.591-3.676.56.56 0 0 0 .818 0A5.49 5.49 0 0 1 22 9.5c0 2.29-1.5 4-3 5.5l-5.492 5.313a2 2 0 0 1-3 .019L5 15c-1.5-1.5-3-3.2-3-5.5\" />",
 "heart-pulse": "<path d=\"M2 9.5a5.5 5.5 0 0 1 9.591-3.676.56.56 0 0 0 .818 0A5.49 5.49 0 0 1 22 9.5c0 2.29-1.5 4-3 5.5l-5.492 5.313a2 2 0 0 1-3 .019L5 15c-1.5-1.5-3-3.2-3-5.5\" /> <path d=\"M3.22 13H9.5l.5-1 2 4.5 2-7 1.5 3.5h5.27\" />",
 "line-chart": "<path d=\"M3 3v16a2 2 0 0 0 2 2h16\" /> <path d=\"m19 9-5 5-4-4-3 3\" />",
 "moon": "<path d=\"M20.985 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401\" />",
 "mountain": "<path d=\"M9.895 2.553a1 1 0 0 0-1.777-.021l-.061.135-6 17A1 1 0 0 0 3 21h18a1 1 0 0 0 .942-1.336l-5-14a1 1 0 0 0-1.717-.296l-1.208 1.993a1 1 0 0 1-1.752-.067z\" />",
 "person-standing": "<path d=\"M12 8v6\" /> <path d=\"m16 21-.59-1.27A32.6 32.6 0 0 0 12 14a32.6 32.6 0 0 0-3.41 5.73L8 21\" /> <path d=\"M5 6s3.5 2 7 2 7-2 7-2\" /> <circle cx=\"12\" cy=\"4\" r=\"1\" fill=\"currentColor\" />",
 "shield-alert": "<path d=\"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z\" /> <path d=\"M12 8v4\" /> <path d=\"M12 16h.01\" />",
 "shield-check": "<path d=\"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z\" /> <path d=\"m9 12 2 2 4-4\" />",
 "sparkles": "<path d=\"M11.017 2.814a1 1 0 0 1 1.966 0l1.051 5.558a2 2 0 0 0 1.594 1.594l5.558 1.051a1 1 0 0 1 0 1.966l-5.558 1.051a2 2 0 0 0-1.594 1.594l-1.051 5.558a1 1 0 0 1-1.966 0l-1.051-5.558a2 2 0 0 0-1.594-1.594l-5.558-1.051a1 1 0 0 1 0-1.966l5.558-1.051a2 2 0 0 0 1.594-1.594z\" /> <path d=\"M20 2v4\" /> <path d=\"M22 4h-4\" /> <circle cx=\"4\" cy=\"20\" r=\"2\" />",
 "sun": "<circle cx=\"12\" cy=\"12\" r=\"4\" /> <path d=\"M12 2v2\" /> <path d=\"M12 20v2\" /> <path d=\"m4.93 4.93 1.41 1.41\" /> <path d=\"m17.66 17.66 1.41 1.41\" /> <path d=\"M2 12h2\" /> <path d=\"M20 12h2\" /> <path d=\"m6.34 17.66-1.41 1.41\" /> <path d=\"m19.07 4.93-1.41 1.41\" />",
 "target": "<circle cx=\"12\" cy=\"12\" r=\"10\" /> <circle cx=\"12\" cy=\"12\" r=\"6\" /> <circle cx=\"12\" cy=\"12\" r=\"2\" />",
 "thermometer": "<path d=\"M14 4v10.54a4 4 0 1 1-4 0V4a2 2 0 0 1 4 0\" />",
 "timer": "<line x1=\"10\" x2=\"14\" y1=\"2\" y2=\"2\" /> <line x1=\"12\" x2=\"15\" y1=\"14\" y2=\"11\" /> <circle cx=\"12\" cy=\"14\" r=\"8\" />",
 "trending-down": "<path d=\"M16 17h6v-6\" /> <path d=\"m22 17-8.5-8.5-5 5L2 7\" />",
 "trending-up": "<path d=\"M16 7h6v6\" /> <path d=\"m22 7-8.5 8.5-5-5L2 17\" />",
 "triangle-alert": "<path d=\"m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3\" /> <path d=\"M12 9v4\" /> <path d=\"M12 17h.01\" />",
 "watch": "<path d=\"M12 10v2.2l1.6 1\" /> <path d=\"m16.13 7.66-.81-4.05a2 2 0 0 0-2-1.61h-2.68a2 2 0 0 0-2 1.61l-.78 4.05\" /> <path d=\"m7.88 16.36.8 4a2 2 0 0 0 2 1.61h2.72a2 2 0 0 0 2-1.61l.81-4.05\" /> <circle cx=\"12\" cy=\"12\" r=\"6\" />",
 "waves": "<path d=\"M2 12q2.5 2 5 0t5 0 5 0 5 0\" /> <path d=\"M2 19q2.5 2 5 0t5 0 5 0 5 0\" /> <path d=\"M2 5q2.5 2 5 0t5 0 5 0 5 0\" />",
 "wind": "<path d=\"M12.8 19.6A2 2 0 1 0 14 16H2\" /> <path d=\"M17.5 8a2.5 2.5 0 1 1 2 4H2\" /> <path d=\"M9.8 4.4A2 2 0 1 1 11 8H2\" />",
 "zap": "<path d=\"M15.914 4a1.5 1.5 0 0 0-2.474-1.561l-9 9A1.5 1.5 0 0 0 5.5 14h4.002a.5.5 0 0 1 .471.666L8.086 20a1.5 1.5 0 0 0 2.475 1.56l9-9A1.5 1.5 0 0 0 18.5 10h-3.997a.5.5 0 0 1-.472-.667z\" />"
}


def icon(name: str, size: int = 16, color: str = "currentColor", cls: str = "ico", stroke: float = 2) -> str:
    inner = ICONS.get(name) or ICONS["activity"]
    return (f'<svg class="{cls}" xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 24 24" '
            f'fill="none" stroke="{color}" stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{inner}</svg>')


ACTIVITY_ICONS = {
    "running": "footprints", "treadmill_running": "footprints", "trail_running": "mountain",
    "track_running": "timer", "street_running": "footprints", "virtual_run": "footprints",
    "cycling": "bike", "indoor_cycling": "bike", "road_biking": "bike", "mountain_biking": "bike",
    "strength_training": "dumbbell", "walking": "person-standing", "hiking": "mountain",
    "lap_swimming": "waves", "open_water_swimming": "waves", "hiit": "zap", "cardio": "zap",
    "indoor_cardio": "zap", "yoga": "wind", "breathwork": "wind",
}


def activity_icon(type_key: str, size: int = 18, color: str = "#22C55E") -> str:
    return icon(ACTIVITY_ICONS.get((type_key or "").lower(), "activity"), size, color)


def ring(value, maximum, color: str, label: str, unit: str = "", icon_name: str = "activity",
         sub: str = "", size: int = 132) -> str:
    """A single ring gauge (stat tile with a progress arc). value/maximum
    clamps to 0..1; None shows an empty ring."""
    r, sw = 52, 9
    c = 2 * math.pi * r
    frac = 0 if value is None or not maximum else max(0.0, min(1.0, float(value) / float(maximum)))
    dash = f"{c * frac:.1f} {c:.1f}"
    shown = "—" if value is None else (f"{value:.0f}" if isinstance(value, (int, float)) else html.escape(str(value)))
    return f"""<div class="ring">
  <svg viewBox="0 0 120 120" width="{size}" height="{size}" role="img" aria-label="{html.escape(label)} {shown}{unit}">
    <circle cx="60" cy="60" r="{r}" fill="none" stroke="#1C1C1C" stroke-width="{sw}"/>
    <circle cx="60" cy="60" r="{r}" fill="none" stroke="{color}" stroke-width="{sw}" stroke-linecap="round"
            stroke-dasharray="{dash}" transform="rotate(-90 60 60)" class="ring-arc"/>
    <foreignObject x="0" y="0" width="120" height="120">
      <div xmlns="http://www.w3.org/1999/xhtml" class="ring-in">
        <span class="ring-ico" style="color:{color}">{icon(icon_name, 15, color)}</span>
        <span class="ring-val">{shown}<small>{unit}</small></span>
      </div>
    </foreignObject>
  </svg>
  <div class="ring-label">{html.escape(label)}</div>
  <div class="ring-sub">{sub}</div>
</div>"""


def _smooth_path(points):
    """Catmull-Rom → cubic Bézier through points [(x,y),…]."""
    if len(points) < 2:
        return ""
    d = f"M{points[0][0]:.1f},{points[0][1]:.1f}"
    for i in range(len(points) - 1):
        p0 = points[i - 1] if i else points[i]
        p1, p2 = points[i], points[i + 1]
        p3 = points[i + 2] if i + 2 < len(points) else p2
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, p1[1] + (p2[1] - p0[1]) / 6)
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, p2[1] - (p3[1] - p1[1]) / 6)
        d += f" C{c1[0]:.1f},{c1[1]:.1f} {c2[0]:.1f},{c2[1]:.1f} {p2[0]:.1f},{p2[1]:.1f}"
    return d


def hero_svg(hrv_values: list, level_color: str, caption: str) -> str:
    """Original illustration: a night-to-dawn ridge line whose front range is
    drawn from your last 28 nights of HRV, with a trail to "this week". Purely
    decorative — the real numbers live in the cards and charts."""
    W, H = 760, 220
    vals = [v for v in hrv_values if isinstance(v, (int, float))] or [80, 82, 81, 84]
    lo, hi = min(vals), max(vals)
    span = max(hi - lo, 8)
    pts = []
    n = len(hrv_values)
    last_known = vals[0]
    for i, v in enumerate(hrv_values):
        v = v if isinstance(v, (int, float)) else last_known
        last_known = v
        x = i * W / max(n - 1, 1)
        y = 168 - (v - lo) / span * 70
        pts.append((x, y))
    front = _smooth_path(pts)
    back = _smooth_path([(x, y - 42 + 10 * math.sin(i * 0.9)) for i, (x, y) in enumerate(pts[::3] + [pts[-1]])])
    far = _smooth_path([(x, 92 + 14 * math.sin(i * 0.55 + 1.3)) for i, x in enumerate(range(0, W + 60, 60))])
    stars = "".join(f'<circle cx="{(i * 97) % W}" cy="{12 + (i * 53) % 80}" r="{0.6 + (i % 3) * 0.4}" fill="#fff" opacity="{0.25 + (i % 4) * 0.12}"/>' for i in range(34))
    end = pts[-1]
    trail = " ".join(f"{x:.1f},{y - 3:.1f}" for x, y in pts[-8:])
    return f"""<svg class="hero-art" viewBox="0 0 {W} {H}" preserveAspectRatio="xMidYMax slice" role="img" aria-label="Illustration: a ridge line drawn from your recent nightly HRV">
  <defs>
    <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#07101f"/><stop offset=".65" stop-color="#0b1a2e"/><stop offset="1" stop-color="#132a3a"/>
    </linearGradient>
    <radialGradient id="sun" cx=".5" cy=".5" r=".5">
      <stop offset="0" stop-color="{level_color}" stop-opacity=".95"/><stop offset=".45" stop-color="{level_color}" stop-opacity=".35"/>
      <stop offset="1" stop-color="{level_color}" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="rFront" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#14532d"/><stop offset="1" stop-color="#050505"/></linearGradient>
    <linearGradient id="rBack" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#1e3a5f"/><stop offset="1" stop-color="#07101f"/></linearGradient>
  </defs>
  <rect width="{W}" height="{H}" fill="url(#sky)"/>
  {stars}
  <circle cx="{W * 0.78:.0f}" cy="86" r="70" fill="url(#sun)" class="hero-sun"/>
  <circle cx="{W * 0.78:.0f}" cy="86" r="17" fill="{level_color}" opacity=".9"/>
  <path d="{far} L{W + 60},{H} L0,{H} Z" fill="#0f2236" opacity=".9"/>
  <path d="{back} L{W},{H} L0,{H} Z" fill="url(#rBack)" opacity=".95"/>
  <path d="{front} L{W},{H} L0,{H} Z" fill="url(#rFront)"/>
  <path d="{front}" fill="none" stroke="#22C55E" stroke-width="2" opacity=".9"/>
  <polyline points="{trail}" fill="none" stroke="#fff" stroke-width="1.5" stroke-dasharray="2 5" opacity=".6"/>
  <circle cx="{end[0] - 6:.1f}" cy="{end[1] - 3:.1f}" r="5" fill="#fff"/><circle cx="{end[0] - 6:.1f}" cy="{end[1] - 3:.1f}" r="11" fill="none" stroke="#fff" opacity=".35" class="hero-pulse"/>
</svg>
<div class="hero-cap">{html.escape(caption)}</div>"""


def risk_strip(strip: list, levels: dict) -> str:
    """28 squares, one per night, coloured by level. Each square carries an
    accessible title + data attrs for the hover tooltip; the legend pairs
    every colour with its label so colour never carries meaning alone."""
    cells = []
    for s in strip:
        lv = levels.get(s["level"], levels["NODATA"])
        score = "—" if s.get("score") is None else f'{s["score"]:.1f}'
        d = s["date"]
        note = html.escape(s.get("note") or "")
        dot = '<span class="ci-dot"></span>' if note else ""
        cells.append(f'<button class="strip-cell" style="background:{lv["color"]}" data-date="{d}" data-level="{lv["label"]}" '
                     f'data-score="{score}" data-note="{note}" aria-label="{d}: {lv["label"]}, score {score}{(", you said: " + note) if note else ""}">{dot}</button>')
    return '<div class="strip">' + "".join(cells) + "</div>"
