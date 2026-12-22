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


GITHUB_REPO = "einsteinpark/knottedschedulingmodel"
ANSWER_WORKFLOW = "attendance_answer.yml"

KIND_CHIP = {"absent": "Did not show up", "early": "Left early", "meal": "Meal break",
             "ot": "Overtime", "late": "Late clock-in"}


def _ask_question(r) -> str:
    k = r["kind"]
    if k == "absent":
        return "Scheduled but never clocked in. What happened?"
    if k == "early":
        return f"{r['detail']}. Was it approved?"
    if k == "meal":
        return f"{r['detail']}. Check the sign-out clipboard — what happened?"
    if k == "ot":
        over = f" ({r['minutes']} min past 8 hours)" if str(r.get("minutes") or "") not in ("", "0") else ""
        return f"{r['detail']}{over}. Was the overtime authorized?"
    return f"{r['detail']}. Was the schedule changed, or is this a late arrival?"


def _ask_options(r) -> list:
    """[(resolution, label, what it does, note saved with it)]"""
    k = r["kind"]
    pts = lambda v: f"{_g(v)} point{'' if v == 1 else 's'}"
    sick = ("sick", "Sick — requested sick pay", "No points · hours come off the sick balance", "")
    if k == "absent":
        return [("callout_proper", "Called out 4+ hours before the shift", pts(att.TYPES["callout_proper"][1]), ""),
                ("callout_short", "Called out less than 4 hours before", pts(att.TYPES["callout_short"][1]), ""),
                ("ncns", "No call, no show", pts(att.TYPES["ncns"][1]), ""),
                sick,
                ("dismissed", "Schedule changed or day off approved", "Not an incident", "schedule changed")]
    if k == "early":
        p = att.EARLY_DEPARTURE_UNDER_HALF if "under half" in r["detail"] else att.TYPES["early_departure"][1]
        return [("dismissed", "Manager approved it or sent them home", "Not an incident", "approved"),
                ("confirmed", "Left without approval", pts(p), ""),
                sick]
    if k == "meal":
        return [("dismissed", "Entry error — the break was taken", "Not an incident · fix the time card in Toast", "entry error"),
                ("dismissed", "The business kept them working", "No points for the employee", "business need"),
                ("confirmed", "It happened and it was the employee's choice", pts(att.TYPES[r["type"]][1]), "")]
    if k == "ot":
        return [("dismissed", "Authorized", "Not an incident", "authorized"),
                ("confirmed", "Not asked for or not approved", pts(att.TYPES["unauth_ot"][1]), "")]
    return [("dismissed", "The schedule had changed", "Not an incident", "schedule changed"),
            ("confirmed", "Late arrival", pts(att.TYPES[r["type"]][1]), "")]


def _ask_html(incidents) -> str:
    pend = sorted([r for r in incidents if r["status"] == "pending"],
                  key=lambda r: (r["date"], r["employee"], r["kind"]))
    if not pend:
        return ('<section class="att att-ask"><h2 class="att-h">Awaiting answer</h2>'
                '<p class="att-note" style="margin-top:0">Nothing is waiting for an answer.</p></section>')
    cards = []
    for r in pend:
        d = date.fromisoformat(r["date"])
        opts = "".join(
            f'<button type="button" class="ask-opt" role="radio" aria-checked="false" '
            f'data-res="{res}" data-note="{_e(note)}"><span class="ask-key">{i}</span>'
            f'<span class="ask-txt"><span class="ask-l">{_e(label)}</span>'
            f'<span class="ask-d">{_e(desc)}</span></span></button>'
            for i, (res, label, desc, note) in enumerate(_ask_options(r), 1))
        cards.append(f"""
  <div class="ask-card" data-id="{_e(r['id'])}">
    <div class="ask-head"><span class="ask-chip">{KIND_CHIP[r['kind']]}</span>
      <span class="ask-who">{_e(r['employee'])}</span>
      <span class="ask-meta">{d:%a} {d:%b} {d.day} · scheduled {_e(r['scheduled'])} · actual {_e(r['actual'])}</span>
      <span class="ask-done" hidden>Submitted · updates in a few minutes</span></div>
    <div class="ask-q">{_e(_ask_question(r))}</div>
    <div class="ask-opts" role="radiogroup" aria-label="Answer for {_e(r['employee'])}">{opts}</div>
    <label class="ask-hours" hidden>Sick hours requested
      <input type="number" min="0.5" max="24" step="0.5" placeholder="scheduled hours"></label>
  </div>""")
    return f"""
<section class="att att-ask" id="att-ask" data-repo="{GITHUB_REPO}" data-workflow="{ANSWER_WORKFLOW}">
  <h2 class="att-h">Awaiting answer <span class="att-count">· {len(pend)} item{'' if len(pend) == 1 else 's'} · no points until answered</span></h2>
  {''.join(cards)}
  <div class="ask-bar">
    <label>Answered by <input type="text" id="ask-by" maxlength="40" placeholder="Your first name" autocomplete="off"></label>
    <button type="button" id="ask-submit" disabled>Submit answers</button>
    <span id="ask-status" role="status"></span>
    <button type="button" id="ask-setup-btn" class="ask-link">Set up this browser</button>
  </div>
  <div class="ask-setup" id="ask-setup" hidden>
    <p><b>One-time setup for this browser.</b> This page is public, so submitting needs an access key.
    Paste the key once; it is kept only in this browser and is sent only to GitHub when you submit.</p>
    <label>Access key <input type="password" id="ask-token" autocomplete="off" spellcheck="false"></label>
    <button type="button" id="ask-token-save">Save key</button>
    <button type="button" id="ask-token-clear" class="ask-link">Forget key</button>
  </div>
  <p class="att-note">Pick one answer per item, then submit. Answers show on this page with the name of
  who answered; reasons are never recorded. An item you skip stays here and in the daily email.</p>
</section>"""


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

    bal_note = ("" if state["have_balances"] else
                " Sick hours remaining shows a dash until starting balances are entered in "
                "<code>data/attendance/sick_balances.csv</code>.")

    tracker = f"""
<header class="masthead">
  <h1>Knotted AD <em>— Attendance</em></h1>
  <div class="sub">As of {_bd(today)} · 7shifts schedule vs Toast time cards · since {_bd(first)}</div>
</header>

{_ask_html(incidents)}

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
/* awaiting-answer cards: one question, pick one option */
section.att-ask { border-left-color: #B9791F; }
.ask-card { border: 1px solid rgba(22,34,27,0.14); border-radius: 10px; padding: 14px 16px; margin: 12px 0;
  background: var(--bg,#FAF3F0); }
.ask-card.is-done { opacity: 0.55; }
.ask-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; font-size: 12.5px; }
.ask-chip { padding: 2px 9px; border-radius: 999px; background: #FBEBCB; color: #583904;
  font-size: 11px; font-weight: 600; white-space: nowrap; }
.ask-who { font-weight: 700; font-size: 14px; color: var(--ink,#16221B); }
.ask-meta { color: var(--ink-soft,#57524C); }
.ask-done { margin-left: auto; font-weight: 600; color: var(--good,#2D6238); }
.ask-q { margin: 8px 0 10px; font-size: 13.5px; color: var(--ink,#16221B); }
.ask-opts { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 8px; }
.ask-opt { display: flex; align-items: flex-start; gap: 10px; text-align: left; font: inherit; cursor: pointer;
  padding: 9px 12px; border: 1px solid rgba(22,34,27,0.22); border-radius: 8px;
  background: var(--card,#fff); color: var(--ink,#16221B); }
.ask-opt:hover { border-color: var(--pine,#2F4B3C); }
.ask-opt[aria-checked="true"] { border-color: var(--pine,#2F4B3C); background: rgba(47,75,60,0.10);
  box-shadow: inset 0 0 0 1px var(--pine,#2F4B3C); }
.ask-key { flex: none; width: 20px; height: 20px; border-radius: 5px; font-size: 11px; font-weight: 600;
  display: inline-flex; align-items: center; justify-content: center;
  background: rgba(22,34,27,0.07); color: var(--ink-soft,#57524C); }
.ask-opt[aria-checked="true"] .ask-key { background: var(--pine,#2F4B3C); color: #fff; }
.ask-txt { display: flex; flex-direction: column; gap: 2px; }
.ask-l { font-size: 13px; font-weight: 600; }
.ask-d { font-size: 11.5px; color: var(--ink-soft,#57524C); }
.ask-hours { display: flex; align-items: center; gap: 8px; margin-top: 10px; font-size: 12.5px; }
.ask-hours[hidden], .ask-setup[hidden], .ask-done[hidden] { display: none; }
.ask-hours input { width: 130px; }
.ask-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 14px; margin-top: 16px; font-size: 12.5px; }
.ask-bar label, .ask-setup label { display: inline-flex; align-items: center; gap: 8px; }
.att-ask input { font: inherit; font-size: 13px; padding: 6px 10px; border: 1px solid rgba(22,34,27,0.25);
  border-radius: 4px; background: var(--card,#fff); color: var(--ink,#16221B); }
#ask-submit, #ask-token-save { font: inherit; font-size: 13px; font-weight: 600; cursor: pointer; padding: 8px 16px;
  border: none; border-radius: 6px; background: var(--pine,#2F4B3C); color: #fff; }
#ask-submit:disabled { background: rgba(22,34,27,0.18); cursor: default; }
#ask-status { color: var(--ink-soft,#57524C); }
#ask-status.is-error { color: var(--bad,#AF3528); font-weight: 600; }
#ask-status.is-ok { color: var(--good,#2D6238); font-weight: 600; }
.ask-link { font: inherit; font-size: 12px; background: none; border: none; padding: 0; cursor: pointer;
  color: var(--ink-soft,#57524C); text-decoration: underline; margin-left: auto; }
.ask-setup { margin-top: 12px; padding: 12px 14px; border-radius: 8px; background: var(--surface,#F4EAE6); font-size: 12.5px; }
.ask-setup p { margin: 0 0 10px; max-width: 760px; line-height: 1.5; }
.ask-setup .ask-link { margin-left: 10px; }
#ask-token { width: 280px; }
@media print { .ask-bar, .ask-setup { display: none; } }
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

(function () {
  var box = document.getElementById('att-ask');
  if (!box) return;
  var KEY = 'knotted_att_key', BY = 'knotted_att_by', SENT = 'knotted_att_sent', HOLD = 45 * 60 * 1000;
  var submit = document.getElementById('ask-submit'), status = document.getElementById('ask-status'),
      setup = document.getElementById('ask-setup'), by = document.getElementById('ask-by'),
      tokenIn = document.getElementById('ask-token');
  var store = { get: function (k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
                set: function (k, v) { try { localStorage.setItem(k, v); } catch (e) {} },
                del: function (k) { try { localStorage.removeItem(k); } catch (e) {} } };
  var cards = [].slice.call(box.querySelectorAll('.ask-card'));
  by.value = store.get(BY) || '';

  function say(text, cls) { status.textContent = text; status.className = cls || ''; }
  function sent() { try { return JSON.parse(store.get(SENT) || '{}'); } catch (e) { return {}; } }
  function markDone(card) {
    card.classList.add('is-done'); card.querySelector('.ask-done').hidden = false;
    [].forEach.call(card.querySelectorAll('button, input'), function (b) { b.disabled = true; });
  }
  function chosen() {
    return cards.filter(function (c) { return !c.classList.contains('is-done') &&
      c.querySelector('.ask-opt[aria-checked="true"]'); });
  }
  function update() {
    var n = chosen().length;
    submit.disabled = !n;
    submit.textContent = n ? 'Submit ' + n + ' answer' + (n === 1 ? '' : 's') : 'Submit answers';
  }

  // answers already sent from this browser stay greyed until the page is rebuilt
  var s = sent(), live = {}, now = Date.now();
  cards.forEach(function (c) {
    var t = s[c.dataset.id];
    if (t && now - t < HOLD) { live[c.dataset.id] = t; markDone(c); }
  });
  store.set(SENT, JSON.stringify(live));

  cards.forEach(function (card) {
    var opts = [].slice.call(card.querySelectorAll('.ask-opt')), hours = card.querySelector('.ask-hours');
    opts.forEach(function (o) {
      o.addEventListener('click', function () {
        var was = o.getAttribute('aria-checked') === 'true';
        opts.forEach(function (x) { x.setAttribute('aria-checked', 'false'); });
        if (!was) o.setAttribute('aria-checked', 'true');
        hours.hidden = !(!was && o.dataset.res === 'sick');
        say(''); update();
      });
    });
  });

  document.getElementById('ask-setup-btn').addEventListener('click', function () { setup.hidden = !setup.hidden; });
  document.getElementById('ask-token-save').addEventListener('click', function () {
    var v = tokenIn.value.trim(); if (!v) return;
    store.set(KEY, v); tokenIn.value = ''; setup.hidden = true; say('Key saved in this browser.', 'is-ok');
  });
  document.getElementById('ask-token-clear').addEventListener('click', function () {
    store.del(KEY); tokenIn.value = ''; say('Key removed from this browser.');
  });

  submit.addEventListener('click', function () {
    var token = store.get(KEY);
    if (!token) { setup.hidden = false; say('Add the access key below, then submit again.', 'is-error'); tokenIn.focus(); return; }
    var picked = chosen(), answers = [], bad = null;
    picked.forEach(function (c) {
      var o = c.querySelector('.ask-opt[aria-checked="true"]'), a = { id: c.dataset.id, resolution: o.dataset.res };
      if (o.dataset.note) a.note = o.dataset.note;
      if (o.dataset.res === 'sick') {
        var h = c.querySelector('.ask-hours input').value.trim();
        if (h) { if (!(+h > 0 && +h <= 24)) bad = c; a.sick_hours = +h; }
      }
      answers.push(a);
    });
    if (bad) { say('Sick hours must be between 0.5 and 24.', 'is-error'); return; }
    store.set(BY, by.value.trim());
    submit.disabled = true; say('Submitting…');
    fetch('https://api.github.com/repos/' + box.dataset.repo + '/actions/workflows/' + box.dataset.workflow + '/dispatches', {
      method: 'POST',
      headers: { 'Accept': 'application/vnd.github+json', 'Authorization': 'Bearer ' + token,
                 'X-GitHub-Api-Version': '2022-11-28', 'Content-Type': 'application/json' },
      body: JSON.stringify({ ref: 'main', inputs: { answers: JSON.stringify(answers), by: by.value.trim() } })
    }).then(function (r) {
      if (r.status === 204) {
        var m = sent(), t = Date.now();
        picked.forEach(function (c) { m[c.dataset.id] = t; markDone(c); });
        store.set(SENT, JSON.stringify(m));
        say(answers.length + ' answer' + (answers.length === 1 ? '' : 's') +
            ' submitted. The page updates in about 3 minutes — refresh then.', 'is-ok');
      } else if (r.status === 401 || r.status === 403 || r.status === 404) {
        say('The access key was not accepted (' + r.status + '). Check it under "Set up this browser".', 'is-error');
      } else {
        say('Could not submit (' + r.status + '). Nothing was recorded — try again.', 'is-error');
      }
      update();
    }).catch(function () { say('Could not reach GitHub. Nothing was recorded — try again.', 'is-error'); update(); });
  });
  update();
})();
"""
