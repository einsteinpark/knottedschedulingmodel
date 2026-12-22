"""
attendance_dashboard.py - tab 6 (attendance tracker) and tab 7 (incident ledger).

Reads data/attendance/ (see attendance.py). Returns ready HTML for both panels,
their tab sub-labels, CSS and the ledger script.
"""
from __future__ import annotations

import html
import json
from datetime import date
from pathlib import Path
from typing import Tuple

import attendance as att

STATUS_LABEL = {
    "auto": "Automatic",
    "confirmed": "Confirmed",
    "pending": "Awaiting answer",
    "unreviewed": "Not reviewed",
    "dismissed": "Not an incident",
}


def _e(s) -> str:
    return html.escape(str(s), quote=True)


def _g(v) -> str:
    return f"{v:g}"


def _bd(d: date) -> str:
    return f"{d:%b} {d.day}, {d.year}"


def _rules_html() -> str:
    rows = "".join(
        f"<tr><td>{_e(label)}</td><td class='num'>{_g(pts)}"
        f"{' (2 if under half the shift was worked)' if key == 'early_departure' else ''}</td>"
        f"<td>{how}</td></tr>"
        for key, (label, pts, _), how in [
            ("late_grace", att.TYPES["late_grace"], "Automatic — logged, not counted as an instance"),
            ("late_minor", att.TYPES["late_minor"], "Automatic"),
            ("late_significant", att.TYPES["late_significant"], "Automatic (exactly 30 min: after a manager confirms)"),
            ("late_major", att.TYPES["late_major"], "After a manager confirms the schedule had not changed"),
            ("late_egregious", att.TYPES["late_egregious"], "After a manager confirms the schedule had not changed"),
            ("early_departure", att.TYPES["early_departure"], "After a manager says it was not approved"),
            ("callout_proper", att.TYPES["callout_proper"], "From the manager's answer about an absence"),
            ("callout_short", att.TYPES["callout_short"], "From the manager's answer about an absence"),
            ("ncns", att.TYPES["ncns"], "From the manager's answer about an absence"),
            ("late_meal", att.TYPES["late_meal"], "After a manager confirms it was real and the employee's choice"),
            ("no_meal_waiver", att.TYPES["no_meal_waiver"], "After a manager confirms it was real and the employee's choice"),
            ("unauth_ot", att.TYPES["unauth_ot"], "After a manager says the overtime was not authorized"),
            ("sick", att.TYPES["sick"], "No points when sick leave covers it; hours come off the balance"),
        ])
    return f"""
<details class="att-rules">
  <summary>How points work</summary>
  <div class="att-scroll"><table class="att-table">
    <thead><tr><th>Incident</th><th class="num">Points</th><th>When it is scored</th></tr></thead>
    <tbody>{rows}</tbody>
  </table></div>
  <p class="att-note">Decay: days 1–{att.FULL_DAYS} count in full, days {att.FULL_DAYS + 1}–{att.HALF_DAYS}
  count half, day {att.HALF_DAYS + 1} onward counts zero and stays on record. Late minutes are the first
  clock-in in Toast against the scheduled start in 7shifts. Anything that needs a person's judgment carries
  no points until a manager answers the daily email. A shift scheduled before 4:00 AM whose time card
  starts at exactly 4:00 AM is not treated as late: Toast records earlier clock-ins as 4:00 AM.</p>
</details>"""


def render_attendance(uploads_dir: Path, today: date = None) -> Tuple[str, str, str, str]:
    """-> (tracker_html, ledger_html, tracker_tab_label, ledger_tab_label)."""
    state = att.load(Path(uploads_dir), today=today)
    people, incidents, today = state["people"], state["incidents"], state["today"]
    if not people:
        return "", "", "", ""

    active = sorted([p for p in people if p["active"]],
                    key=lambda p: (-p["points_current"], -p["instances_current"], p["employee"].lower()))
    former = sorted([p for p in people if not p["active"]], key=lambda p: p["employee"].lower())
    first = date.fromisoformat(state["first_day"]) if state["first_day"] else today

    def name_cell(p):
        return (f'<td class="att-name"><a href="#" class="att-open" data-emp="{_e(p["emp_id"])}">'
                f'{_e(p["employee"])}</a></td>')

    def current_rows(ps):
        out = []
        for p in ps:
            rem = "—" if p["sick_remaining"] is None else f'{p["sick_remaining"]:.1f}'
            pend = f'<span class="att-pill pending">{p["pending"]}</span>' if p["pending"] else "0"
            out.append(
                f'<tr>{name_cell(p)}<td class="num strong">{_g(p["points_current"])}</td>'
                f'<td class="num">{p["instances_current"]}</td><td class="num">{p["sick_callouts"]}</td>'
                f'<td class="num">{_g(p["sick_used"])}</td><td class="num">{rem}</td>'
                f'<td class="num">{pend}</td></tr>')
        return "".join(out)

    def lifetime_rows(ps):
        return "".join(
            f'<tr>{name_cell(p)}<td class="num strong">{_g(p["points_lifetime"])}</td>'
            f'<td class="num">{p["instances_lifetime"]}</td></tr>' for p in ps)

    cur_head = ('<thead><tr><th>Name</th><th class="num">Total points (current)</th>'
                '<th class="num">Attendance instances</th><th class="num">Sick call-outs</th>'
                '<th class="num">Sick hours used</th><th class="num">Sick hours remaining</th>'
                '<th class="num">Awaiting answer</th></tr></thead>')
    life_head = ('<thead><tr><th>Name</th><th class="num">Lifetime points</th>'
                 '<th class="num">Lifetime attendance instances</th></tr></thead>')

    former_html = ""
    if former:
        former_html = f"""
<details class="att-rules">
  <summary>No longer on the roster ({len(former)})</summary>
  <div class="att-scroll"><table class="att-table">{cur_head}<tbody>{current_rows(former)}</tbody></table></div>
  <div class="att-scroll"><table class="att-table att-life">{life_head}<tbody>{lifetime_rows(former)}</tbody></table></div>
</details>"""

    tot_points = sum(p["points_current"] for p in active)
    tot_inst = sum(p["instances_current"] for p in active)
    tot_pending = sum(p["pending"] for p in active)
    bal_note = ("" if state["have_balances"] else
                " Sick hours remaining shows a dash until starting balances are entered in "
                "<code>data/attendance/sick_balances.csv</code>.")

    tracker = f"""
<header class="masthead">
  <h1>Knotted AD <em>— Attendance</em></h1>
  <div class="sub">As of {_bd(today)} · 7shifts schedule vs Toast time cards · since {_bd(first)}</div>
</header>

<section class="summary">
  <div class="col"><div class="k">Team members</div><div class="v">{len(active)}</div>
    <div class="meta">in both 7shifts and Toast</div></div>
  <div class="col"><div class="k">Points on the books</div><div class="v">{_g(round(tot_points, 2))}</div>
    <div class="meta">current, after decay</div></div>
  <div class="col"><div class="k">Attendance instances</div><div class="v">{tot_inst}</div>
    <div class="meta">last {att.HALF_DAYS} days</div></div>
  <div class="col"><div class="k">Awaiting answer</div><div class="v">{tot_pending}</div>
    <div class="meta">no points until a manager answers</div></div>
</section>

<section class="att">
  <h2 class="att-h">Current standing</h2>
  <div class="att-scroll"><table class="att-table">{cur_head}<tbody>{current_rows(active)}</tbody></table></div>
  <h2 class="att-h att-h-sub">Lifetime</h2>
  <div class="att-scroll"><table class="att-table att-life">{life_head}<tbody>{lifetime_rows(active)}</tbody></table></div>
  <p class="att-note">Current counts the last {att.HALF_DAYS} days, with points after decay. Lifetime counts
  every scored incident at its original value. Sick call-outs and sick hours used are for {today.year}.{bal_note}
  Select a name to open that person's ledger.</p>
</section>
{_rules_html()}
{former_html}
"""

    # ---- ledger ----
    names = {p["emp_id"]: p["employee"] for p in people}
    rows = []
    for r in incidents:
        note = ""
        if r["resolution"]:
            note = att.RESOLUTIONS.get(r["resolution"], r["resolution"])
            if r["note"]:
                note += " — " + r["note"]
            if r["answered_by"]:
                note += f" ({r['answered_by']}, {r['answered_on']})"
        rows.append([r["date"], r["emp_id"], r["type"], r["detail"], r["scheduled"], r["actual"],
                     r["points"], r["current"], r["status"], note, r["sick_hours"],
                     1 if r["age"] <= att.HALF_DAYS else 0])
    payload = {
        "rows": rows, "names": names,
        "types": {k: [v[0], v[1], 1 if v[2] else 0] for k, v in att.TYPES.items()},
        "order": att.TYPE_ORDER, "status": STATUS_LABEL, "half": att.HALF_DAYS,
    }
    blob = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    opts = "".join(f'<option value="{_e(p["emp_id"])}">{_e(p["employee"])}'
                   f'{"" if p["active"] else " (former)"}</option>'
                   for p in sorted(people, key=lambda p: (not p["active"], p["employee"].lower())))
    type_opts = "".join(f'<option value="{k}">{_e(att.TYPES[k][0])}</option>' for k in att.TYPE_ORDER)
    status_opts = "".join(f'<option value="{k}">{_e(v)}</option>' for k, v in STATUS_LABEL.items())
    n_scored = len([r for r in incidents if r["counts"]])

    ledger = f"""
<header class="masthead">
  <h1>Knotted AD <em>— Incident Ledger</em></h1>
  <div class="sub">Every incident on record · {_bd(first)} to {_bd(today)} · {n_scored} scored</div>
</header>

<section class="att">
  <div class="att-filters">
    <label>Employee <select id="att-f-emp"><option value="">Everyone</option>{opts}</select></label>
    <label>Type <select id="att-f-type"><option value="">All types</option>{type_opts}</select></label>
    <label>Status <select id="att-f-status"><option value="">Any status</option>{status_opts}</select></label>
    <label>Period <select id="att-f-period"><option value="all">All time</option>
      <option value="cur">Current (last {att.HALF_DAYS} days)</option></select></label>
    <label class="att-check"><input type="checkbox" id="att-f-grace"> Show grace (1–5 min)</label>
    <button type="button" id="att-reset">Reset</button>
  </div>

  <h2 class="att-h" id="att-sum-title">Totals by incident type — everyone</h2>
  <div class="att-scroll"><table class="att-table" id="att-summary">
    <thead><tr><th>Incident type</th><th class="num">Points each</th>
      <th class="num">Current count</th><th class="num">Current points</th>
      <th class="num">Historical count</th><th class="num">Lifetime points</th></tr></thead>
    <tbody></tbody>
  </table></div>

  <h2 class="att-h att-h-sub">Line by line <span class="att-count" id="att-count"></span></h2>
  <div class="att-scroll"><table class="att-table att-ledger" id="att-ledger">
    <thead><tr><th>Date</th><th>Employee</th><th>Incident</th><th>Scheduled (7shifts)</th>
      <th>Actual (Toast)</th><th class="num">Points</th><th class="num">Counting now</th>
      <th>Status</th></tr></thead>
    <tbody></tbody>
  </table></div>
  <button type="button" id="att-more" hidden>Show more</button>
  <p class="att-note">"Points" is the original value; "counting now" is after decay. "Awaiting answer" and
  "Not reviewed" lines carry no points: they need a manager's answer (absences, leaving early, meal-break
  findings, overtime, clock-ins 30 or more minutes after the scheduled start). "Not reviewed" lines are from
  before the daily review began on {_bd(att.REVIEW_START)}.</p>
</section>
<script type="application/json" id="att-data">{blob}</script>
"""
    return (tracker, ledger, f"{len(active)} team members", f"{n_scored} scored incidents")


ATTENDANCE_CSS = """
/* ---------------- Attendance tabs ---------------- */
/* tabs 6-7 are the people side of the dashboard: pine instead of terracotta */
.tab-btn.tab-labor { background: rgba(47,75,60,0.10); margin-left: 4px; }
.tab-btn.tab-labor:hover { background: rgba(47,75,60,0.16); }
.tab-btn.tab-labor .tab-title { color: var(--pine,#2F4B3C); }
.tab-btn.tab-labor .tab-num { color: var(--pine,#2F4B3C); }
.tab-btn.tab-labor.active { background: var(--pine,#2F4B3C); }
.tab-btn.tab-labor.active .tab-title, .tab-btn.tab-labor.active .tab-num { color: var(--on-dark,#F9F0EA); }
section.att { background: var(--card,#fff); border: 1px solid rgba(22,34,27,0.12);
  border-left: 3px solid var(--terracotta,#BF3A2B); border-radius: 6px; padding: 18px 20px; margin: 18px 0; }
.att-h { font-family: var(--label,'Inter',sans-serif); font-size: 12px; font-weight: 600;
  letter-spacing: 0.08em; text-transform: uppercase; color: var(--terracotta,#BF3A2B); margin: 0 0 10px; }
.att-h-sub { margin-top: 26px; }
.att-scroll { overflow-x: auto; }
table.att-table { border-collapse: collapse; width: 100%; font-size: 13px; }
table.att-table th { text-align: left; padding: 8px 10px; font-size: 11px; font-weight: 600;
  letter-spacing: 0.04em; text-transform: uppercase; color: var(--ink-soft,#57524C);
  border-bottom: 2px solid var(--ink,#16221B); white-space: nowrap; }
table.att-table td { padding: 8px 10px; border-bottom: 1px solid var(--rule,#EDDFD9); vertical-align: top; }
table.att-table th.num, table.att-table td.num { text-align: right; font-variant-numeric: tabular-nums; }
table.att-table td.strong { font-weight: 700; }
table.att-table tbody tr:hover { background: rgba(22,34,27,0.03); }
table.att-life { max-width: 620px; }
.att-name a { color: var(--ink,#16221B); font-weight: 600; text-decoration: none;
  border-bottom: 1px dotted var(--ink-soft,#57524C); }
.att-name a:hover { color: var(--terracotta,#BF3A2B); }
.att-note { margin: 12px 0 0; font-size: 12px; line-height: 1.55; color: var(--ink-soft,#57524C); max-width: 980px; }
.att-note code { font-size: 11.5px; }
details.att-rules { background: var(--card,#fff); border: 1px solid rgba(22,34,27,0.12);
  border-radius: 6px; padding: 12px 20px; margin: 14px 0; }
details.att-rules summary { cursor: pointer; font-weight: 600; font-size: 13px; }
details.att-rules[open] summary { margin-bottom: 10px; }
.att-filters { display: flex; flex-wrap: wrap; gap: 10px 16px; align-items: end; margin-bottom: 20px; }
.att-filters label { display: flex; flex-direction: column; gap: 4px; font-size: 11px; font-weight: 600;
  letter-spacing: 0.04em; text-transform: uppercase; color: var(--ink-soft,#57524C); }
.att-filters label.att-check { flex-direction: row; align-items: center; gap: 6px; text-transform: none;
  letter-spacing: 0; font-size: 12.5px; font-weight: 500; padding-bottom: 7px; }
.att-filters select, .att-filters button, #att-more { font: inherit; font-size: 13px; font-weight: 500;
  letter-spacing: 0; text-transform: none; padding: 6px 10px; border: 1px solid rgba(22,34,27,0.25);
  border-radius: 4px; background: var(--card,#fff); color: var(--ink,#16221B); }
.att-filters button, #att-more { cursor: pointer; }
.att-filters button:hover, #att-more:hover { background: var(--surface,#F4EAE6); }
#att-more { margin-top: 12px; }
.att-count { font-weight: 500; letter-spacing: 0; text-transform: none; color: var(--ink-soft,#57524C); margin-left: 8px; }
.att-pill { display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 600;
  white-space: nowrap; background: rgba(22,34,27,0.07); color: var(--ink-soft,#57524C); }
.att-pill.pending { background: #FBEBCB; color: #583904; }
.att-pill.confirmed { background: rgba(47,75,60,0.14); color: #1D4026; }
.att-pill.dismissed, .att-pill.unreviewed { background: transparent; border: 1px solid rgba(22,34,27,0.2); }
table.att-ledger td.att-detail { min-width: 220px; }
table.att-ledger .att-sub { display: block; color: var(--ink-soft,#57524C); font-size: 12px; margin-top: 2px; }
table.att-ledger tr.is-off td { color: var(--ink-soft,#57524C); }
table.att-ledger td.att-when { white-space: nowrap; }
#att-summary tbody tr { cursor: pointer; }
#att-summary tbody tr.is-zero td { color: var(--ink-hint,#69635D); }
#att-summary tbody tr.is-total td { font-weight: 700; border-top: 2px solid var(--ink,#16221B); cursor: default; }
@media print { .att-filters, #att-more { display: none; } }
"""

ATTENDANCE_JS = r"""
(function () {
  var el = document.getElementById('att-data');
  if (!el) return;
  var D = JSON.parse(el.textContent), PAGE = 200, shown = PAGE;
  var fEmp = document.getElementById('att-f-emp'), fType = document.getElementById('att-f-type'),
      fStatus = document.getElementById('att-f-status'), fPeriod = document.getElementById('att-f-period'),
      fGrace = document.getElementById('att-f-grace'), more = document.getElementById('att-more');
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }
  function num(v) { return (Math.round(v * 100) / 100).toString(); }
  function day(s) { var p = s.split('-'); return new Date(+p[0], p[1] - 1, +p[2]).toLocaleDateString('en-US',
    { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' }); }
  function scored(r) { return (r[8] === 'auto' || r[8] === 'confirmed'); }

  function summary() {
    var emp = fEmp.value, by = {}, pend = [0, 0];
    D.rows.forEach(function (r) {
      if (emp && r[1] !== emp) return;
      if (r[8] === 'pending' || r[8] === 'unreviewed') { pend[1]++; if (r[11]) pend[0]++; return; }
      if (!scored(r)) return;
      var t = by[r[2]] || (by[r[2]] = [0, 0, 0, 0]);
      if (r[11]) { t[0]++; t[1] += r[7]; }
      t[2]++; t[3] += r[6];
    });
    var html = '', tot = [0, 0, 0, 0];
    D.order.forEach(function (k) {
      if (k === 'absence') return;
      var t = by[k] || [0, 0, 0, 0], ty = D.types[k];
      if (ty[2]) { for (var i = 0; i < 4; i++) tot[i] += t[i]; }
      html += '<tr data-type="' + k + '" class="' + (t[2] ? '' : 'is-zero') + '"><td>' + esc(ty[0]) +
        '</td><td class="num">' + num(ty[1]) + '</td><td class="num">' + t[0] + '</td><td class="num">' +
        num(t[1]) + '</td><td class="num">' + t[2] + '</td><td class="num">' + num(t[3]) + '</td></tr>';
    });
    html += '<tr class="is-total"><td>Attendance instances (excludes grace and sick)</td><td></td><td class="num">' +
      tot[0] + '</td><td class="num">' + num(tot[1]) + '</td><td class="num">' + tot[2] +
      '</td><td class="num">' + num(tot[3]) + '</td></tr>';
    html += '<tr data-status="open" class="' + (pend[1] ? '' : 'is-zero') +
      '"><td>Awaiting answer or not reviewed (no points)</td><td></td><td class="num">' + pend[0] +
      '</td><td class="num">—</td><td class="num">' + pend[1] + '</td><td class="num">—</td></tr>';
    document.querySelector('#att-summary tbody').innerHTML = html;
    document.getElementById('att-sum-title').textContent =
      'Totals by incident type — ' + (emp ? D.names[emp] : 'everyone');
  }

  function ledger() {
    var emp = fEmp.value, type = fType.value, st = fStatus.value, cur = fPeriod.value === 'cur';
    var rows = D.rows.filter(function (r) {
      if (emp && r[1] !== emp) return false;
      if (type ? r[2] !== type : (r[2] === 'late_grace' && !fGrace.checked)) return false;
      if (st === 'open' ? !(r[8] === 'pending' || r[8] === 'unreviewed') : (st && r[8] !== st)) return false;
      if (cur && !r[11]) return false;
      return true;
    });
    var html = rows.slice(0, shown).map(function (r) {
      var off = !scored(r), pts = off ? '—' : num(r[6]), now = off ? '—' : num(r[7]);
      var note = r[9] ? '<span class="att-sub">' + esc(r[9]) + '</span>' : '';
      var sick = (r[2] === 'sick' && r[10]) ? ' · ' + esc(r[10]) + ' h sick leave' : '';
      return '<tr class="' + (off ? 'is-off' : '') + '"><td class="att-when">' + day(r[0]) + '</td><td>' +
        esc(D.names[r[1]] || '') + '</td><td class="att-detail">' + esc(D.types[r[2]][0]) + sick +
        '<span class="att-sub">' + esc(r[3]) + '</span></td><td class="att-when">' + esc(r[4]) +
        '</td><td class="att-when">' + esc(r[5]) + '</td><td class="num">' + pts + '</td><td class="num">' + now +
        '</td><td><span class="att-pill ' + r[8] + '">' + esc(D.status[r[8]] || r[8]) + '</span>' + note + '</td></tr>';
    }).join('');
    document.querySelector('#att-ledger tbody').innerHTML = html ||
      '<tr><td colspan="8">Nothing matches these filters.</td></tr>';
    document.getElementById('att-count').textContent = '· ' + Math.min(shown, rows.length) + ' of ' + rows.length + ' lines';
    more.hidden = rows.length <= shown;
  }
  function refresh() { shown = PAGE; summary(); ledger(); }

  [fEmp, fType, fStatus, fPeriod, fGrace].forEach(function (f) { f.addEventListener('change', refresh); });
  more.addEventListener('click', function () { shown += PAGE; ledger(); });
  document.getElementById('att-reset').addEventListener('click', function () {
    fEmp.value = ''; fType.value = ''; fStatus.value = ''; fPeriod.value = 'all'; fGrace.checked = false; refresh();
  });
  document.querySelector('#att-summary tbody').addEventListener('click', function (ev) {
    var tr = ev.target.closest('tr'); if (!tr) return;
    if (tr.dataset.type) { fType.value = tr.dataset.type; fStatus.value = ''; }
    else if (tr.dataset.status) { fType.value = ''; fStatus.value = ''; fStatusOpen(); return; }
    else return;
    shown = PAGE; ledger();
  });
  function fStatusOpen() {
    if (!fStatus.querySelector('option[value="open"]')) {
      var o = document.createElement('option'); o.value = 'open'; o.textContent = 'Awaiting answer or not reviewed';
      fStatus.appendChild(o);
    }
    fStatus.value = 'open'; shown = PAGE; ledger();
  }
  document.querySelectorAll('a.att-open').forEach(function (a) {
    a.addEventListener('click', function (ev) {
      ev.preventDefault();
      fEmp.value = a.dataset.emp; fType.value = ''; fStatus.value = ''; fPeriod.value = 'all'; refresh();
      var btn = document.querySelector('.tab-btn[data-tab="ledger"]'); if (btn) btn.click();
    });
  });
  refresh();
})();
"""
