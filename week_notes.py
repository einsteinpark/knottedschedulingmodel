"""
Top-of-tab explanations.

  method_baseline_html()   "How this tab is calculated" for the Baseline tab
  method_forward_html()    the same for Current Week / Forward Projection
  week_callouts_html()     one table per week: adjusted hours and closures,
                           every holiday / event on the calendar (adjusted or
                           not), and every hot, rainy or storm day - each with
                           the adjustment, how it was calculated, and how much
                           past days like it actually varied
  event_chips_html()       per-day header chips for calendar events

Everything is read from the fitted demand model and the live weather cache, so
the wording follows the numbers automatically.
"""
from __future__ import annotations

import csv
import re
from datetime import date, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import config
import demand_model
import weather

_DOW = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_TYPE = {"us": "US holiday", "la": "LA event", "kr": "Korean holiday", "mk": "Marketing day"}


def _lab(d: date) -> str:
    return f"{_DOW[d.weekday()]} {d:%b} {d.day}"


def _span(a: date, b: date) -> str:
    if a == b:
        return _lab(a)
    if a.month == b.month:
        return f"{_DOW[a.weekday()]}–{_DOW[b.weekday()]} {a:%b} {a.day}–{b.day}"
    return f"{_lab(a)} – {_lab(b)}"


def _hr(h: int) -> str:
    return f"{h if h <= 12 else h - 12}{'a' if h < 12 else 'p'}"


def _money(v: float) -> str:
    return f"${v:,.0f}"


# -----------------------------------------------------------------------------
# Method banners
# -----------------------------------------------------------------------------

def _levels(uploads_dir: Path) -> Tuple[float, float, int, int, str]:
    """(straight week total, weighted week total, straight weeks, weighted weeks, shares)."""
    from csv_analyzer import weighted_dow_baseline
    n_tab = int(getattr(config, "BASELINE_TAB_WEEKS", 8))
    n_fwd = int(getattr(config, "BASELINE_WEEKS", 4))
    w = [float(x) for x in getattr(config, "BASELINE_DOW_WEIGHTS", [1])][:n_fwd] or [1.0]
    shares = " / ".join(f"{x / sum(w) * 100:.0f}%" for x in w)
    straight, _ = weighted_dow_baseline(uploads_dir, straight_weeks=n_tab)
    weighted, _ = weighted_dow_baseline(uploads_dir)
    return sum(straight.values()), sum(weighted.values()), n_tab, n_fwd, shares


def _cutoff() -> Optional[date]:
    try:
        return date.fromisoformat(config.BASELINE_HISTORY_CUTOFF)
    except (TypeError, ValueError, AttributeError):
        return None


def _excluded_in_window(uploads_dir: Path) -> List[Tuple[date, str]]:
    """Days left out of the weighted window that would otherwise be in it."""
    cutoff = _cutoff()
    n_fwd = int(getattr(config, "BASELINE_WEEKS", 4))
    ignored = set()
    for s in getattr(config, "MANUAL_IGNORE_DATES", []):
        try:
            ignored.add(date.fromisoformat(s))
        except (TypeError, ValueError):
            pass
    days: Dict[date, float] = {}
    try:
        with (uploads_dir / "Sales_by_day.csv").open() as f:
            for r in csv.DictReader(f):
                d = datetime.strptime(r["yyyyMMdd"].strip(), "%Y%m%d").date()
                if cutoff is None or d < cutoff:
                    days[d] = float(r.get("Net sales") or 0)
    except (OSError, KeyError, ValueError):
        return []
    storm = set(weather.load_cache().get("baseline_exclude", []))
    out: List[Tuple[date, str]] = []
    for dow in range(7):
        same = sorted((d for d in days if d.weekday() == dow), reverse=True)
        used = 0
        for d in same:
            if used >= n_fwd:
                break
            if d in ignored or days[d] <= 0:
                if days[d] <= 0:
                    why = "closed"
                elif d.isoformat() in storm:
                    why = "major storm"
                else:
                    names = [e["name"] for e in demand_model.events_on(d) if e["mult"] != 1.0]
                    why = names[0] if names else "excluded by hand"
                out.append((d, why))
            else:
                used += 1
    return sorted(out)


def method_baseline_html(uploads_dir: Path) -> str:
    straight, weighted, n_tab, n_fwd, shares = _levels(uploads_dir)
    cutoff = _cutoff()
    window = ""
    if cutoff:
        a, b = cutoff - timedelta(weeks=n_tab), cutoff - timedelta(days=1)
        window = f" ({a:%b} {a.day} – {b:%b} {b.day})"
    return f"""
<section class="wk-method">
  <div class="wk-method-head">
    <span class="wk-kicker">How this tab is calculated</span>
    <span class="wk-method-name">Straight {n_tab}-week average</span>
  </div>
  <ol class="wk-steps">
    <li><b>Each weekday</b> is the plain average of its last {n_tab} open days{window}. Every week counts the same.</li>
    <li><b>Nothing is left out</b> except days the store was closed. Storm days and holiday days stay in.</li>
    <li><b>No adjustments</b> for holidays, weather or hours. This is the picture of a normal recent week.</li>
  </ol>
  <div class="wk-compare">
    <div class="wk-cmp on"><span class="k">This tab · straight {n_tab}-week</span><span class="v">{_money(straight)}</span></div>
    <div class="wk-cmp"><span class="k">Current Week / Forward start from · weighted {n_fwd}-week</span><span class="v">{_money(weighted)}</span></div>
    <div class="wk-cmp-note">The other tabs weight the newest weeks most ({shares}), drop holiday and storm days, then apply that week's adjustments.</div>
  </div>
</section>"""


def method_forward_html(uploads_dir: Path, projected_total: float, is_current: bool) -> str:
    straight, weighted, n_tab, n_fwd, shares = _levels(uploads_dir)
    excl = _excluded_in_window(uploads_dir)
    if excl:
        excl_txt = "Left out right now: " + "; ".join(f"{_lab(d)} ({escape(w)})" for d, w in excl) + "."
    else:
        excl_txt = "Nothing is left out of the current window."
    nudge = ("<li><b>Mid-week correction:</b> once a day of this week is final, the remaining "
             "days move by half of how the finished days ran against projection (capped at 15%).</li>"
             if is_current else "")
    return f"""
<section class="wk-method">
  <div class="wk-method-head">
    <span class="wk-kicker">How this tab is calculated</span>
    <span class="wk-method-name">Recency-weighted projection with adjustments</span>
  </div>
  <ol class="wk-steps">
    <li><b>Each weekday</b> starts from its last {n_fwd} open occurrences, weighted {shares} (newest first), completed weeks only.</li>
    <li><b>Left out of that average:</b> closed days, major-storm days, and holiday days that ran far from normal. {excl_txt}</li>
    <li><b>Hours:</b> each day's total is spread across the day using the all-history time-of-day pattern.</li>
    <li><b>Adjustments on top:</b> holiday hours and closures, measured holiday effects, heat and major storms. Each one for this week is listed in the table below.</li>
    {nudge}
  </ol>
  <div class="wk-compare">
    <div class="wk-cmp"><span class="k">Baseline tab · straight {n_tab}-week</span><span class="v">{_money(straight)}</span></div>
    <div class="wk-cmp"><span class="k">This tab before adjustments · weighted {n_fwd}-week</span><span class="v">{_money(weighted)}</span></div>
    <div class="wk-cmp on"><span class="k">This tab after adjustments</span><span class="v">{_money(projected_total)}</span></div>
  </div>
</section>"""


# -----------------------------------------------------------------------------
# This week's hours, holidays, events and weather
# -----------------------------------------------------------------------------

def _pcts(obs: List[dict]) -> str:
    return ", ".join(f"{date.fromisoformat(o['date']):%b} {date.fromisoformat(o['date']).day} {o['pct']:+.0f}%"
                     for o in obs)


def _m(v: float) -> str:
    return "0%" if round(v) == 0 else f"{v:+.0f}%"


def _event_detail(e: dict) -> Tuple[str, str]:
    """(adjustment text, explanation) for one calendar row."""
    obs = e.get("obs") or []
    n = len(obs)
    if n == 0:
        return "none", ("No adjustment. There is no clean past occurrence to measure yet, "
                        "so this is on the calendar for awareness only.")
    lo, hi = min(o["pct"] for o in obs), max(o["pct"] for o in obs)
    meas = e["measured_pct"]
    spread = (_pcts(obs) if n <= 4 else
              f"{n} past days ranging {lo:+.0f}% to {hi:+.0f}% "
              f"({sum(1 for o in obs if o['pct'] < 0)} down, {sum(1 for o in obs if o['pct'] >= 0)} up)")
    thin = " Small sample." if n <= 3 else ""
    if e["mult"] != 1.0:
        adj = f"{(e['mult'] - 1) * 100:+.0f}%"
        return adj, (f"Applied {adj} all day: 80% of the measured {_m(meas)} for this kind of day. "
                     f"Past: {spread}.{thin}")
    bar = abs(e.get("bar_pct") or 0)
    if e.get("watch"):
        return "none", (f"Measured {_m(meas)} on average. Past: {spread}.{thin} "
                        f"Not applied: {e['watch']}. Treat it as a real possibility when staffing.")
    if lo < -5 and hi > 5:
        why = ("The past moved in both directions and largely cancelled out, so no adjustment "
               "is made, but a swing of that size either way is possible.")
    else:
        why = (f"That is inside the normal day-to-day swing (it would need about ±{bar:.0f}% "
               "to stand out), so no adjustment is made.")
    return "none", f"Measured {_m(meas)} on average. Past: {spread}.{thin} {why}"


def week_callouts_html(week_dates: List[date], hours_loss: Optional[Dict[date, float]] = None) -> str:
    from forward_projection import CLOSED_DATES, SPECIAL_HOURS, CALENDAR_EVENTS
    hours_loss = hours_loss or {}
    first, last = week_dates[0], week_dates[-1]
    rows: List[Tuple[date, int, str, str, str, str, str]] = []   # sort keys + cells

    # ---- Hours and closures ----
    for d in week_dates:
        if d in CLOSED_DATES:
            rows.append((d, 0, _lab(d), "hours", "Hours", f"Closed — {escape(CLOSED_DATES[d])}",
                         "−100%|No sales and no schedule for the day."))
        elif d in SPECIAL_HOURS:
            o, c = SPECIAL_HOURS[d]
            loss = hours_loss.get(d)
            adj = f"{loss:+.0f}%" if loss is not None else "shorter day"
            rows.append((d, 0, _lab(d), "hours", "Hours", f"Holiday hours: open {_hr(o)}–{_hr(c)}",
                         f"{adj}|Sales that normally fall before {_hr(o)} or after {_hr(c)} are removed "
                         "(using the all-history time-of-day pattern), and the schedule ends at close."))

    # ---- Holidays and events (every row on the calendar, adjusted or not) ----
    seen = set()
    for d in week_dates:
        if d in CLOSED_DATES:
            continue
        for e in demand_model.events_on(d):
            key = (e["name"], e["start"])
            if key in seen:
                continue
            seen.add(key)
            a, b = max(e["start"], first), min(e["end"], last)
            adj, detail = _event_detail(e)
            if CALENDAR_EVENTS.get(d):
                adj, detail = "by hand", "A hand-entered adjustment for this date takes the place of the measured one."
            tag = _TYPE.get(e["type"], "Holiday")
            rows.append((a, 1, _span(a, b), "event", tag, escape(e["name"]), f"{adj}|{detail}"))

    # ---- Weather (only days with heat, rain or a storm) ----
    wx_rows = 0
    said_overall = False
    for d in week_dates:
        if d in CLOSED_DATES:
            continue
        for n in weather.day_notes(d):
            adj = f"{n['adj_pct']:+.0f}%" if n["adj_pct"] else "none"
            detail = n["detail"]
            if n.get("overall") and not said_overall:      # the all-days line once per week
                detail += " " + n["overall"]
                said_overall = True
            rows.append((d, 2, _lab(d), "weather", "Weather", escape(n["what"]), f"{adj}|{escape(detail)}"))
            wx_rows += 1
    if not wx_rows:
        have = [d for d in week_dates if weather.day(d)]
        msg = ("No hot day, rain or storm in the forecast, so no weather adjustment."
               if have else "No forecast yet for this week (the forecast reaches 16 days out).")
        rows.append((last, 3, "All week", "weather", "Weather", msg, "none|" + escape(weather.rules_text())))

    # ---- Social (viral watch) ----
    try:
        import social_watch
        sn = social_watch.week_note(week_dates)
    except Exception:
        sn = None
    if sn:
        rows.append((last, 4, "All week", "social", "Social", escape(sn["what"]),
                     f"{sn['flag']}|{escape(sn['detail'])}"))

    body = ""
    for _, _, day_lab, cls, tag, what, rest in sorted(rows, key=lambda r: (r[0], r[1])):
        adj, detail = rest.split("|", 1)
        adj_cls = "none" if adj in ("none", "by hand", "shorter day", "watch") else ("down" if adj.startswith(("-", "−")) else "up")
        body += (f'<tr class="wk-{cls}"><td class="wk-day">{day_lab}</td>'
                 f'<td class="wk-what"><span class="wk-tag wk-tag-{cls}">{tag}</span>{what}</td>'
                 f'<td class="wk-adj"><span class="wk-adjv {adj_cls}">{adj}</span></td>'
                 f'<td class="wk-why">{detail}</td></tr>')
    return f"""
<section class="wk-notes">
  <div class="wk-notes-title">This week: adjusted hours, holidays, events, weather and social</div>
  <div class="wk-notes-sub">Everything on the calendar is listed, whether or not it changes the projection. “Past” figures are how days like it actually ran against a normal day of the same weekday.</div>
  <table class="wk-table">
    <thead><tr><th>Day</th><th>What</th><th>Adjustment</th><th>How it is calculated, and what the past shows</th></tr></thead>
    <tbody>{body}</tbody>
  </table>
</section>"""


def event_chips_html(d: date, already: str = "") -> str:
    """Header chips for calendar events on `d` that are not already named in
    the adjustment chip, so an event is visible even when it changes nothing."""
    out, seen = "", set()
    for e in demand_model.events_on(d):
        if e["name"] in seen or e["name"] in already:
            continue
        seen.add(e["name"])
        out += f'<span class="day-chip ev-chip" title="On the calendar; no adjustment applied">{escape(e["name"])}</span>'
    return out


WEEK_NOTES_CSS = """
.wk-method, .wk-notes{ background:var(--card,#fff); border:1px solid rgba(22,34,27,0.12);
  border-radius:8px; padding:16px 20px; margin:0 0 18px 0; }
.wk-method{ border-left:3px solid var(--pine,#2F4B3C); }
.wk-notes{ border-left:3px solid #B9791F; }
.wk-method-head{ display:flex; flex-wrap:wrap; align-items:baseline; gap:10px; margin-bottom:8px; }
.wk-kicker{ font-size:10px; letter-spacing:0.12em; text-transform:uppercase; color:var(--terracotta,#BF3A2B); font-weight:600; }
.wk-method-name{ font-size:17px; color:var(--ink,#16221B); font-weight:600; letter-spacing:-0.01em; }
.wk-steps{ margin:0 0 12px 0; padding-left:20px; font-size:12.5px; line-height:1.55; color:var(--ink-soft,#57524C); }
.wk-steps li{ margin:2px 0; }
.wk-steps b{ color:var(--ink,#16221B); font-weight:600; }
.wk-compare{ display:flex; flex-wrap:wrap; gap:10px; align-items:stretch; }
.wk-cmp{ display:flex; flex-direction:column; gap:2px; padding:8px 12px; border-radius:6px;
  background:var(--surface,#F4EAE6); min-width:190px; }
.wk-cmp.on{ background:var(--pine,#2F4B3C); }
.wk-cmp .k{ font-size:10px; letter-spacing:0.06em; text-transform:uppercase; color:var(--ink-soft,#57524C); }
.wk-cmp .v{ font-size:19px; font-weight:600; color:var(--ink,#16221B); font-variant-numeric:tabular-nums; }
.wk-cmp.on .k{ color:rgba(255,255,255,0.78); }
.wk-cmp.on .v{ color:#fff; }
.wk-cmp-note{ flex:1 1 240px; align-self:center; font-size:12px; line-height:1.5; color:var(--ink-soft,#57524C); }
.wk-notes-title{ font-size:15px; font-weight:600; color:var(--ink,#16221B); }
.wk-notes-sub{ font-size:12px; color:var(--ink-soft,#57524C); margin:2px 0 10px 0; line-height:1.5; }
.wk-table{ width:100%; border-collapse:collapse; font-size:12.5px; }
.wk-table th{ text-align:left; font-size:10px; letter-spacing:0.08em; text-transform:uppercase;
  color:var(--ink-hint,#69635D); font-weight:600; padding:6px 10px 6px 0; border-bottom:1px solid rgba(22,34,27,0.14); }
.wk-table td{ padding:8px 10px 8px 0; border-bottom:1px solid rgba(22,34,27,0.08); vertical-align:top; line-height:1.5; color:var(--ink,#16221B); }
.wk-table tr:last-child td{ border-bottom:0; }
.wk-day{ white-space:nowrap; font-weight:600; font-variant-numeric:tabular-nums; }
.wk-what{ min-width:200px; }
.wk-adj{ white-space:nowrap; }
.wk-why{ color:var(--ink-soft,#57524C); }
.wk-tag{ display:inline-block; font-size:9.5px; letter-spacing:0.06em; text-transform:uppercase; font-weight:600;
  border-radius:4px; padding:1px 6px; margin-right:7px; white-space:nowrap; }
.wk-tag-hours{ background:rgba(191,58,43,0.12); color:#8A2419; }
.wk-tag-event{ background:rgba(185,121,31,0.16); color:#6B4408; }
.wk-tag-weather{ background:rgba(47,75,60,0.11); color:var(--pine,#2F4B3C); }
.wk-tag-social{ background:rgba(22,34,27,0.08); color:var(--ink-soft,#57524C); }
.wk-adjv{ display:inline-block; font-weight:600; font-variant-numeric:tabular-nums; border-radius:4px; padding:1px 7px; }
.wk-adjv.none{ color:var(--ink-hint,#69635D); background:rgba(22,34,27,0.05); font-weight:500; }
.wk-adjv.down{ color:#8A2419; background:rgba(191,58,43,0.10); }
.wk-adjv.up{ color:#1E3A24; background:rgba(45,98,56,0.13); }
.day-chip.ev-chip{ background:rgba(185,121,31,0.16); color:#6B4408; margin-right:6px; }
.wk-tldr{ background:var(--card,#fff); border:1px solid rgba(22,34,27,0.12); border-left:3px solid var(--terracotta,#BF3A2B);
  border-radius:8px; padding:14px 20px 12px; margin:0 0 18px 0; }
.wk-tldr ul{ margin:6px 0 0; padding-left:18px; font-size:13px; line-height:1.55; color:var(--ink-soft,#57524C); }
.wk-tldr li{ margin:3px 0; }
.wk-tldr b{ color:var(--ink,#16221B); font-weight:600; }
@media (max-width:760px){
  .wk-table thead{ display:none; }
  .wk-table, .wk-table tbody, .wk-table tr, .wk-table td{ display:block; width:100%; }
  .wk-table td{ border-bottom:0; padding:2px 0; }
  .wk-table tr{ padding:8px 0; border-bottom:1px solid rgba(22,34,27,0.10); }
}
"""


# -----------------------------------------------------------------------------
# TL;DR blurbs
# -----------------------------------------------------------------------------

def _p(x: float) -> str:
    """Signed percent from a ratio-minus-one, e.g. 0.031 -> '+3%'."""
    v = x * 100
    if abs(v) < 0.5:
        return "level"
    return f"{v:+.0f}%" if abs(v) >= 10 else f"{v:+.1f}%"


def _vs(x: float, what: str) -> str:
    """'3.1% above the projection' / 'level with the projection'."""
    v = x * 100
    if abs(v) < 0.5:
        return f"level with {what}"
    return f"{abs(v):.1f}% {'above' if v > 0 else 'below'} {what}"


def tldr_html(bullets: List[str]) -> str:
    items = "".join(f"<li>{b}</li>" for b in bullets if b)
    if not items:
        return ""
    return (f'\n<section class="wk-tldr"><div class="wk-kicker">Key Takeaways</div>'
            f'<ul>{items}</ul></section>')


def _runs(days: List[date]) -> str:
    return ", ".join(_lab(d) for d in days)


def tldr_week(label: str, week_dates: List[date], uploads_dir: Path, proj_d: Dict[date, float],
              base_d: Dict[date, float], labor: dict, adj: Dict[date, str]) -> str:
    import goals
    from csv_analyzer import actual_sales_by_date, actual_labor_by_date
    from forward_projection import CLOSED_DATES, SPECIAL_HOURS
    acts = actual_sales_by_date(uploads_dir)
    lab = actual_labor_by_date(uploads_dir)
    open_days = [d for d in week_dates if d not in CLOSED_DATES]
    done = [d for d in open_days if acts.get(d) is not None and acts.get(d, 0) > 0]
    b: List[str] = []
    goal = goals.REVENUE

    if label == "previous week":
        rev_a = sum(acts[d] for d in done)
        rev_p = sum(proj_d[d] for d in done)
        rev_b = sum(base_d[d] for d in done)
        if not done or not rev_p:
            return ""
        b.append(f"<b>Revenue ${rev_a:,.0f}</b>, {_vs(rev_a / rev_p - 1, f'the ${rev_p:,.0f} projected when the week began')} "
                 f"and {_vs(rev_a / rev_b - 1, f'the ${rev_b:,.0f} baseline')}. That is {rev_a / goal * 100:.0f}% of the ${goal:,.0f} target.")
        miss = sorted(((acts[d] / proj_d[d] - 1, d) for d in done if proj_d[d]), key=lambda t: -abs(t[0]))
        big = [(m, d) for m, d in miss if abs(m) >= 0.10][:3]
        if big:
            b.append("<b>Furthest from projection:</b> " + "; ".join(
                f"{_lab(d)} {_p(m)} (${acts[d]:,.0f} against ${proj_d[d]:,.0f})" for m, d in big) + ".")
        else:
            b.append("<b>Every day landed within 10% of its projection.</b>")
        ld = [d for d in done if d in lab and lab[d].get("foh_cost") is not None]
        over = 0.0
        if ld:
            foh = sum(lab[d]["foh_cost"] or 0 for d in ld)
            boh = sum(lab[d]["boh_cost"] or 0 for d in ld)
            rv = sum(acts[d] for d in ld)
            hourly = (foh + boh) / rv
            over = hourly - goals.HOURLY
            b.append(f"<b>Hourly labor {hourly * 100:.1f}% of sales</b> against the {goals.HOURLY * 100:.0f}% goal: "
                     f"FOH {foh / rv * 100:.1f}% (goal {goals.FOH * 100:.1f}%), BOH {boh / rv * 100:.1f}% (goal {goals.BOH * 100:.1f}%)."
                     + (f" That is about ${(foh + boh) - goals.HOURLY * rv:,.0f} over goal for the week." if over > 0.005 else ""))
            worst = max(ld, key=lambda d: ((lab[d]["foh_cost"] or 0) + (lab[d]["boh_cost"] or 0)) / acts[d])
            wp = ((lab[worst]["foh_cost"] or 0) + (lab[worst]["boh_cost"] or 0)) / acts[worst] * 100
        gap = rev_a / rev_p - 1
        if over > 0.01 and abs(gap) < 0.05:
            look = "sales landed where projected, so the labor overage came from the hours scheduled, not from a slow week"
        elif over > 0.01 and gap <= -0.05:
            look = "sales fell short of projection, which explains part of the labor overage; the rest is hours"
        elif gap >= 0.05:
            look = "sales beat projection; check whether the busy days were covered"
        else:
            look = "sales and labor both tracked the plan"
        if ld:
            look += f". Highest labor day: {_lab(worst)} at {wp:.1f}%"
        b.append(f"<b>What to look at:</b> {look}.")
        return tldr_html(b)

    total_p, total_b = sum(proj_d.values()), sum(base_d.values())
    if not total_b:
        return ""
    drivers, nudged = [], []
    for d in week_dates:
        if d in CLOSED_DATES:
            drivers.append(f"{_lab(d)} closed ({escape(CLOSED_DATES[d])})")
        elif base_d[d] and abs(proj_d[d] / base_d[d] - 1) >= 0.03:
            why = re.sub(r"\s*\([+-]?\d+%\)", "", adj.get(d) or "")
            if why:
                drivers.append(f"{_lab(d)} {_p(proj_d[d] / base_d[d] - 1)} ({escape(why)})")
            else:
                nudged.append(proj_d[d] / base_d[d] - 1)
    if nudged:
        drivers.append(f"the remaining days {_p(sum(nudged) / len(nudged))} (mid-week correction from how the finished days ran)")
    head = (f"<b>Projected ${total_p:,.0f}</b> for the week, {_vs(total_p / total_b - 1, f'the ${total_b:,.0f} weighted baseline')}")
    head += (": " + "; ".join(drivers) + "." if drivers else ", with no adjustments this week.")
    b.append(head + f" That is {total_p / goal * 100:.0f}% of the ${goal:,.0f} target.")

    if label == "current week" and done:
        try:
            from projection_lock import get_week_lock
            locked = (get_week_lock(uploads_dir, week_dates[0]) or {}).get("days", {})
        except Exception:
            locked = {}
        a = sum(acts[d] for d in done)
        p = sum(locked.get(d.isoformat(), proj_d[d]) for d in done)
        if p:
            b.append(f"<b>So far:</b> ${a:,.0f} actual through {_lab(done[-1])}, {_vs(a / p - 1, f'the ${p:,.0f} projected for those days')}.")

    wp, tp, trim, tol = labor["week_pct"], labor["target_pct"], labor["trim"], labor["tol"]
    if wp - tp > tol:
        b.append(f"<b>Labor {wp:.1f}% of projected sales</b> against the {tp:.0f}% target, including managers: about ${trim:,.0f} over for the week.")
    elif wp - tp < -tol:
        b.append(f"<b>Labor {wp:.1f}% of projected sales</b>, under the {tp:.0f}% target by about ${-trim:,.0f}.")
    else:
        b.append(f"<b>Labor {wp:.1f}% of projected sales</b>, on the {tp:.0f}% target.")

    watch = []
    short = [d for d in week_dates if d in SPECIAL_HOURS]
    if short:
        watch.append("short hours " + _runs(short) + " (schedule ends at close)")
    rain, heat, storm = [], [], []
    for d in open_days:
        if d in done:
            continue
        for n in weather.day_notes(d):
            (storm if n["what"].startswith("Major storm") else heat if n["what"].startswith("Heat") else rain).append(d)
    if storm:
        watch.append("major storm forecast " + _runs(storm))
    if heat:
        watch.append("heat " + _runs(heat))
    if rain:
        watch.append("rain forecast " + _runs(rain) + " (not adjusted; past rain days swung both ways)")
    unadj = sorted({e["name"] for d in open_days for e in demand_model.events_on(d) if e["mult"] == 1.0})
    if unadj:
        watch.append(f"{len(unadj)} calendar item{'s' if len(unadj) != 1 else ''} with no adjustment (see the table below)")
    try:
        import social_watch
        sn = social_watch.week_note(week_dates)
        if sn and sn["flag"] == "watch":
            watch.append(escape(sn["what"]))
    except Exception:
        pass
    b.append("<b>What to watch:</b> " + ("; ".join(watch) + "." if watch else "nothing unusual on the calendar or in the forecast."))
    return tldr_html(b)


def tldr_trends(weeks: List[dict]) -> str:
    import goals
    if not weeks:
        return ""
    b: List[str] = []
    first, last = weeks[0], weeks[-1]
    avg = sum(w["revenue"] for w in weeks) / len(weeks)
    chg = last["revenue"] / first["revenue"] - 1 if first["revenue"] else 0
    word = "flat" if abs(chg) < 0.02 else ("edging up" if 0 < chg < 0.06 else "rising" if chg > 0 else "slipping" if chg > -0.06 else "falling")
    b.append(f"<b>Revenue is {word}:</b> ${first['revenue']:,.0f} to ${last['revenue']:,.0f} over {len(weeks)} weeks ({_p(chg)}), "
             f"averaging ${avg:,.0f} a week, {avg / goals.REVENUE * 100:.0f}% of the ${goals.REVENUE:,.0f} target.")
    lw = [w for w in weeks if w["rev_basis"]]
    if lw:
        rb = sum(w["rev_basis"] for w in lw)
        tot = sum(w["foh"] + w["boh"] + w["mgr"] for w in lw)
        pct = tot / rb
        over_weeks = sum(1 for w in lw if (w["foh"] + w["boh"] + w["mgr"]) / w["rev_basis"] > goals.TOTAL)
        parts = [("FOH", sum(w["foh"] for w in lw) / rb, goals.FOH), ("BOH", sum(w["boh"] for w in lw) / rb, goals.BOH),
                 ("managers", sum(w["mgr"] for w in lw) / rb, goals.MGR)]
        b.append(f"<b>Total labor averaged {pct * 100:.1f}%</b> against the {goals.TOTAL * 100:.0f}% target, over target in "
                 f"{over_weeks} of {len(lw)} weeks. Against goal: " + ", ".join(
                     f"{n} {v * 100:.1f}% ({(v - g) * 100:+.1f} pts)" for n, v, g in sorted(parts, key=lambda t: -(t[1] - t[2]))) + ".")
        wk_lab, wk_rev = tot / len(lw), rb / len(lw)
        if pct > goals.TOTAL:
            b.append(f"<b>Closing the gap</b> takes about ${wk_lab - goals.TOTAL * wk_rev:,.0f} a week less labor at current sales, "
                     f"or sales of about ${wk_lab / goals.TOTAL:,.0f} a week at current labor.")
        moves = []
        for i in range(1, len(lw)):
            for key, name in (("foh", "FOH"), ("boh", "BOH")):
                a0, a1 = lw[i - 1][key] / lw[i - 1]["rev_basis"], lw[i][key] / lw[i]["rev_basis"]
                moves.append((a1 - a0, name, lw[i], a0, a1))
        look = []
        if moves:
            m = max(moves, key=lambda t: abs(t[0]))
            if abs(m[0]) >= 0.015:
                rv = m[2]["revenue"] / m[2]["prev_revenue"] - 1 if m[2].get("prev_revenue") else 0
                look.append(f"{m[1]} moved from {m[3] * 100:.1f}% to {m[4] * 100:.1f}% in the week of {m[2]['start']:%b} {m[2]['start'].day} "
                            f"while revenue was {_p(rv)}")
        latest = lw[-1]
        lp = [("FOH", latest["foh"] / latest["rev_basis"], goals.FOH), ("BOH", latest["boh"] / latest["rev_basis"], goals.BOH)]
        worst = max(lp, key=lambda t: t[1] - t[2])
        look.append(f"last week {worst[0]} was the further of the two from goal at {worst[1] * 100:.1f}% ({(worst[1] - worst[2]) * 100:+.1f} pts)")
        closed = [w for w in weeks if w["notes"]]
        if closed:
            look.append(f"the week of {closed[0]['start']:%b} {closed[0]['start'].day} had a closure or short day, so judge it on average per open day")
        b.append("<b>What to look at:</b> " + "; ".join(look) + ".")
    return tldr_html(b)


# -----------------------------------------------------------------------------
# Previous week: what actually happened (weather, holidays, events)
# -----------------------------------------------------------------------------

def week_recap_html(week_dates: List[date], uploads_dir: Path, proj_d: Dict[date, float]) -> str:
    from csv_analyzer import actual_sales_by_date
    from forward_projection import CLOSED_DATES, SPECIAL_HOURS
    acts = actual_sales_by_date(uploads_dir)
    first, last = week_dates[0], week_dates[-1]

    def result(days: List[date]) -> Tuple[str, str, str]:
        days = [d for d in days if acts.get(d) and proj_d.get(d) and d not in CLOSED_DATES]
        if not days:
            return "—", "none", ""
        a, p = sum(acts[d] for d in days), sum(proj_d[d] for d in days)
        x = (a / p - 1) * 100
        txt = "0%" if abs(x) < 0.5 else f"{x:+.0f}%"
        return txt, ("none" if abs(x) < 0.5 else "up" if x > 0 else "down"), f"${a:,.0f} actual against ${p:,.0f} projected"

    rows: List[Tuple[date, int, str, str, str, str, Tuple[str, str, str], str]] = []

    # ---- Weather ----
    have = [(d, weather.day(d)) for d in week_dates]
    have = [(d, r) for d, r in have if r]
    if have:
        his, los = [r["hi"] for _, r in have], [r["lo"] for _, r in have]
        wet = [(d, r) for d, r in have if (r.get("precip_in") or 0) >= weather.RAIN_NOTE_IN]
        rain = ("no rain" if not wet else
                "rain on " + ", ".join(f"{_lab(d)} ({r['precip_in']:.2f} in)" for d, r in wet))
        rows.append((first, 0, "All week", "weather", "Weather",
                     f"Highs {min(his):.0f}–{max(his):.0f}°F, lows {min(los):.0f}–{max(los):.0f}°F, {rain}",
                     result(week_dates), "The whole week against the projection locked when it began."))
    else:
        rows.append((first, 0, "All week", "weather", "Weather", "No weather record for this week",
                     ("—", "none", ""), ""))
    for d in week_dates:
        if d in CLOSED_DATES:
            continue
        for n in weather.day_notes(d):
            adj = f"{n['adj_pct']:+.0f}%" if n["adj_pct"] else "none"
            rows.append((d, 1, _lab(d), "weather", "Weather", escape(n["what"]), result([d]),
                         f"Weather adjustment built into the projection: {adj}."))

    # ---- Hours, holidays and events ----
    for d in week_dates:
        if d in CLOSED_DATES:
            rows.append((d, 2, _lab(d), "hours", "Hours", f"Closed — {escape(CLOSED_DATES[d])}",
                         ("—", "none", ""), "No sales and no schedule for the day."))
        elif d in SPECIAL_HOURS:
            o, c = SPECIAL_HOURS[d]
            rows.append((d, 2, _lab(d), "hours", "Hours", f"Holiday hours: open {_hr(o)}–{_hr(c)}",
                         result([d]), "The projection already allowed for the shorter day."))
    seen = set()
    for d in week_dates:
        if d in CLOSED_DATES:
            continue
        for e in demand_model.events_on(d):
            key = (e["name"], e["start"])
            if key in seen:
                continue
            seen.add(key)
            a, b = max(e["start"], first), min(e["end"], last)
            days = [a + timedelta(days=i) for i in range((b - a).days + 1)]
            adj = "none" if e["mult"] == 1.0 else f"{(e['mult'] - 1) * 100:+.0f}%"
            rows.append((a, 3, _span(a, b), "event", _TYPE.get(e["type"], "Holiday"), escape(e["name"]),
                         result(days), f"Adjustment built into the projection: {adj}."))
    if not seen:
        rows.append((last, 3, "All week", "event", "Holiday", "No holidays or calendar events this week",
                     ("—", "none", ""), ""))

    # ---- Social ----
    try:
        import social_watch
        sn = social_watch.week_note(week_dates)
    except Exception:
        sn = None
    if sn and sn.get("flag") == "watch":      # only when a post was actually flagged
        rows.append((last, 4, "All week", "social", "Social", escape(sn["what"]), ("—", "none", ""),
                     escape(sn["detail"])))

    body = ""
    for _, _, day_lab, cls, tag, what, (pct, pcls, money), detail in sorted(rows, key=lambda r: (r[1], r[0])):
        note = "; ".join(x for x in (money, detail) if x)
        body += (f'<tr class="wk-{cls}"><td class="wk-day">{day_lab}</td>'
                 f'<td class="wk-what"><span class="wk-tag wk-tag-{cls}">{tag}</span>{what}</td>'
                 f'<td class="wk-adj"><span class="wk-adjv {pcls}">{pct}</span></td>'
                 f'<td class="wk-why">{note}</td></tr>')
    return f"""
<section class="wk-notes wk-recap">
  <div class="wk-notes-title">What happened this week: weather, holidays and events</div>
  <div class="wk-notes-sub">Each line shows how sales on those days came in against the projection locked at the start of the week.</div>
  <table class="wk-table">
    <thead><tr><th>Day</th><th>What</th><th>Sales vs projection</th><th>Detail</th></tr></thead>
    <tbody>{body}</tbody>
  </table>
</section>"""
