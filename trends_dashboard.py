"""
Trends tab: the last N completed weeks, side by side.

  * Weekly revenue (actual Toast net sales), with closures / reduced-hours days
    in that week called out on the row.
  * Weekly labor as a share of revenue: FOH, BOH (Toast clock-in, costed) and
    total including the allocated manager salaries.

Everything here is ACTUALS. Sources: Sales_by_day.csv / actuals.csv for revenue,
actual_labor.csv for FOH/BOH labor, config for manager salaries and the target.

Labor % is computed on a matched-day basis: if a week is missing clock-in data
for some open days, only the days that have labor are compared against those
same days' revenue (manager salary prorated to match), and the row says so.
"""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Tuple

import config

N_WEEKS = 4
_DAY = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _bd(d: date) -> str:
    return f"{d:%b} {d.day}"


def _bdy(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def _md(d: date) -> str:
    return f"{d.month}/{d.day}"


def _week_range(start: date) -> str:
    end = start + timedelta(days=6)
    if start.month == end.month:
        return f"{_bd(start)} – {end.day}"
    return f"{_bd(start)} – {_bd(end)}"


def build_trends(uploads_dir: Path, n_weeks: int = N_WEEKS) -> List[dict]:
    """One dict per completed week, oldest first (plus prior-week revenue for
    the week-over-week change)."""
    from csv_analyzer import actual_sales_by_date, actual_labor_by_date
    from forward_projection import CURRENT_WEEK_START, CLOSED_DATES, SPECIAL_HOURS

    sales = actual_sales_by_date(uploads_dir)
    labor = actual_labor_by_date(uploads_dir)
    mgr_weekly = (config.FOH_MANAGER_ANNUAL_SALARY
                  + config.BOH_MANAGER_ANNUAL_SALARY) / 52.0

    def week_revenue(start: date) -> Tuple[float, List[date], bool]:
        days = [start + timedelta(days=i) for i in range(7)]
        have = any(d in sales for d in days)
        open_days = [d for d in days
                     if d not in CLOSED_DATES and sales.get(d, 0.0) > 0]
        return sum(sales.get(d, 0.0) for d in days), open_days, have

    weeks: List[dict] = []
    for k in range(n_weeks, 0, -1):
        start = CURRENT_WEEK_START - timedelta(days=7 * k)
        days = [start + timedelta(days=i) for i in range(7)]
        revenue, open_days, _ = week_revenue(start)
        prev_rev, _, prev_have = week_revenue(start - timedelta(days=7))

        notes = []
        for d in days:
            if d in CLOSED_DATES:
                notes.append(f"Closed {_DAY[d.weekday()]} {_md(d)} · {CLOSED_DATES[d]}")
            elif d in SPECIAL_HOURS:
                o, c = SPECIAL_HOURS[d]
                notes.append(f"Short hours {_DAY[d.weekday()]} {_md(d)} · "
                             f"{o}a–{c - 12 if c > 12 else c}p")

        labor_days = [d for d in open_days
                      if d in labor and labor[d].get("foh_cost") is not None]
        foh = sum(labor[d]["foh_cost"] or 0.0 for d in labor_days)
        boh = sum(labor[d]["boh_cost"] or 0.0 for d in labor_days)
        rev_basis = sum(sales.get(d, 0.0) for d in labor_days)
        mgr = mgr_weekly * (len(labor_days) / len(open_days)) if open_days else 0.0

        weeks.append({
            "start": start, "end": days[-1],
            "revenue": revenue,
            "prev_revenue": prev_rev if prev_have else None,
            "open_days": len(open_days),
            "avg_open_day": revenue / len(open_days) if open_days else 0.0,
            "notes": notes,
            "labor_days": len(labor_days),
            "foh": foh, "boh": boh, "mgr": mgr,
            "rev_basis": rev_basis,
        })
    return weeks


def _pct(n: float, d: float) -> float:
    return n / d * 100.0 if d else 0.0


def render_trends(uploads_dir: Path) -> Tuple[str, str]:
    """Returns (panel_html, tab_date_label)."""
    weeks = build_trends(uploads_dir)
    if not weeks:
        return "", ""
    target = config.LABOR_TARGET_PCT * 100.0
    tol = getattr(config, "LABOR_WEEK_TOLERANCE", 0.02) * 100.0
    span = f"{_bd(weeks[0]['start'])} – {_bdy(weeks[-1]['end'])}"
    tab_label = f"{_bd(weeks[0]['start']).upper()} – {_bdy(weeks[-1]['end']).upper()}"

    # ---------------- Revenue table ----------------
    max_rev = max(w["revenue"] for w in weeks) or 1.0
    rev_rows = ""
    for w in weeks:
        closure = bool(w["notes"])
        chips = "".join(f'<span class="tr-flag">{n}</span>' for n in w["notes"])
        if w["prev_revenue"]:
            delta = w["revenue"] - w["prev_revenue"]
            dp = delta / w["prev_revenue"] * 100.0
            cls = "delta-up" if delta >= 0 else "delta-down"
            arrow = "▲" if delta >= 0 else "▼"
            wow = (f'<td class="num {cls}">{arrow} {dp:+.1f}%'
                   f'<span class="base"> ({delta:+,.0f})</span></td>')
        else:
            wow = '<td class="num pending">—</td>'
        width = w["revenue"] / max_rev * 100.0
        tip = (f'{_week_range(w["start"])}: ${w["revenue"]:,.0f} over '
               f'{w["open_days"]} open days')
        rev_rows += f"""
      <tr class="{'tr-closure' if closure else ''}">
        <td class="day-cell"><span class="tr-week">{_week_range(w['start'])}</span>{chips}</td>
        <td class="tr-barcell"><div class="tr-track" title="{tip}"><div class="tr-bar" style="width:{width:.1f}%"></div></div></td>
        <td class="num strong">${w['revenue']:,.0f}</td>
        {wow}
        <td class="num">{w['open_days']}</td>
        <td class="num">${w['avg_open_day']:,.0f}</td>
      </tr>"""
    tot_rev = sum(w["revenue"] for w in weeks)
    tot_open = sum(w["open_days"] for w in weeks)
    first, last = weeks[0], weeks[-1]
    if first["revenue"]:
        span_delta = (last["revenue"] / first["revenue"] - 1) * 100.0
        span_cls = "delta-up" if span_delta >= 0 else "delta-down"
        span_cell = (f'<td class="num {span_cls}">{"▲" if span_delta >= 0 else "▼"} '
                     f'{span_delta:+.1f}%<span class="base"> first → last</span></td>')
    else:
        span_cell = '<td class="num pending">—</td>'
    rev_rows += f"""
      <tr class="wtd-row">
        <td class="day-cell">{len(weeks)}-week total</td>
        <td class="tr-barcell"></td>
        <td class="num strong">${tot_rev:,.0f}</td>
        {span_cell}
        <td class="num">{tot_open}</td>
        <td class="num">${(tot_rev / tot_open if tot_open else 0):,.0f}</td>
      </tr>"""
    any_closure = any(w["notes"] for w in weeks)
    closure_note = (" Shaded weeks had a closure or short-hours day, so compare them on "
                    "average per open day rather than the weekly total."
                    if any_closure else " No closures in these weeks.")

    # ---------------- Labor table ----------------
    totals_pct = [_pct(w["foh"] + w["boh"] + w["mgr"], w["rev_basis"]) for w in weeks]
    axis_max = max(max(totals_pct + [target]) * 1.08, target + 5.0)
    axis_max = float(int(axis_max / 5.0 + 0.999) * 5)   # round up to a clean 5%
    tick_left = target / axis_max * 100.0

    def money_pct(amount: float, basis: float) -> str:
        return (f'<td class="num">${amount:,.0f} '
                f'<span class="base">{_pct(amount, basis):.1f}%</span></td>')

    def verdict(total_pct: float) -> str:
        diff = total_pct - target
        if abs(diff) <= tol:
            return f'<span class="tr-verdict ok">on target ({diff:+.1f} pp)</span>'
        if diff > 0:
            return f'<span class="tr-verdict over">over by {diff:.1f} pp</span>'
        return f'<span class="tr-verdict under">under by {-diff:.1f} pp</span>'

    def stack(foh_p: float, boh_p: float, mgr_p: float, label: str) -> str:
        segs = ""
        for cls, name, val in (("foh", "FOH", foh_p), ("boh", "BOH", boh_p),
                               ("mgr", "Manager", mgr_p)):
            if val <= 0:
                continue
            segs += (f'<div class="tr-seg tr-{cls}" style="width:{val / axis_max * 100:.2f}%" '
                     f'title="{label} · {name} {val:.1f}% of revenue"></div>')
        return (f'<div class="tr-stack" role="img" aria-label="{label}: FOH {foh_p:.1f}%, '
                f'BOH {boh_p:.1f}%, manager {mgr_p:.1f}%, total {foh_p + boh_p + mgr_p:.1f}% '
                f'of revenue; target {target:.0f}%">'
                f'<div class="tr-segs">{segs}</div>'
                f'<div class="tr-target" style="left:{tick_left:.2f}%" '
                f'title="{target:.0f}% target"></div></div>')

    labor_rows = ""
    partial = False
    for w in weeks:
        closure = bool(w["notes"])
        label = _week_range(w["start"])
        if not w["labor_days"]:
            labor_rows += f"""
      <tr class="{'tr-closure' if closure else ''}">
        <td class="day-cell"><span class="tr-week">{label}</span></td>
        <td class="num pending" colspan="6">no clock-in labor recorded for this week</td>
      </tr>"""
            continue
        basis = w["rev_basis"]
        fp, bp, mp = _pct(w["foh"], basis), _pct(w["boh"], basis), _pct(w["mgr"], basis)
        total = w["foh"] + w["boh"] + w["mgr"]
        cov = ""
        if w["labor_days"] < w["open_days"]:
            partial = True
            cov = (f'<span class="tr-flag tr-flag-muted">labor for {w["labor_days"]} of '
                   f'{w["open_days"]} open days</span>')
        labor_rows += f"""
      <tr class="{'tr-closure' if closure else ''}">
        <td class="day-cell"><span class="tr-week">{label}</span>{cov}</td>
        {money_pct(w['foh'], basis)}
        {money_pct(w['boh'], basis)}
        {money_pct(w['mgr'], basis)}
        <td class="num strong">${total:,.0f} <span class="base">{fp + bp + mp:.1f}%</span></td>
        <td class="tr-barcell">{stack(fp, bp, mp, label)}</td>
        <td class="num">{verdict(fp + bp + mp)}</td>
      </tr>"""
    s_foh = sum(w["foh"] for w in weeks)
    s_boh = sum(w["boh"] for w in weeks)
    s_mgr = sum(w["mgr"] for w in weeks)
    s_basis = sum(w["rev_basis"] for w in weeks)
    s_fp, s_bp, s_mp = _pct(s_foh, s_basis), _pct(s_boh, s_basis), _pct(s_mgr, s_basis)
    s_total_pct = s_fp + s_bp + s_mp
    labor_rows += f"""
      <tr class="wtd-row">
        <td class="day-cell">{len(weeks)}-week average</td>
        {money_pct(s_foh, s_basis)}
        {money_pct(s_boh, s_basis)}
        {money_pct(s_mgr, s_basis)}
        <td class="num strong">${s_foh + s_boh + s_mgr:,.0f} <span class="base">{s_total_pct:.1f}%</span></td>
        <td class="tr-barcell">{stack(s_fp, s_bp, s_mp, f"{len(weeks)}-week average")}</td>
        <td class="num">{verdict(s_total_pct)}</td>
      </tr>"""
    partial_note = (" Where a week is missing clock-in data for some open days, labor is "
                    "compared against revenue on the same days only (manager salary "
                    "prorated to match); those rows are labeled." if partial else "")

    # ---------------- Summary card ----------------
    diff = s_total_pct - target
    if abs(diff) <= tol:
        v_cls, v_txt = "ok", f"on target ({diff:+.1f}pp)"
    elif diff > 0:
        v_cls, v_txt = "over", f"over by {diff:.1f}pp"
    else:
        v_cls, v_txt = "under", f"under by {-diff:.1f}pp"
    alloc = int(config.MANAGER_SALARY_ALLOCATION * 100)

    panel_html = f"""
<header class="masthead">
  <h1>Knotted AD <em>— Trends</em></h1>
  <div class="sub">Last {len(weeks)} completed weeks · actuals · {span}</div>
</header>

<section class="summary">
  <div class="col">
    <div class="k">{len(weeks)}-Week Revenue</div>
    <div class="v">${tot_rev:,.0f}</div>
    <div class="meta">${tot_rev / len(weeks):,.0f} avg per week</div>
  </div>
  <div class="col">
    <div class="k">FOH Hourly</div>
    <div class="v">${s_foh:,.0f} <span class="v-pct">{s_fp:.1f}%</span></div>
    <div class="meta">Toast clock-in · baristas &amp; cashiers</div>
  </div>
  <div class="col">
    <div class="k">BOH Hourly</div>
    <div class="v">${s_boh:,.0f} <span class="v-pct">{s_bp:.1f}%</span></div>
    <div class="meta">Toast clock-in · production cooks</div>
  </div>
  <div class="col">
    <div class="k">Manager Salaries</div>
    <div class="v">${s_mgr:,.0f} <span class="v-pct">{s_mp:.1f}%</span></div>
    <div class="meta">{alloc}% allocated to AD · {100 - alloc}% to WCC</div>
  </div>
  <div class="col">
    <div class="k">Total Labor</div>
    <div class="v"><span class="pct {v_cls}">{s_total_pct:.1f}%</span> <span class="v-sub">${s_foh + s_boh + s_mgr:,.0f}</span></div>
    <div class="meta">{v_txt} of {target:.0f}%</div>
  </div>
</section>

<section class="proj-accuracy trends">
  <div class="acc-title">Weekly Revenue — last {len(weeks)} completed weeks</div>
  <div class="tr-scroll">
  <table class="daily-summary accuracy trends-table">
    <thead><tr>
      <th>Week</th><th class="tr-barhead"></th><th>Revenue</th><th>vs prior week</th><th>Open days</th><th>Avg / open day</th>
    </tr></thead>
    <tbody>{rev_rows}
    </tbody>
  </table>
  </div>
  <div class="acc-note">Net sales from Toast, Monday–Sunday weeks.{closure_note}</div>
</section>

<section class="proj-accuracy trends">
  <div class="acc-title">Weekly Labor % of Revenue — FOH, BOH, and total including manager</div>
  <div class="tr-legend">
    <span><i class="tr-sw tr-foh"></i>FOH hourly</span>
    <span><i class="tr-sw tr-boh"></i>BOH hourly</span>
    <span><i class="tr-sw tr-mgr"></i>Manager salaries</span>
    <span><i class="tr-sw-line"></i>{target:.0f}% target</span>
    <span class="tr-axis">bar scale 0–{axis_max:.0f}% of revenue</span>
  </div>
  <div class="tr-scroll">
  <table class="daily-summary accuracy trends-table">
    <thead><tr>
      <th>Week</th><th>FOH</th><th>BOH</th><th>Manager</th><th>Total</th><th class="tr-barhead"></th><th>vs {target:.0f}% target</th>
    </tr></thead>
    <tbody>{labor_rows}
    </tbody>
  </table>
  </div>
  <div class="acc-note">Each cell is dollars with its share of that week's revenue. FOH and BOH are actual Toast clock-in hours at each person's wage (overtime at 1.5×). Manager is the salary cost allocated to this location (${(config.FOH_MANAGER_ANNUAL_SALARY + config.BOH_MANAGER_ANNUAL_SALARY) / 52:,.0f} per week).{partial_note}</div>
</section>
"""
    return panel_html, tab_label


TRENDS_CSS = """
/* ---------------- Trends tab ---------------- */
.trends .tr-scroll { overflow-x: auto; }
table.trends-table { font-size: 12.5px; min-width: 680px; }
table.trends-table td { padding: 9px 8px; vertical-align: middle; }
table.trends-table td.day-cell { white-space: normal; }
.trends .tr-week { display: block; font-weight: 600; white-space: nowrap; }
.trends .base { color: var(--ink-soft); font-weight: 400; font-size: 0.9em; }
table.trends-table tr.tr-closure td { background: rgba(191,58,43,0.06); }
.trends .tr-flag {
  display: inline-block; margin-top: 4px; padding: 2px 8px; border-radius: 999px;
  font-size: 10.5px; font-weight: 600; letter-spacing: 0.02em; white-space: nowrap;
  background: rgba(191,58,43,0.12); color: #8A2419;
}
.trends .tr-flag.tr-flag-muted { background: rgba(22,34,27,0.07); color: var(--ink-soft); }
.trends th.tr-barhead, .trends td.tr-barcell { width: 30%; min-width: 150px; }
/* revenue bars: one hue, square at the baseline, rounded data end */
.trends .tr-track { height: 14px; }
.trends .tr-bar { height: 100%; background: #5d7a3d; border-radius: 0 4px 4px 0; }
/* labor stack: share of revenue on one shared axis, 2px surface gaps */
.trends .tr-stack { position: relative; height: 22px; }
.trends .tr-segs { position: absolute; left: 0; right: 0; top: 6px; height: 10px;
  display: flex; }
/* 2px gap carved out of each segment so widths stay true to the scale */
.trends .tr-seg { height: 100%; box-sizing: border-box;
  border-right: 2px solid transparent; background-clip: padding-box; }
.trends .tr-seg:last-child { border-right: none; border-radius: 0 4px 4px 0; }
.trends .tr-foh, .trends .tr-sw.tr-foh { background: #5d7a3d; }
.trends .tr-boh, .trends .tr-sw.tr-boh { background: #3e4c58; }
.trends .tr-mgr, .trends .tr-sw.tr-mgr { background: #B9791F; }
.trends .tr-target { position: absolute; top: 0; bottom: 0; width: 2px;
  margin-left: -1px; background: var(--ink); }
.trends .tr-legend { display: flex; flex-wrap: wrap; gap: 6px 18px; margin: 2px 0 10px;
  font-size: 11.5px; color: var(--ink-soft); align-items: center; }
.trends .tr-legend span { display: inline-flex; align-items: center; gap: 6px; }
.trends .tr-sw { display: inline-block; width: 10px; height: 10px; border-radius: 2px; }
.trends .tr-sw-line { display: inline-block; width: 2px; height: 14px; background: var(--ink); }
.trends .tr-legend .tr-axis { margin-left: auto; }
.trends .tr-verdict { font-weight: 600; white-space: nowrap; }
.trends .tr-verdict.over { color: #AF3528; }
.trends .tr-verdict.under, .trends .tr-verdict.ok { color: #2D6238; }
.trends .acc-note { max-width: 980px; }
"""
