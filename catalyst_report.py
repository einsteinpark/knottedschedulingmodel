"""
Year-in-review report: sales month to month, and what moved them.

    python catalyst_report.py            -> reports/knotted_sales_catalysts.html

Print the HTML to PDF with any Chromium browser (Letter, no margins, background
graphics on); see the command at the bottom of this file.

Numbers are computed from the sales history on every run. The list of catalysts
and the one-line read on each lives in data/catalysts.csv:
    date, type (opening | launch | social | day), label,
    offset (days after `date` the "after" week starts: 0 launch, 1 post),
    pin (1 = numbered on the chart), read (free text)

Measures
  week catalysts (launch, social): net sales in the 7 days after, against the
      7 days before; and the same 7-day figure 4 and 8 weeks later.
  single days: the day against the median of the same weekday in the three
      weeks either side.
"""
from __future__ import annotations

import csv
import statistics as st
from datetime import date, timedelta
from html import escape
from pathlib import Path
from typing import Dict, List, Optional

import demand_model
import social_watch

ROOT = Path(__file__).parent
DATA = ROOT / "data"
OUT = ROOT / "reports" / "knotted_sales_catalysts.html"

PINE, TERRA, INK, SOFT, HINT, RULE = "#2F4B3C", "#BF3A2B", "#16221B", "#57524C", "#69635D", "#E6D3CC"
TYPE_LABEL = {"opening": "Opening", "launch": "Menu launch", "social": "Social post", "day": "Single day"}


def _k(v: float) -> str:
    if v >= 100_000 or abs(v / 1000 - round(v / 1000)) < 0.05:
        return f"${v / 1000:.0f}k"
    return f"${v / 1000:.1f}k"


def _pct(x: Optional[float]) -> str:
    if x is None:
        return "n/a"
    return "0%" if round(x) == 0 else f"{x:+.0f}%"


def _d(d: date) -> str:
    return f"{d:%b} {d.day}" + (f", {d.year}" if d.year == 2025 else "")


def load_catalysts() -> List[dict]:
    out = []
    with (DATA / "catalysts.csv").open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            out.append({"date": date.fromisoformat(r["date"]), "type": r["type"].strip(),
                        "label": r["label"].strip(), "offset": int(r["offset"] or 0),
                        "pin": r["pin"].strip() == "1", "read": (r.get("read") or "").strip()})
    return out


def _win(s: Dict[date, float], d0: date):
    v = [s.get(d0 + timedelta(days=i), 0) for i in range(7)]
    return sum(v), sum(1 for x in v if x > 0)


def measure(s: Dict[date, float], c: dict) -> dict:
    d = c["date"]
    if c["type"] == "day":
        nb = [s.get(d + timedelta(weeks=k), 0) for k in (-3, -2, -1, 1, 2, 3)]
        nb = [x for x in nb if x > 0]
        if not nb or s.get(d, 0) <= 0:
            return {}
        norm = st.median(nb)
        return {"sales": s[d], "normal": norm, "lift": (s[d] / norm - 1) * 100}
    if c["type"] == "opening":
        return {}
    start = d + timedelta(days=c["offset"])
    b, nb = _win(s, start - timedelta(days=7))
    a, na = _win(s, start)
    if not b or nb < 6 or na < 6:
        return {}
    out = {"before": b, "after": a, "lift": (a / b - 1) * 100}
    for wk in (4, 8):
        x, nx = _win(s, start + timedelta(days=7 * (wk - 1)))
        out[f"wk{wk}"] = (x / b - 1) * 100 if nx >= 6 else None
    return out


# ------------------------------------------------------------------ charts --

def _charts(s: Dict[date, float], pins: List[dict]) -> str:
    first = date(min(s).year, min(s).month, 1)
    last_day = max(d for d, v in s.items() if v > 0)
    end = date(last_day.year + (last_day.month == 12), last_day.month % 12 + 1, 1)
    span = (end - first).days
    W, L, R = 744, 44, 8
    pw = W - L - R

    def x(d: date, frac: float = 0.0) -> float:
        return L + ((d - first).days + frac) / span * pw

    # ---- months ----
    months = []
    m = first
    while m < end:
        nxt = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
        days = [s[d] for d in s if m <= d < nxt and s[d] > 0]
        months.append((m, nxt, sum(days), len(days), nxt - timedelta(days=1) > last_day))
        m = nxt
    top_m = max(t for _, _, t, _, _ in months)
    HA, base_a, plot_a = 168, 138, 104
    a = [f'<svg viewBox="0 0 {W} {HA}" width="100%" role="img" aria-label="Net sales by month">']
    for frac in (0.5, 1.0):
        gy = base_a - plot_a * frac * (round(top_m, -4) / top_m if top_m else 1)
        a.append(f'<line x1="{L}" x2="{W - R}" y1="{gy:.1f}" y2="{gy:.1f}" stroke="{RULE}" stroke-width="1"/>'
                 f'<text x="{L - 6}" y="{gy + 3:.1f}" text-anchor="end" class="ax">{_k(round(top_m, -4) * frac)}</text>')
    for m0, m1, tot, n, partial in months:
        x0, x1 = x(m0) + 1.5, x(m1) - 1.5
        h = plot_a * tot / top_m
        y0 = base_a - h
        fill = PINE if not partial else "#8FA597"
        a.append(f'<path d="M{x0:.1f},{base_a} V{y0 + 4:.1f} Q{x0:.1f},{y0:.1f} {x0 + 4:.1f},{y0:.1f} H{x1 - 4:.1f} '
                 f'Q{x1:.1f},{y0:.1f} {x1:.1f},{y0 + 4:.1f} V{base_a} Z" fill="{fill}"/>')
        cx = (x0 + x1) / 2
        a.append(f'<text x="{cx:.1f}" y="{y0 - 5:.1f}" text-anchor="middle" class="val">{_k(tot)}</text>')
        lab = f"{m0:%b}" + (f" ’{m0:%y}" if m0.month in (1, 12) else "")
        a.append(f'<text x="{cx:.1f}" y="{base_a + 13}" text-anchor="middle" class="ax">{lab}</text>')
        sub = f"to {last_day:%b} {last_day.day}" if partial else f"${tot / n:,.0f}/day"
        a.append(f'<text x="{cx:.1f}" y="{base_a + 24}" text-anchor="middle" class="ax2">{sub}</text>')
    a.append(f'<line x1="{L}" x2="{W - R}" y1="{base_a}" y2="{base_a}" stroke="{HINT}" stroke-width="1"/></svg>')

    # ---- weeks ----
    weeks = []
    d = first - timedelta(days=first.weekday())
    while d + timedelta(days=6) <= last_day:
        vals = [s.get(d + timedelta(days=i), 0) for i in range(7)]
        if d >= first:
            weeks.append((d, sum(vals)))
        d += timedelta(days=7)
    top_w = 50_000
    HB, base_b, plot_b = 226, 200, 150

    def y(v: float) -> float:
        return base_b - plot_b * v / top_w

    b = [f'<svg viewBox="0 0 {W} {HB}" width="100%" role="img" aria-label="Net sales by week with catalysts">']
    for gv in (10_000, 20_000, 30_000, 40_000, 50_000):
        b.append(f'<line x1="{L}" x2="{W - R}" y1="{y(gv):.1f}" y2="{y(gv):.1f}" stroke="{RULE}" stroke-width="1"/>'
                 f'<text x="{L - 6}" y="{y(gv) + 3:.1f}" text-anchor="end" class="ax">${gv // 1000}k</text>')
    for m0, m1, *_ in months:
        b.append(f'<line x1="{x(m0):.1f}" x2="{x(m0):.1f}" y1="{base_b}" y2="{base_b + 4}" stroke="{HINT}" stroke-width="1"/>')
        lab = f"{m0:%b}" + (f" ’{m0:%y}" if m0.month in (1, 12) else "")
        b.append(f'<text x="{(x(m0) + x(m1)) / 2:.1f}" y="{base_b + 15}" text-anchor="middle" class="ax">{lab}</text>')
    pts = [(x(w, 3.5), y(v)) for w, v in weeks]
    b.append(f'<polyline points="{" ".join(f"{px:.1f},{py:.1f}" for px, py in pts)}" fill="none" stroke="{PINE}" '
             f'stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>')

    def line_y(dd: date) -> float:
        wk = dd - timedelta(days=dd.weekday())
        for w, v in weeks:
            if w == wk:
                return y(v)
        return y(weeks[-1][1])

    prev_x, level = -99.0, 0
    for i, c in enumerate(pins, 1):
        px = x(c["date"], 0.5)
        ly = min(line_y(c["date"]), line_y(c["date"] + timedelta(days=7)))
        level = (level + 1) % 3 if px - prev_x < 22 else 0
        py = max(11.0, ly - 20 - 19 * level)
        prev_x = px
        b.append(f'<line x1="{px:.1f}" x2="{px:.1f}" y1="{py + 8:.1f}" y2="{line_y(c["date"]):.1f}" stroke="{TERRA}" stroke-width="1"/>'
                 f'<circle cx="{px:.1f}" cy="{py:.1f}" r="8.5" fill="{TERRA}" stroke="#fff" stroke-width="2"/>'
                 f'<text x="{px:.1f}" y="{py + 3.2:.1f}" text-anchor="middle" class="pin">{i}</text>')
    lx, lyy = pts[-1]
    b.append(f'<circle cx="{lx:.1f}" cy="{lyy:.1f}" r="4" fill="{PINE}" stroke="#fff" stroke-width="2"/>'
             f'<text x="{lx + 6:.1f}" y="{lyy + 24:.1f}" text-anchor="end" class="val">{_k(weeks[-1][1])} last week</text>')
    b.append(f'<line x1="{L}" x2="{W - R}" y1="{base_b}" y2="{base_b}" stroke="{HINT}" stroke-width="1"/></svg>')
    return "".join(a), "".join(b), months, weeks


# -------------------------------------------------------------------- page --

CSS = """
@page { size: Letter; margin: 0; }
* { box-sizing: border-box; }
html, body { margin: 0; background: #FAF3F0; color: #16221B; font-family: 'Inter', system-ui, sans-serif;
  -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.page { width: 816px; height: 1056px; padding: 32px 36px 26px; page-break-after: always; position: relative; overflow: hidden; }
.page:last-child { page-break-after: auto; }
h1 { font-family: 'Newsreader', Georgia, serif; font-weight: 300; font-size: 30px; letter-spacing: -0.03em; margin: 0; }
h1 em { color: #BF3A2B; }
.sub { font-family: 'Space Grotesk', 'Inter', sans-serif; font-size: 9.5px; letter-spacing: 0.1em; text-transform: uppercase;
  color: #57524C; margin-top: 4px; font-weight: 600; }
.mast { border-bottom: 1px solid #E6D3CC; padding-bottom: 9px; margin-bottom: 11px; }
.tiles { display: grid; grid-template-columns: repeat(4, 1fr); background: linear-gradient(135deg, #15311C, #20472A);
  border-radius: 8px; color: #F9F0EA; margin-bottom: 12px; }
.tile { padding: 11px 14px; border-right: 1px solid rgba(249,240,234,0.14); }
.tile:last-child { border-right: 0; }
.tile .k { font-family: 'Space Grotesk', sans-serif; font-size: 8.5px; letter-spacing: 0.1em; text-transform: uppercase; opacity: 0.8; font-weight: 600; }
.tile .v { font-family: 'Newsreader', Georgia, serif; font-size: 23px; font-weight: 300; letter-spacing: -0.02em; margin-top: 2px; }
.tile .m { font-size: 9.5px; opacity: 0.85; margin-top: 1px; }
.card { background: #fff; border: 1px solid #EDDFD9; border-radius: 8px; padding: 11px 14px 8px; margin-bottom: 11px; }
.card.t { border-top: 3px solid #BF3A2B; }
.ct { font-family: 'Space Grotesk', sans-serif; font-size: 9.5px; letter-spacing: 0.1em; text-transform: uppercase; color: #BF3A2B; font-weight: 600; }
.cs { font-size: 10px; color: #57524C; margin: 2px 0 4px; line-height: 1.4; }
svg text { font-family: 'Inter', system-ui, sans-serif; }
.ax { font-size: 9px; fill: #69635D; }
.ax2 { font-size: 7.6px; fill: #69635D; }
.val { font-size: 9.5px; fill: #16221B; font-weight: 600; }
.pin { font-size: 8.8px; fill: #fff; font-weight: 700; }
.key { display: grid; grid-template-columns: 1fr 1fr; column-gap: 18px; grid-auto-flow: column; }
.kr { display: grid; grid-template-columns: 18px 46px 1fr auto; column-gap: 6px; align-items: start; padding: 4.5px 0;
  border-bottom: 1px solid #F1E6E1; font-size: 9.6px; line-height: 1.35; }
.kn { width: 16px; height: 16px; border-radius: 50%; background: #BF3A2B; color: #fff; font-weight: 700; font-size: 8.6px;
  display: flex; align-items: center; justify-content: center; }
.kd { color: #57524C; white-space: nowrap; }
.kt { font-family: 'Space Grotesk', sans-serif; font-size: 7.6px; letter-spacing: 0.07em; text-transform: uppercase; color: #69635D; font-weight: 600; display: block; }
.ke { font-weight: 600; white-space: nowrap; font-variant-numeric: tabular-nums; text-align: right; }
.up { color: #2D6238; } .dn { color: #AF3528; } .fl { color: #69635D; }
.three { display: grid; grid-template-columns: 1.15fr 1fr 1fr; gap: 10px; margin-bottom: 10px; }
.three .card { margin: 0; }
.three ul { margin: 5px 0 0; padding-left: 14px; font-size: 9.7px; line-height: 1.4; color: #16221B; }
.three li { margin-bottom: 4px; }
.three b { font-weight: 600; }
table { width: 100%; border-collapse: collapse; font-size: 9.6px; }
th { font-family: 'Space Grotesk', sans-serif; font-size: 7.8px; letter-spacing: 0.08em; text-transform: uppercase; color: #69635D;
  text-align: left; padding: 4px 6px 4px 0; border-bottom: 1px solid #E6D3CC; font-weight: 600; }
td { padding: 3.6px 6px 3.6px 0; border-bottom: 1px solid #F1E6E1; vertical-align: top; line-height: 1.38; }
td.d { white-space: nowrap; color: #57524C; }
td.n, th.n { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
td.r { color: #57524C; }
tr:last-child td { border-bottom: 0; }
.two { display: grid; grid-template-columns: 1fr 1fr; gap: 11px; }
.two .card { margin-bottom: 11px; }
.foot { position: absolute; left: 36px; right: 36px; bottom: 18px; font-size: 8.4px; color: #69635D; line-height: 1.45;
  border-top: 1px solid #E6D3CC; padding-top: 6px; }
"""


def build() -> str:
    s = {d: v for d, v in demand_model.load_sales(DATA).items()}
    cats = load_catalysts()
    for c in cats:
        c.update(measure(s, c))
    pins = sorted((c for c in cats if c["pin"]), key=lambda c: c["date"])
    chart_a, chart_b, months, weeks = _charts(s, pins)
    last_day = max(d for d, v in s.items() if v > 0)
    first_day = min(s)
    total = sum(v for v in s.values())
    full = [m for m in months if not m[4]]
    best, low = max(full, key=lambda m: m[2]), min(full, key=lambda m: m[2])
    peak = max(weeks, key=lambda w: w[1])
    recent = [v for _, v in weeks[-3:]]

    def eff(c: dict) -> str:
        if c.get("lift") is None:
            return '<span class="ke fl">start</span>'
        cls = "up" if c["lift"] >= 15 else "dn" if c["lift"] <= -15 else "fl"
        unit = "day" if c["type"] == "day" else "wk"
        return f'<span class="ke {cls}">{_pct(c["lift"])} {unit}</span>'

    half = (len(pins) + 1) // 2
    key = "".join(
        f'<div class="kr" style="grid-column:{1 if i <= half else 2}"><span class="kn">{i}</span>'
        f'<span class="kd">{c["date"]:%b} {c["date"].day}</span>'
        f'<span><span class="kt">{TYPE_LABEL[c["type"]]}</span>{escape(c["label"])}</span>{eff(c)}</div>'
        for i, c in enumerate(pins, 1))

    page1 = f"""
<div class="page">
  <div class="mast"><h1>Knotted AD <em>— Sales &amp; Catalysts</em></h1>
    <div class="sub">Arts District · {_d(first_day)} – {last_day:%b} {last_day.day}, {last_day.year} · net sales</div></div>
  <div class="tiles">
    <div class="tile"><div class="k">Net sales since opening</div><div class="v">${total:,.0f}</div><div class="m">{sum(m[3] for m in months)} open days</div></div>
    <div class="tile"><div class="k">Best month</div><div class="v">{_k(best[2])}</div><div class="m">{best[0]:%B %Y}</div></div>
    <div class="tile"><div class="k">Peak week</div><div class="v">{_k(peak[1])}</div><div class="m">week of {peak[0]:%b} {peak[0].day}</div></div>
    <div class="tile"><div class="k">Where it stands now</div><div class="v">{_k(st.mean(recent))}/wk</div><div class="m">last three full weeks: {" · ".join(_k(v) for v in recent)}</div></div>
  </div>
  <div class="card"><div class="ct">Net sales by month</div>
    <div class="cs">Lowest full month {low[0]:%B} ({_k(low[2])}), highest {best[0]:%B} ({_k(best[2])}). The lighter bar is the month in progress.</div>
    {chart_a}</div>
  <div class="card"><div class="ct">Net sales by week, with catalysts</div>
    <div class="cs">Each numbered marker is a launch, a social post, a holiday or a weather day; the list below gives what followed.</div>
    {chart_b}</div>
  <div class="card t"><div class="ct">Catalyst key</div>
    <div class="cs">“wk” = sales in the 7 days after against the 7 days before. “day” = that day against a normal same weekday.</div>
    <div class="key" style="grid-template-rows: repeat({half}, auto)">{key}</div></div>
</div>"""

    weekc = sorted((c for c in cats if c["type"] in ("launch", "social") and c.get("lift") is not None),
                   key=lambda c: -c["lift"])
    rows = "".join(
        f'<tr><td><b style="font-weight:600">{escape(c["label"])}</b></td><td class="d">{_d(c["date"])}</td>'
        f'<td class="n">{_k(c["before"])}</td><td class="n">{_k(c["after"])}</td>'
        f'<td class="n {"up" if c["lift"] >= 15 else "dn" if c["lift"] <= -15 else "fl"}"><b>{_pct(c["lift"])}</b></td>'
        f'<td class="n">{_pct(c.get("wk4"))}</td><td class="n">{_pct(c.get("wk8"))}</td>'
        f'<td class="r">{escape(c["read"])}</td></tr>' for c in weekc)
    dayc = [c for c in cats if c["type"] == "day" and c.get("lift") is not None]
    ups = sorted((c for c in dayc if c["lift"] >= 0), key=lambda c: -c["lift"])
    dns = sorted((c for c in dayc if c["lift"] < 0), key=lambda c: c["lift"])

    def dayrows(lst):
        return "".join(f'<tr><td>{escape(c["label"])}</td><td class="d">{_d(c["date"])}</td><td class="n">${c["sales"]:,.0f}</td>'
                       f'<td class="n">${c["normal"]:,.0f}</td><td class="n {"up" if c["lift"] >= 15 else "dn" if c["lift"] <= -15 else "fl"}">'
                       f'<b>{_pct(c["lift"])}</b></td></tr>' for c in lst)

    sw = social_watch.summary(DATA)
    mid = [m["lift"] for m in sw["mid"]]
    model = demand_model.model(DATA)
    kinds = model.get("kinds", {})

    def kind(k):
        v = kinds.get(k, {})
        return f'{_pct(v.get("measured_pct", 0))} over {v.get("days", 0)} days'

    eve = [c["lift"] for c in dayc if "before Thanksgiving" in c["label"]]
    wkd = [c["lift"] for c in dayc if c["label"] in ("MLK Day", "Presidents' Day", "Indigenous Peoples' Day", "Veterans Day")]

    heat = model.get("heat", {})
    dec = [(w, v) for w, v in weeks if w >= date(last_day.year, 12, 1) - timedelta(days=6)][-3:]
    page2 = f"""
<div class="page">
  <div class="mast"><h1>What worked, <em>and what didn’t</em></h1>
    <div class="sub">Every catalyst measured the same way · {_d(first_day)} – {last_day:%b} {last_day.day}, {last_day.year}</div></div>
  <div class="three">
    <div class="card t"><div class="ct">Moved the whole week</div><ul>
      <li><b>@laoc.eats reel, ten days after the Breakfast Sandwich launched.</b> The only lift that became a new level: about $18k weeks to about $30k, held for three months.</li>
      <li><b>@nate.eatz.</b> The biggest spike, +77% to $45k weeks, but it faded within about ten weeks.</li>
      <li><b>Dubai Chewy Cookie launch.</b> +44%, most of it the cookies themselves; lasted about five weeks.</li>
    </ul></div>
    <div class="card t"><div class="ct">Reliable single days</div><ul>
      <li><b>Monday holidays.</b> Memorial Day and Labor Day nearly doubled a normal Monday; Labor Day did it on no extra labor hours.</li>
      <li><b>Other weekday holidays</b> ran {_pct(min(wkd))} to {_pct(max(wkd))}.</li>
      <li><b>The two days before Thanksgiving</b> ran about {_pct(st.mean(eve))}.</li>
    </ul></div>
    <div class="card t"><div class="ct">Did not move sales</div><ul>
      <li><b>Later menu launches.</b> The wrap, Nutella Basque and Galbi Burrito sold, but the week total did not rise.</li>
      <li><b>Play count on its own.</b> A 4.5M-view TikTok brought nothing; {len(mid)} posts of 40K–500K plays had a median of {st.median(mid):+.0f}%.</li>
      <li><b>Marketing days</b> ({kind("marketing_day")}), <b>Korean holidays</b> ({kind("korean_holiday")}), and LA events such as Coachella, Dodgers games and the Marathon.</li>
    </ul></div>
  </div>
  <div class="card"><div class="ct">Launches and posts, ranked by the week that followed</div>
    <div class="cs">Net sales in the 7 days after, against the 7 days before. “4 wks” and “8 wks” are the same 7-day figure that much later, against the same starting week.</div>
    <table><thead><tr><th>Catalyst</th><th>Date</th><th class="n">Week before</th><th class="n">Week after</th><th class="n">Change</th>
      <th class="n">4 wks</th><th class="n">8 wks</th><th style="width:41%">What happened</th></tr></thead><tbody>{rows}</tbody></table></div>
  <div class="two">
    <div class="card"><div class="ct">Best single days</div>
      <table><thead><tr><th>Day</th><th>Date</th><th class="n">Sales</th><th class="n">Normal</th><th class="n">Change</th></tr></thead><tbody>{dayrows(ups)}</tbody></table>
      <div class="cs" style="margin-top:4px;margin-bottom:0">* Inside the @nate.eatz weeks, so overstated.</div></div>
    <div><div class="card"><div class="ct">Days that cost sales</div>
      <table><thead><tr><th>Day</th><th>Date</th><th class="n">Sales</th><th class="n">Normal</th><th class="n">Change</th></tr></thead><tbody>{dayrows(dns)}</tbody></table>
      <div class="cs" style="margin-top:6px">Heat: about {abs(heat.get("slope_per_f", 0)) * 100:.1f}% of sales lost per degree above {heat.get("base_f", 88):.0f}°F, across {heat.get("hot_days", 0)} hot days. Ordinary rain showed no consistent effect.</div></div>
    <div class="card t"><div class="ct">December {last_day.year} so far</div>
      <div class="cs" style="color:#16221B;font-size:9.9px;margin-bottom:0">Three flat weeks: {" · ".join(_k(v) for _, v in dec)}. No launch or large post is logged for the month, so nothing lifted it and nothing dragged it, apart from the Dec 1 storm day. Last December fell every week from opening; this one is holding level.</div></div></div>
  </div>
  <div class="foot">Source: Toast net sales by day, {_d(first_day)} – {last_day:%b} {last_day.day}, {last_day.year}; social figures as logged in December {last_day.year}. “Normal” for a single day is the median of the same weekday in the three weeks either side. Week comparisons are simple before-and-after figures: when two catalysts land close together (the Breakfast Sandwich and @laoc.eats; Juneteenth and July 3 inside the @nate.eatz weeks) the lift cannot be split cleanly between them. Launch dates are first-sale dates from Toast where available, otherwise the date of the launch post.</div>
</div>"""
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>Knotted AD — Sales &amp; Catalysts</title>'
            f'<link href="https://fonts.googleapis.com/css2?family=Newsreader:opsz,wght@6..72,300;6..72,400;6..72,600&family=Inter:wght@400;500;600;700&family=Space+Grotesk:wght@500;600;700&display=swap" rel="stylesheet">'
            f'<style>{CSS}</style></head><body>{page1}{page2}</body></html>')


if __name__ == "__main__":
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(build(), encoding="utf-8")
    print(OUT)
    # PDF:  msedge --headless --no-pdf-header-footer --print-to-pdf=reports/knotted_sales_catalysts.pdf reports/knotted_sales_catalysts.html
