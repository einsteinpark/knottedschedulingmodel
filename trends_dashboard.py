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
import goals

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


# Series colours (validated as a set: every pair >= 17 OKLab dE, >= 17 under
# simulated colour-blindness, >= 3:1 on the card surface). Colour follows the
# entity everywhere on the tab: lines, stacked bars and legends.
C_REVENUE = "#2F4B3C"
C_FOH = "#6f9148"
C_BOH = "#3e4c58"
C_MGR = "#B9791F"
C_TOTAL = "#16221B"

PLOT_H = 220          # px; fixed so label spacing can be reasoned about
END_GAP_PX = 16       # minimum vertical distance between end labels


def _line_chart(title: str, subtitle: str, x_labels: List[str], x_flags: List[str],
                series: List[dict], y_min: float, y_max: float, ticks: List[float],
                fmt, ref: Tuple[float, str] = None, hollow: List[bool] = None,
                label_peak: bool = False) -> str:
    """A small responsive line chart: lines in a stretched SVG, everything else
    (dots, labels, grid, tooltip) as percent-positioned HTML so text stays
    crisp at any width. series = [{name, color, values}]."""
    n = len(x_labels)
    hollow = hollow or [False] * n

    def xp(i: int) -> float:
        return (i + 0.5) / n * 100.0

    def yp(v: float) -> float:
        return (v - y_min) / (y_max - y_min) * 100.0

    grid = "".join(
        f'<div class="tr-gl" style="bottom:{yp(t):.2f}%"><span class="tr-yt">{fmt(t)}</span></div>'
        for t in ticks)
    ref_html = ""
    if ref:
        ref_html = (f'<div class="tr-ref" style="bottom:{yp(ref[0]):.2f}%">'
                    f'<span>{ref[1]}</span></div>')

    lines = ""
    dots = ""
    for s_ in series:
        pts = " ".join(f"{xp(i):.2f},{100 - yp(v):.2f}" for i, v in enumerate(s_["values"]))
        lines += (f'<polyline points="{pts}" fill="none" stroke="{s_["color"]}" '
                  f'stroke-width="2" stroke-linejoin="round" stroke-linecap="round" '
                  f'vector-effect="non-scaling-stroke"/>')
        for i, v in enumerate(s_["values"]):
            style = f'left:{xp(i):.2f}%;bottom:{yp(v):.2f}%;'
            if hollow[i]:
                dots += (f'<i class="tr-dot tr-dot-hollow" style="{style}'
                         f'border-color:{s_["color"]}"></i>')
            else:
                dots += f'<i class="tr-dot" style="{style}background:{s_["color"]}"></i>'

    # End labels (last point of each series), nudged apart only as far as needed.
    ends = sorted(([yp(s_["values"][-1]) * PLOT_H / 100.0, s_] for s_ in series),
                  key=lambda e: e[0])
    for _ in range(4):
        for a, b in zip(ends, ends[1:]):
            gap = b[0] - a[0]
            if gap < END_GAP_PX:
                push = (END_GAP_PX - gap) / 2.0
                a[0] -= push
                b[0] += push
    end_html = ""
    multi = len(series) > 1
    for y_px, s_ in ends:
        name = f'{s_["name"]} ' if multi else ""
        end_html += (f'<span class="tr-end" style="left:{xp(n - 1):.2f}%;bottom:{y_px:.1f}px">'
                     f'<i class="tr-key" style="background:{s_["color"]}"></i>'
                     f'{name}<b>{fmt(s_["values"][-1])}</b></span>')
    peak_html = ""
    if label_peak and not multi:
        vals = series[0]["values"]
        i = max(range(n), key=lambda k: vals[k])
        if i != n - 1:
            peak_html = (f'<span class="tr-peak" style="left:{xp(i):.2f}%;'
                         f'bottom:{yp(vals[i]):.2f}%"><b>{fmt(vals[i])}</b></span>')

    hits = ""
    for i in range(n):
        rows = "".join(
            f'<div class="tr-tiprow"><i class="tr-key" style="background:{s_["color"]}"></i>'
            f'<b>{fmt(s_["values"][i])}</b><span>{s_["name"]}</span></div>'
            for s_ in sorted(series, key=lambda z: -z["values"][i]))
        flag = f'<div class="tr-tipflag">{x_flags[i]}</div>' if x_flags[i] else ""
        edge = " tr-hit-first" if i == 0 else (" tr-hit-last" if i == n - 1 else "")
        hits += (f'<div class="tr-hit{edge}" tabindex="0" style="left:{i / n * 100:.2f}%;'
                 f'width:{100 / n:.2f}%"><div class="tr-cross"></div>'
                 f'<div class="tr-tip"><div class="tr-tiphead">{x_labels[i]}</div>'
                 f'{rows}{flag}</div></div>')

    xaxis = "".join(
        f'<div class="tr-xl" style="left:{xp(i):.2f}%"><span>{x_labels[i]}</span>'
        + (f'<em>{x_flags[i]}</em>' if x_flags[i] else "") + '</div>'
        for i in range(n))

    legend = ""
    if multi:
        legend = '<div class="tr-legend">' + "".join(
            f'<span><i class="tr-key" style="background:{s_["color"]}"></i>{s_["name"]}</span>'
            for s_ in series) + '</div>'
    summary = "; ".join(
        f'{s_["name"]}: ' + ", ".join(f"{x_labels[i]} {fmt(v)}" for i, v in enumerate(s_["values"]))
        for s_ in series)
    return f"""
  <div class="tr-chartcard">
    <div class="tr-charttitle">{title}</div>
    <div class="tr-chartsub">{subtitle}</div>
    {legend}
    <div class="tr-plotwrap">
      <div class="tr-plot" role="img" aria-label="{title}. {summary}">
        {grid}{ref_html}
        <svg class="tr-lines" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">{lines}</svg>
        {dots}{end_html}{peak_html}{hits}
      </div>
      <div class="tr-xaxis">{xaxis}</div>
    </div>
  </div>"""


def _money(v: float) -> str:
    return f"${v / 1000:.0f}K" if abs(v) % 1000 < 1e-6 else f"${v:,.0f}"


def _share(v: float) -> str:
    return f"{v:.0f}%" if abs(v - round(v)) < 1e-6 and round(v) % 10 == 0 else f"{v:.1f}%"


def _charts_html(weeks: List[dict], target: float, axis_max: float) -> str:
    labels = [_week_range(w["start"]) for w in weeks]
    flags = []
    for w in weeks:
        closed = sum(1 for nt in w["notes"] if nt.startswith("Closed"))
        short = len(w["notes"]) - closed
        bits = []
        if closed:
            bits.append("1 day closed" if closed == 1 else f"{closed} days closed")
        if short:
            bits.append("1 short-hours day" if short == 1 else f"{short} short-hours days")
        flags.append(" · ".join(bits))

    revs = [w["revenue"] for w in weeks]
    rev_target = goals.REVENUE
    step = 2000.0
    lo = int(min(revs) / step) * step
    hi = (int(max(revs + ([rev_target] if rev_target else [])) / step) + 1) * step
    if min(revs) - lo < step * 0.25:
        lo -= step
    lo = max(lo, 0.0)
    rev_ticks = [lo + step * i for i in range(int((hi - lo) / step) + 1)]
    any_flag = any(flags)
    rev_chart = _line_chart(
        "Weekly revenue",
        "Net sales per week"
        + (" · hollow point = week with a closure or short-hours day" if any_flag else ""),
        labels, flags,
        [{"name": "Revenue", "color": C_REVENUE, "values": revs}],
        lo, hi, rev_ticks, _money,
        ref=((rev_target, f"${rev_target:,.0f} target") if rev_target else None),
        hollow=[bool(f) for f in flags], label_peak=True)

    have = [w for w in weeks if w["labor_days"]]
    if len(have) < 2:
        return f'<section class="trends tr-charts tr-charts-one">{rev_chart}</section>'
    l_labels = [_week_range(w["start"]) for w in have]
    l_flags = [flags[weeks.index(w)] for w in have]
    foh = [_pct(w["foh"], w["rev_basis"]) for w in have]
    boh = [_pct(w["boh"], w["rev_basis"]) for w in have]
    tot = [_pct(w["foh"] + w["boh"] + w["mgr"], w["rev_basis"]) for w in have]
    lab_chart = _line_chart(
        "Labor % of revenue",
        (f"Total includes manager salaries · goals: FOH {goals.FOH * 100:.1f}%, "
         f"BOH {goals.BOH * 100:.1f}%, manager {goals.MGR * 100:.1f}%"),
        l_labels, l_flags,
        [{"name": "Total", "color": C_TOTAL, "values": tot},
         {"name": "FOH", "color": C_FOH, "values": foh},
         {"name": "BOH", "color": C_BOH, "values": boh}],
        0.0, axis_max, [float(t) for t in range(0, int(axis_max) + 1, 10)], _share,
        ref=(target, f"{target:.0f}% target"),
        hollow=[bool(f) for f in l_flags])
    return f'<section class="trends tr-charts">{rev_chart}{lab_chart}</section>'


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
    rev_target = goals.REVENUE
    max_rev = max([w["revenue"] for w in weeks] + [rev_target]) * 1.04 or 1.0

    def vs_target(revenue: float, n_weeks: float = 1.0) -> str:
        if not rev_target:
            return '<td class="num pending">—</td>'
        tgt = rev_target * n_weeks
        d = revenue - tgt
        cls = "delta-up" if d >= 0 else "delta-down"
        arrow = "▲" if d >= 0 else "▼"
        return (f'<td class="num {cls}">{arrow} {revenue / tgt * 100:.0f}%'
                f'<span class="base"> ({d:+,.0f})</span></td>')

    rev_tick = (f'<div class="tr-target" style="left:{rev_target / max_rev * 100:.2f}%" '
                f'title="${rev_target:,.0f} weekly target"></div>') if rev_target else ""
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
        <td class="tr-barcell"><div class="tr-track" title="{tip}"><div class="tr-bar" style="width:{width:.1f}%"></div>{rev_tick}</div></td>
        <td class="num strong">${w['revenue']:,.0f}</td>
        {vs_target(w['revenue'])}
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
        {vs_target(tot_rev, len(weeks))}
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

    def money_pct(amount: float, basis: float, goal_frac: float = None,
                  strong: bool = False) -> str:
        pct = _pct(amount, basis)
        goal_line = ""
        if goal_frac is not None:
            g = goals.gap(pct, goal_frac)
            cls = "over" if g > 0.05 else "under"
            word = "at goal" if abs(g) < 0.05 else (f"{g:+.1f} pts vs goal")
            goal_line = f'<span class="tr-goal {cls}">{word}</span>'
        return (f'<td class="num{" strong" if strong else ""}">${amount:,.0f} '
                f'<span class="base">{pct:.1f}%</span>{goal_line}</td>')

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
        {money_pct(w['foh'], basis, goals.FOH)}
        {money_pct(w['boh'], basis, goals.BOH)}
        {money_pct(w['mgr'], basis, goals.MGR)}
        {money_pct(total, basis, strong=True)}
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
        {money_pct(s_foh, s_basis, goals.FOH)}
        {money_pct(s_boh, s_basis, goals.BOH)}
        {money_pct(s_mgr, s_basis, goals.MGR)}
        {money_pct(s_foh + s_boh + s_mgr, s_basis, strong=True)}
        <td class="tr-barcell">{stack(s_fp, s_bp, s_mp, f"{len(weeks)}-week average")}</td>
        <td class="num">{verdict(s_total_pct)}</td>
      </tr>"""
    partial_note = (" Where a week is missing clock-in data for some open days, labor is "
                    "compared against revenue on the same days only (manager salary "
                    "prorated to match); those rows are labeled." if partial else "")

    charts_html = _charts_html(weeks, target, axis_max)

    # ---------------- Summary card ----------------
    diff = s_total_pct - target
    if abs(diff) <= tol:
        v_cls, v_txt = "ok", f"on target ({diff:+.1f}pp)"
    elif diff > 0:
        v_cls, v_txt = "over", f"over by {diff:.1f}pp"
    else:
        v_cls, v_txt = "under", f"under by {-diff:.1f}pp"
    alloc = int(config.MANAGER_SALARY_ALLOCATION * 100)

    try:
        import week_notes as _wn
        tldr_html = _wn.tldr_trends(weeks)
    except Exception as _e:
        print(f"[warning] trends tldr failed: {_e}")
        tldr_html = ""

    panel_html = f"""
<header class="masthead">
  <h1>Knotted AD <em>— Trends</em></h1>
  <div class="sub">Last {len(weeks)} completed weeks · actuals · {span}</div>
</header>
{tldr_html}

<section class="summary">
  <div class="col">
    <div class="k">{len(weeks)}-Week Revenue</div>
    <div class="v">${tot_rev:,.0f}</div>
    <div class="meta">${tot_rev / len(weeks):,.0f} avg per week</div>
    <div class="meta">{goals.revenue_meta(tot_rev / len(weeks))}</div>
  </div>
  <div class="col">
    <div class="k">FOH Hourly</div>
    <div class="v">${s_foh:,.0f} <span class="v-pct">{s_fp:.1f}%</span></div>
    <div class="meta">{goals.pct_meta(s_fp, goals.FOH)}</div>
  </div>
  <div class="col">
    <div class="k">BOH Hourly</div>
    <div class="v">${s_boh:,.0f} <span class="v-pct">{s_bp:.1f}%</span></div>
    <div class="meta">{goals.pct_meta(s_bp, goals.BOH)}</div>
  </div>
  <div class="col">
    <div class="k">Manager Salaries</div>
    <div class="v">${s_mgr:,.0f} <span class="v-pct">{s_mp:.1f}%</span></div>
    <div class="meta">{goals.pct_meta(s_mp, goals.MGR)}</div>
    <div class="meta">{alloc}% allocated to AD · {100 - alloc}% to WCC</div>
  </div>
  <div class="col">
    <div class="k">Total Labor</div>
    <div class="v"><span class="pct {v_cls}">{s_total_pct:.1f}%</span> <span class="v-sub">${s_foh + s_boh + s_mgr:,.0f}</span></div>
    <div class="meta">{v_txt} of {target:.0f}%</div>
  </div>
</section>

{charts_html}

<section class="proj-accuracy trends">
  <div class="acc-title">Weekly Revenue — last {len(weeks)} completed weeks</div>
  <div class="tr-scroll">
  <table class="daily-summary accuracy trends-table">
    <thead><tr>
      <th>Week</th><th class="tr-barhead"></th><th>Revenue</th><th>vs ${rev_target:,.0f} target</th><th>vs prior week</th><th>Open days</th><th>Avg / open day</th>
    </tr></thead>
    <tbody>{rev_rows}
    </tbody>
  </table>
  </div>
  <div class="acc-note">Net sales from Toast, Monday–Sunday weeks. The tick on each bar is the ${rev_target:,.0f} weekly target; "vs target" is the share of it reached.{closure_note}</div>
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
      <th>Week</th><th>FOH · goal {goals.FOH * 100:.1f}%</th><th>BOH · goal {goals.BOH * 100:.1f}%</th><th>Manager · goal {goals.MGR * 100:.1f}%</th><th>Total · target {target:.0f}%</th><th class="tr-barhead"></th><th>vs {target:.0f}% target</th>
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
.trends .tr-bar { height: 100%; background: #2F4B3C; border-radius: 0 4px 4px 0; }
/* labor stack: share of revenue on one shared axis, 2px surface gaps */
.trends .tr-stack { position: relative; height: 22px; }
.trends .tr-segs { position: absolute; left: 0; right: 0; top: 6px; height: 10px;
  display: flex; }
/* 2px gap carved out of each segment so widths stay true to the scale */
.trends .tr-seg { height: 100%; box-sizing: border-box;
  border-right: 2px solid transparent; background-clip: padding-box; }
.trends .tr-seg:last-child { border-right: none; border-radius: 0 4px 4px 0; }
.trends .tr-foh, .trends .tr-sw.tr-foh { background: #6f9148; }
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
.trends .tr-goal { display: block; margin-top: 2px; font-size: 11px; font-weight: 600;
  white-space: nowrap; }
.trends .tr-goal.over { color: #AF3528; }
.trends .tr-goal.under { color: #2D6238; }
.trends .tr-track { position: relative; }
.trends .tr-track .tr-target { top: -4px; bottom: -4px; }
.trends .tr-verdict { font-weight: 600; white-space: nowrap; }
.trends .tr-verdict.over { color: #AF3528; }
.trends .tr-verdict.under, .trends .tr-verdict.ok { color: #2D6238; }
.trends .acc-note { max-width: 980px; }

/* ---- line charts ---- */
section.tr-charts { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin: 0 0 18px; }
section.tr-charts.tr-charts-one { grid-template-columns: 1fr; }
.tr-chartcard { background: var(--card); border: 1px solid var(--rule); border-radius: 10px;
  padding: 18px 20px 16px; min-width: 0; }
.tr-charttitle { font-family: var(--label); font-size: 11px; font-weight: 600;
  letter-spacing: 0.16em; text-transform: uppercase; color: var(--terracotta); }
.tr-chartsub { font-size: 12px; color: var(--ink-soft); margin: 4px 0 8px; }
.tr-charts .tr-legend { margin: 0 0 4px; }
.tr-key { display: inline-block; width: 14px; height: 2px; border-radius: 1px; flex: none;
  vertical-align: middle; }
.tr-plotwrap { padding: 14px 104px 0 44px; }
.tr-plot { position: relative; height: 220px; }
.tr-gl { position: absolute; left: 0; right: 0; height: 0; border-top: 1px solid var(--rule); }
.tr-yt { position: absolute; right: 100%; top: -8px; margin-right: 8px; font-size: 11px;
  color: var(--ink-soft); white-space: nowrap; font-variant-numeric: tabular-nums; }
.tr-ref { position: absolute; left: 0; right: 0; height: 0; border-top: 1px solid var(--ink-soft); }
.tr-ref span { position: absolute; left: 4px; bottom: 3px; font-size: 10.5px; font-weight: 600;
  color: var(--ink-soft); white-space: nowrap; }
svg.tr-lines { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; }
.tr-dot { position: absolute; width: 9px; height: 9px; border-radius: 50%;
  transform: translate(-50%, 50%); box-shadow: 0 0 0 2px var(--card); }
.tr-dot.tr-dot-hollow { background: var(--card); border: 2px solid; box-sizing: border-box;
  width: 11px; height: 11px; }
.tr-end { position: absolute; transform: translateY(50%); margin-left: 12px; font-size: 12px;
  color: var(--ink-soft); white-space: nowrap; display: inline-flex; align-items: center; gap: 6px;
  line-height: 1; }
.tr-end b, .tr-peak b { color: var(--ink); font-weight: 600; font-variant-numeric: tabular-nums; }
.tr-peak { position: absolute; transform: translate(-50%, -10px); font-size: 12px;
  white-space: nowrap; line-height: 1; }
.tr-xaxis { position: relative; height: 40px; margin-top: 8px; }
.tr-xl { position: absolute; transform: translateX(-50%); text-align: center; font-size: 11px;
  color: var(--ink-soft); white-space: nowrap; line-height: 1.35; }
.tr-xl span { display: block; }
.tr-xl em { display: block; font-style: normal; font-weight: 600; color: #8A2419; font-size: 10.5px; }
/* hover / keyboard focus: one column per week, crosshair + one tooltip for every series */
.tr-hit { position: absolute; top: 0; bottom: 0; outline: none; z-index: 2; }
.tr-cross { position: absolute; left: 50%; top: 0; bottom: 0; width: 1px; margin-left: -0.5px;
  background: var(--ink-soft); opacity: 0; }
.tr-tip { display: none; position: absolute; left: 50%; top: -6px; transform: translateX(-50%);
  background: var(--ink); color: #F9F0EA; border-radius: 8px; padding: 9px 12px; font-size: 12px;
  white-space: nowrap; z-index: 5; box-shadow: 0 4px 14px rgba(22,34,27,0.18); pointer-events: none; }
.tr-hit:hover .tr-cross, .tr-hit:focus .tr-cross { opacity: 0.45; }
.tr-hit:hover .tr-tip, .tr-hit:focus .tr-tip { display: block; }
.tr-hit.tr-hit-last .tr-tip { left: auto; right: 40%; transform: none; }
.tr-hit.tr-hit-first .tr-tip { left: 40%; transform: none; }
.tr-tiphead { font-size: 11px; color: rgba(249,240,234,0.7); margin-bottom: 5px; }
.tr-tiprow { display: flex; align-items: center; gap: 7px; line-height: 1.55; }
.tr-tiprow b { font-weight: 600; font-variant-numeric: tabular-nums; }
.tr-tiprow span { color: rgba(249,240,234,0.72); }
.tr-tip .tr-key { box-shadow: 0 0 0 1px rgba(249,240,234,0.55); }
.tr-tipflag { margin-top: 5px; font-size: 11px; color: #F0A594; font-weight: 600; }
@media (max-width: 900px) { section.tr-charts { grid-template-columns: 1fr; } }
@media (max-width: 560px) { .tr-plotwrap { padding: 14px 92px 0 38px; }
  .tr-xl { font-size: 10px; } }
"""
