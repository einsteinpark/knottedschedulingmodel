"""
attendance.py - attendance points for Knotted Arts District.

Compares the 7shifts schedule with Toast time cards (through the labor audit
engine in labor_audit.py) and keeps three things under data/attendance/:

  shifts.csv      one row per scheduled shift of a person who exists in BOTH
                  systems: scheduled vs actual, minutes late, left early, absent,
                  the audit's meal-break and overtime findings
  incidents.csv   the points ledger, rebuilt from shifts.csv + responses.csv
  responses.csv   what a manager answered about an incident (reply-all to the
                  daily email, recorded with `python attendance.py answer ...`)

Only lateness under 30 minutes is scored automatically. Everything that needs a
person's judgment - an absence, leaving early, a meal-break finding, overtime, a
"late" of 30+ minutes that may really be a schedule change - is listed as
awaiting an answer and carries no points until a manager answers.

Decay: days 1-90 full points, days 91-180 half, day 181+ zero (stays on record).

  python attendance.py sync [--from YYYY-MM-DD]   pull + rebuild (needs API secrets)
  python attendance.py rebuild                    rebuild ledger from the CSVs
  python attendance.py daily-email [--date D]     write the daily email files
  python attendance.py weekly-email [--week MON]  write the weekly check files
  python attendance.py answer ID RESOLUTION [--sick-hours N] [--note ..] [--by ..]
  python attendance.py payroll ID submitted|verified|not_submitted
  python attendance.py open                       list what still awaits an answer
"""
from __future__ import annotations

import csv
import hashlib
import html
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
LOCATION_NAME = "Cafe Knotted — Arts District"
LOCATION_SHORT = "AD"

# ---------------------------------------------------------------- point table
# key: (label, points, counts as an attendance instance)
TYPES = {
    "late_grace":       ("Grace (1–5 min late)", 0.0, False),
    "late_minor":       ("Minor late (6–15 min)", 0.5, True),
    "late_significant": ("Significant late (16–30 min)", 1.0, True),
    "late_major":       ("Major late (31–60 min)", 2.0, True),
    "late_egregious":   ("Egregious late (61+ min, worked the shift)", 3.0, True),
    "early_departure":  ("Early departure (no manager approval)", 1.0, True),
    "callout_proper":   ("Call-out, proper notice (4+ hours)", 2.0, True),
    "callout_short":    ("Call-out, short notice (under 4 hours)", 3.0, True),
    "ncns":             ("No-call / no-show", 5.0, True),
    "late_meal":        ("Late meal (not started by end of 5th hour)", 1.0, True),
    "no_meal_waiver":   ("Past 6 hours, no meal (waiver shift)", 1.0, True),
    "unauth_ot":        ("Unauthorized overtime", 1.0, True),
    "sick":             ("Sick call-out (sick leave)", 0.0, False),
    "absence":          ("Absent — did not clock in", 0.0, False),
}
TYPE_ORDER = list(TYPES)
# An absence is only raised for someone who clocked in at least once in the
# three weeks before it. People who are scheduled but never punch (salaried, or
# not on the time clock) would otherwise be an "absence" every single day.
CLOCK_USER_DAYS = 21
# A "late" of this many minutes or more is confirmed with a manager before it
# is scored: in the history most of them are exact 30 / 60 / 120 minute offsets,
# which is a changed schedule or a hand-entered time card, not a late arrival.
ASK_LATE_MIN = 30
# Toast shows a clock-in before its 4:00 AM day start as exactly 4:00 AM, so a
# 3:00 AM shift always looks 60 minutes late. That is never raised as lateness.
TOAST_DAY_START = "4:00 AM"
EARLY_DEPARTURE_UNDER_HALF = 2.0          # left before working half the shift

FULL_DAYS, HALF_DAYS = 90, 180

# The daily review email starts with this day. Findings from before it that need
# a manager's judgment were never asked about: they are kept, marked "not
# reviewed", and carry no points.
REVIEW_START = date(2026, 12, 21)

# What a manager can answer, per kind of finding.
RESOLUTIONS = {
    "confirmed":      "Confirmed",
    "dismissed":      "Not an incident",
    "callout_proper": "Call-out, proper notice",
    "callout_short":  "Call-out, short notice",
    "ncns":           "No-call / no-show",
    "sick":           "Sick leave",
}
ALLOWED = {
    "late":   {"confirmed", "dismissed"},
    "early":  {"confirmed", "dismissed", "sick"},
    "absent": {"callout_proper", "callout_short", "ncns", "sick", "dismissed"},
    "meal":   {"confirmed", "dismissed"},
    "ot":     {"confirmed", "dismissed"},
}

# Sick leave going forward (owner: "standard LA City, LA County and CA state
# rates"). 1 hour per 30 hours worked is the rate in all three. The cap and the
# yearly use limit are settings here - worth confirming with payroll.
SICK_ACCRUAL_HOURS_WORKED = 30.0
SICK_BALANCE_CAP = 80.0
SICK_USE_PER_YEAR = 48.0

SHIFT_COLS = ["date", "emp_id", "employee", "n", "scheduled", "actual", "sched_hrs",
              "worked_hrs", "late_min", "early_out_min", "no_show", "open", "mbp", "ot"]
INCIDENT_COLS = ["id", "date", "emp_id", "employee", "kind", "type", "detail",
                 "scheduled", "actual", "minutes", "points", "status", "resolution",
                 "sick_hours", "note", "answered_by", "answered_on", "payroll"]
RESPONSE_COLS = ["incident_id", "resolution", "sick_hours", "note", "answered_by",
                 "answered_on", "payroll"]
ROSTER_COLS = ["emp_id", "employee", "active"]
HOURS_COLS = ["date", "emp_id", "hours"]
BALANCE_COLS = ["employee", "as_of", "balance_hours"]


def att_dir(data_dir: Path) -> Path:
    d = Path(data_dir) / "attendance"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _read(path: Path) -> list:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _write(path: Path, cols: list, rows: list) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def _num(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def emp_id_for(toast_guid: str) -> str:
    """Short stable id. The Toast guid itself never goes into the repository."""
    return hashlib.sha1(("knotted-ad:" + toast_guid).encode()).hexdigest()[:6]


# ------------------------------------------------------------------- decay
def decay_factor(incident_day: date, today: date) -> float:
    age = (today - incident_day).days
    if age <= FULL_DAYS:
        return 1.0
    if age <= HALF_DAYS:
        return 0.5
    return 0.0


def late_type(minutes: int):
    if minutes <= 0:
        return None
    if minutes <= 5:
        return "late_grace"
    if minutes <= 15:
        return "late_minor"
    if minutes <= 30:
        return "late_significant"
    if minutes <= 60:
        return "late_major"
    return "late_egregious"


# ------------------------------------------------------------------- sync
def _match_people(la, toast_emps: dict, ss_users: dict, entries: list):
    """Toast employee records <-> 7shifts users, one PERSON per 7shifts user.

    A person can have more than one Toast employee record (removed and re-added,
    or a second record created later). The audit's matcher is one-to-one, so the
    extra record - sometimes the one they actually clock in on - would be left
    out and every scheduled shift would look like an absence. Here the matcher
    runs repeatedly, current records first: every record that matches a 7shifts
    user already taken is folded into that person, and its time cards are
    re-pointed to them."""
    owner, alias = {}, {}
    pools = [{g: e for g, e in toast_emps.items() if not e.get("deleted")},
             {g: e for g, e in toast_emps.items() if e.get("deleted")}]
    for pool in pools:
        remaining = dict(pool)
        while remaining:
            fwd, _ = la.build_email_map(remaining, ss_users)
            if not fwd:
                break
            for tg, uid in fwd.items():
                if uid in owner:
                    alias[tg] = owner[uid]
                else:
                    owner[uid] = tg
                remaining.pop(tg)
    for e in entries:
        ref = e.get("employeeReference") or {}
        if ref.get("guid") in alias:
            ref["guid"] = alias[ref["guid"]]
    fwd = {tg: uid for uid, tg in owner.items()}
    people = {tg: toast_emps[tg] for tg in fwd}
    return people, fwd, owner, len(alias)


def sync(data_dir: Path, start: date, end: date, report_days: int = 8) -> dict:
    """Pull 7shifts + Toast for start..end, replace those days in shifts.csv and
    hours.csv, save the audit report for the last `report_days` days, rebuild the
    ledger. Prints nothing about people."""
    import os
    import labor_audit as la

    data_dir = Path(data_dir)
    out = att_dir(data_dir)
    start = start - timedelta(days=start.weekday())      # whole workweeks (weekly OT)

    guid = la.env("TOAST_RESTAURANT_GUID")
    ss_loc = la.env("SEVENSHIFTS_LOCATION_ID")
    company = la.env("SEVENSHIFTS_COMPANY_ID")

    token = la.toast_token()
    toast_emps = la.toast_employees(token, guid)
    entries = la.toast_time_entries_range(token, guid, start, end)
    ss_users = la.sevenshifts_users(company)
    shifts = la.sevenshifts_shifts_range(company, ss_loc, start, end)

    people, fwd, rev, n_folded = _match_people(la, toast_emps, ss_users, entries)
    idx = la.build_index(entries, shifts)

    # roster: everyone who exists in both systems
    roster = []
    for tg, uid in fwd.items():
        active = (not people[tg].get("deleted")) and ss_users[uid].get("active", True)
        roster.append({"emp_id": emp_id_for(tg), "employee": people[tg]["name"],
                       "active": "1" if active else "0"})
    roster.sort(key=lambda r: r["employee"].lower())
    new_shifts, reports = [], {}
    d = start
    while d <= end:
        rep, facts = la.audit_day_from_index(LOCATION_NAME, LOCATION_SHORT, d, people, fwd, rev, idx)
        if (end - d).days < report_days:
            reports[d] = rep
        seen = {}
        for f in sorted(facts, key=lambda f: (f["employee"], f["sched_start"])):
            eid = emp_id_for(f["guid"])
            seen[eid] = seen.get(eid, 0) + 1
            new_shifts.append({
                "date": f["date"], "emp_id": eid, "employee": f["employee"], "n": seen[eid],
                "scheduled": f["scheduled"], "actual": f["actual"],
                "sched_hrs": f["sched_hrs"] if f["sched_hrs"] is not None else "",
                "worked_hrs": f["worked_hrs"], "late_min": f["late_min"],
                "early_out_min": f["early_out_min"],
                "no_show": "1" if f["no_show"] else "0", "open": "1" if f["open"] else "0",
                "mbp": " | ".join(f["mbp"]), "ot": " | ".join(f["ot"]),
            })
        d += timedelta(days=1)

    # hours worked per matched person per day (sick-leave accrual)
    hours = {}
    for day, day_entries in idx["entries"].items():
        if not (start <= day <= end):
            continue
        for e in day_entries:
            tg = (e.get("employeeReference") or {}).get("guid")
            ci, co = la.parse_ts(e.get("inDate")), la.parse_ts(e.get("outDate"))
            if tg not in fwd or not (ci and co):
                continue
            unpaid = sum(b["minutes"] for b in la.parse_breaks(ci, e.get("breaks")) if not b["paid"]) / 60.0
            k = (day.isoformat(), emp_id_for(tg))
            hours[k] = hours.get(k, 0.0) + max(la.hours_between(ci, co) - unpaid, 0.0)

    lo, hi = start.isoformat(), end.isoformat()
    kept = [r for r in _read(out / "shifts.csv") if not (lo <= r["date"] <= hi)]
    all_shifts = sorted(kept + new_shifts, key=lambda r: (r["date"], r["employee"], str(r["n"])))
    _write(out / "shifts.csv", SHIFT_COLS, all_shifts)

    kept_h = [r for r in _read(out / "hours.csv") if not (lo <= r["date"] <= hi)]
    new_h = [{"date": k[0], "emp_id": k[1], "hours": round(v, 2)} for k, v in hours.items()]
    _write(out / "hours.csv", HOURS_COLS, sorted(kept_h + new_h, key=lambda r: (r["date"], r["emp_id"])))

    # keep people who have history but are no longer matched (left both systems)
    known = {r["emp_id"] for r in roster}
    with_history = {r["emp_id"] for r in all_shifts}
    for r in _read(out / "roster.csv"):
        if r["emp_id"] not in known and r["emp_id"] in with_history:
            roster.append({"emp_id": r["emp_id"], "employee": r["employee"], "active": "0"})
    _write(out / "roster.csv", ROSTER_COLS, roster)

    (out / "audit").mkdir(exist_ok=True)
    now = datetime.now(la.TZ).isoformat(timespec="seconds")
    for day, rep in reports.items():
        (out / "audit" / f"report_{day.isoformat()}.json").write_text(json.dumps(
            {"audit_date": day.isoformat(), "generated_at": now, "locations": [rep]},
            indent=1, ensure_ascii=False), encoding="utf-8")

    for p in ("responses.csv", "sick_balances.csv"):
        if not (out / p).exists():
            _write(out / p, RESPONSE_COLS if p == "responses.csv" else BALANCE_COLS, [])

    n_inc = len(rebuild(data_dir))
    return {"range": [lo, hi], "toast_employees": len(toast_emps), "matched": len(fwd),
            "extra_records_folded": n_folded,
            "time_entries": len(entries), "scheduled_shifts": len(shifts),
            "shift_rows": len(new_shifts), "incidents": n_inc}


# ------------------------------------------------------------------ ledger
def _meal_type(msg: str):
    if "waiver void" in msg:
        return "no_meal_waiver"
    if "meal break started at hour" in msg or "no compliant 30-min unpaid meal" in msg:
        return "late_meal"
    return None            # short meal / second meal: in the audit email, not a point type


def _before_day_start(scheduled: str) -> bool:
    """True when the scheduled start is between midnight and 4:00 AM."""
    start = scheduled.split("–")[0].strip()
    try:
        hour = int(start.split(":")[0])
    except ValueError:
        return False
    return start.endswith("AM") and (hour == 12 or hour < 4)


def rebuild(data_dir: Path) -> list:
    """shifts.csv + responses.csv -> incidents.csv."""
    out = att_dir(Path(data_dir))
    answers = {r["incident_id"]: r for r in _read(out / "responses.csv")}
    rows = []
    punched = {}
    for h in _read(out / "hours.csv"):
        punched.setdefault(h["emp_id"], []).append(h["date"])

    def uses_clock(emp_id, day):
        lo = (date.fromisoformat(day) - timedelta(days=CLOCK_USER_DAYS)).isoformat()
        return any(lo <= d < day for d in punched.get(emp_id, ()))

    def add(s, kind, typ, detail, minutes="", default_status="pending", points=None):
        base = f"{s['date'].replace('-', '')}-{s['emp_id']}-{kind}"
        iid = base if str(s.get("n", "1")) in ("1", "") else f"{base}-{s['n']}"
        a = answers.get(iid)
        label, pts, _ = TYPES[typ]
        if points is not None:
            pts = points
        status, res = default_status, ""
        sick_hours, note, by, on, payroll = "", "", "", "", ""
        if a and a.get("resolution") in ALLOWED[kind]:
            res = a["resolution"]
            note, by, on = a.get("note", ""), a.get("answered_by", ""), a.get("answered_on", "")
            payroll = a.get("payroll", "")
            if res == "dismissed":
                status, pts = "dismissed", 0.0
            elif res == "sick":
                status, typ, pts = "confirmed", "sick", 0.0
                sick_hours = a.get("sick_hours") or s.get("sched_hrs") or ""
                if kind == "early" and not a.get("sick_hours"):
                    sick_hours = round(max(_num(s.get("sched_hrs")) - _num(s.get("worked_hrs")), 0.0), 2)
            elif res in ("callout_proper", "callout_short", "ncns"):
                status, typ, pts = "confirmed", res, TYPES[res][1]
            else:
                status = "confirmed"
        elif default_status == "pending":
            pts = 0.0
            if s["date"] < REVIEW_START.isoformat():
                status = "unreviewed"
        rows.append({
            "id": iid, "date": s["date"], "emp_id": s["emp_id"], "employee": s["employee"],
            "kind": kind, "type": typ, "detail": detail, "scheduled": s["scheduled"],
            "actual": s["actual"], "minutes": minutes, "points": pts, "status": status,
            "resolution": res, "sick_hours": sick_hours, "note": note,
            "answered_by": by, "answered_on": on, "payroll": payroll,
        })

    for s in _read(out / "shifts.csv"):
        if not s.get("emp_id"):
            continue
        if s["no_show"] == "1":
            if uses_clock(s["emp_id"], s["date"]):
                add(s, "absent", "absence", "Scheduled, no clock-in")
            continue
        late = int(_num(s["late_min"]))
        lt = late_type(late)
        if lt and s["actual"].startswith(TOAST_DAY_START + "–") and _before_day_start(s["scheduled"]):
            lt = None
        if lt:
            add(s, "late", lt, f"Clocked in {late} min after scheduled start", minutes=late,
                default_status="pending" if late >= ASK_LATE_MIN else "auto")
        early = int(_num(s["early_out_min"]))
        if early:
            under_half = _num(s["sched_hrs"]) > 0 and _num(s["worked_hrs"]) < _num(s["sched_hrs"]) / 2
            add(s, "early", "early_departure",
                f"Clocked out {early} min before scheduled end"
                + (" — worked under half the shift" if under_half else ""),
                minutes=early, points=EARLY_DEPARTURE_UNDER_HALF if under_half else None)
        for msg in [m for m in s["mbp"].split(" | ") if m]:
            mt = _meal_type(msg)
            if mt:
                add(s, "meal", mt, msg)
                break
        if s["ot"]:
            over = ""
            if "DAILY OT" in s["ot"] or "DOUBLE TIME" in s["ot"]:
                over = max(int(round((_num(s["worked_hrs"]) - 8.0) * 60)), 1)
            add(s, "ot", "unauth_ot", s["ot"], minutes=over)

    rows.sort(key=lambda r: (r["date"], r["employee"], r["kind"]), reverse=True)
    _write(out / "incidents.csv", INCIDENT_COLS, rows)
    return rows


def record_answer(data_dir: Path, incident_id: str, resolution: str, sick_hours="",
                  note="", by="", payroll="", on=None) -> dict:
    """Add or replace a manager's answer for one incident, then rebuild."""
    out = att_dir(Path(data_dir))
    inc = {r["id"]: r for r in _read(out / "incidents.csv")}
    if incident_id not in inc:
        raise SystemExit(f"Unknown incident id: {incident_id}")
    kind = inc[incident_id]["kind"]
    if resolution not in ALLOWED[kind]:
        raise SystemExit(f"'{resolution}' is not a valid answer for a '{kind}' item. "
                         f"Use one of: {', '.join(sorted(ALLOWED[kind]))}")
    if sick_hours not in ("", None):
        sick_hours = round(float(sick_hours), 2)
        if not 0 < sick_hours <= 24:
            raise SystemExit("--sick-hours must be between 0 and 24")
    if payroll not in ("", "submitted", "verified", "not_submitted"):
        raise SystemExit("--payroll must be submitted, verified or not_submitted")
    rows = [r for r in _read(out / "responses.csv") if r["incident_id"] != incident_id]
    row = {"incident_id": incident_id, "resolution": resolution,
           "sick_hours": sick_hours if sick_hours not in ("", None) else "",
           "note": " ".join(str(note).split())[:300], "answered_by": " ".join(str(by).split())[:60],
           "answered_on": (on or date.today()).isoformat(), "payroll": payroll}
    rows.append(row)
    rows.sort(key=lambda r: r["incident_id"])
    _write(out / "responses.csv", RESPONSE_COLS, rows)
    rebuild(data_dir)
    return row


def answer_batch(data_dir: Path, answers: list, by: str = "") -> dict:
    """Answers submitted from the dashboard: [{id, resolution, sick_hours?, note?}].
    Each one is validated like a single answer; a bad one is skipped, not fatal."""
    done, skipped = 0, []
    for a in answers[:100]:
        try:
            record_answer(data_dir, str(a.get("id", "")), str(a.get("resolution", "")),
                          sick_hours=a.get("sick_hours", ""), note=a.get("note", ""), by=by)
            done += 1
        except (SystemExit, ValueError, TypeError) as e:
            skipped.append(f"{a.get('id', '?')}: {e}")
    return {"recorded": done, "skipped": skipped}


def record_payroll(data_dir: Path, incident_id: str, payroll: str) -> dict:
    """Mark a recorded sick-pay request as submitted / verified / not_submitted."""
    if payroll not in ("submitted", "verified", "not_submitted"):
        raise SystemExit("payroll status must be submitted, verified or not_submitted")
    out = att_dir(Path(data_dir))
    rows = _read(out / "responses.csv")
    hit = [r for r in rows if r["incident_id"] == incident_id and r["resolution"] == "sick"]
    if not hit:
        raise SystemExit(f"No recorded sick-leave answer for {incident_id}")
    hit[0]["payroll"] = payroll
    _write(out / "responses.csv", RESPONSE_COLS, rows)
    rebuild(data_dir)
    return hit[0]


# ----------------------------------------------------------------- summary
def load(data_dir: Path, today: date = None) -> dict:
    """Everything the dashboard and the emails need, with decay as of `today`."""
    today = today or date.today()
    out = att_dir(Path(data_dir))
    incidents = _read(out / "incidents.csv")
    for r in incidents:
        r["points"] = _num(r["points"])
        d = date.fromisoformat(r["date"])
        r["age"] = (today - d).days
        r["factor"] = decay_factor(d, today) if r["status"] in ("auto", "confirmed") else 0.0
        r["current"] = round(r["points"] * r["factor"], 2)
        r["counts"] = r["status"] in ("auto", "confirmed") and TYPES[r["type"]][2]
        r["label"] = TYPES[r["type"]][0]

    roster = _read(out / "roster.csv")
    hours = _read(out / "hours.csv")
    balances = {}
    for b in _read(out / "sick_balances.csv"):
        if b.get("employee") and b.get("as_of"):
            balances[b["employee"].strip().lower()] = (date.fromisoformat(b["as_of"]),
                                                      _num(b["balance_hours"]))
    year0 = date(today.year, 1, 1).isoformat()
    people = []
    for p in roster:
        mine = [r for r in incidents if r["emp_id"] == p["emp_id"]]
        live = [r for r in mine if r["counts"]]
        cur = [r for r in live if r["age"] <= HALF_DAYS]
        sick = [r for r in mine if r["type"] == "sick"]
        sick_y = [r for r in sick if r["date"] >= year0]
        used_y = sum(_num(r["sick_hours"]) for r in sick_y)
        bal = balances.get(p["employee"].strip().lower())
        remaining = None
        if bal:
            as_of, start_bal = bal
            worked = sum(_num(h["hours"]) for h in hours
                         if h["emp_id"] == p["emp_id"] and h["date"] > as_of.isoformat())
            used_since = sum(_num(r["sick_hours"]) for r in sick if r["date"] > as_of.isoformat())
            remaining = min(start_bal + worked / SICK_ACCRUAL_HOURS_WORKED, SICK_BALANCE_CAP) - used_since
            remaining = round(max(remaining, 0.0), 1)
        people.append({
            "emp_id": p["emp_id"], "employee": p["employee"], "active": p["active"] == "1",
            "points_current": round(sum(r["current"] for r in live), 2),
            "instances_current": len(cur),
            "sick_callouts": len(sick_y), "sick_used": round(used_y, 1),
            "sick_remaining": remaining,
            "points_lifetime": round(sum(r["points"] for r in live), 2),
            "instances_lifetime": len(live),
            "sick_callouts_lifetime": len(sick),
            "pending": len([r for r in mine if r["status"] == "pending" and r["age"] <= HALF_DAYS]),
        })
    first = min((r["date"] for r in _read(out / "shifts.csv")), default=None)
    return {"today": today, "incidents": incidents, "people": people, "first_day": first,
            "have_balances": bool(balances)}


# ------------------------------------------------------------------ emails
def _esc(s) -> str:
    return html.escape(str(s), quote=False)


def _question(r: dict) -> str:
    who = f"<b>{_esc(r['employee'])}</b>"
    span = f"scheduled {_esc(r['scheduled'])}, actual {_esc(r['actual'])}"
    if r["kind"] == "meal":
        return (f"{who} — {_esc(r['detail'])} ({span}). Please check the sign-out clipboard: "
                f"was this a true meal-break miss, or a time-card entry error? If it was real, "
                f"was it the employee's choice?")
    if r["kind"] == "ot":
        over = f" — {r['minutes']} min past 8 hours" if str(r.get("minutes") or "") not in ("", "0") else ""
        return f"{who} — {_esc(r['detail'])}{over} ({span}). Was the overtime authorized?"
    if r["kind"] == "absent":
        return (f"{who} — did not clock in for the {_esc(r['scheduled'])} shift. Did they call out? "
                f"If yes, about what time (4+ hours before the shift, or less)? Did they request "
                f"sick pay, and for how many hours? Or was the schedule changed?")
    if r["kind"] == "early":
        return (f"{who} — {_esc(r['detail']).lower()} ({span}). Did a manager approve it or send "
                f"them home, or did they leave on their own? If they left sick, did they request sick pay?")
    return (f"{who} — clocked in {_esc(r['minutes'])} min after the scheduled start ({span}). "
            f"Was the schedule changed, or is this a late arrival?")


def _answer_text(r: dict) -> str:
    t = RESOLUTIONS.get(r["resolution"], r["resolution"])
    if r["resolution"] == "sick" and r["sick_hours"]:
        t += f", {r['sick_hours']} h"
    if r["note"]:
        t += f" — {_esc(r['note'])}"
    if r["answered_by"]:
        t += f" ({_esc(r['answered_by'])}, {r['answered_on']})"
    return t


_SECTIONS = [("meal", "Meal breaks — check the sign-out clipboard"),
             ("ot", "Overtime"), ("absent", "Did not show up"),
             ("early", "Left early"), ("late", "Clocked in 30+ minutes after the scheduled start")]
_P = 'style="margin:6px 0"'
_H = 'style="margin:18px 0 4px;font-size:15px"'


def build_daily_email(data_dir: Path, day: date) -> dict:
    """Daily email parts for `day`, written to data/attendance/email/. The flags
    come from the audit report unchanged; the questions come from the ledger."""
    import labor_audit as la
    data_dir = Path(data_dir)
    out = att_dir(data_dir)
    rep_path = out / "audit" / f"report_{day.isoformat()}.json"
    if not rep_path.exists():
        raise SystemExit(f"No audit report for {day} ({rep_path.name} is missing)")
    report = json.loads(rep_path.read_text(encoding="utf-8"))
    loc = report["locations"][0]
    flags = [f for r in loc["rows"] for f in r["flags"]]
    mbp, ot = loc["totals"]["mbp"], loc["totals"]["ot_shifts"]
    other = len([f for f in flags if not f["message"].startswith("MBP")
                 and not any(k in f["message"] for k in ("DAILY OT", "WEEKLY OT", "DOUBLE TIME"))])
    if flags:
        subject = f"Labor Audit — Knotted {day.isoformat()} — {mbp} MBP / {ot} OT shifts / {other} other flags"
    else:
        subject = f"Labor Audit — Knotted {day.isoformat()} — ✅ clean day"

    state = load(data_dir, today=day + timedelta(days=1))
    inc = state["incidents"]
    todays = [r for r in inc if r["date"] == day.isoformat()]
    week_start = day - timedelta(days=day.weekday())
    earlier = [r for r in inc if week_start.isoformat() <= r["date"] < day.isoformat()
               and r["status"] == "pending"]
    by_person = {p["emp_id"]: p for p in state["people"]}

    questions, body, n = [], [], 0
    pend = [r for r in todays if r["status"] == "pending"]
    if pend or earlier:
        body.append('<h3 style="margin:20px 0 4px">Questions — please reply all with the answers</h3>'
                    '<p style="margin:0;color:#555;font-size:13px">A line per number is enough '
                    '(for example: "1 entry error, 2 authorized, 3 called out 5am sick, 6 hours").</p>')
    for kind, title in _SECTIONS:
        items = [r for r in pend if r["kind"] == kind]
        if not items:
            continue
        body.append(f"<h4 {_H}>{title}</h4>")
        for r in sorted(items, key=lambda r: r["employee"]):
            n += 1
            questions.append({"q": n, "incident_id": r["id"], "employee": r["employee"],
                              "date": r["date"], "kind": r["kind"],
                              "allowed": sorted(ALLOWED[r["kind"]])})
            body.append(f"<p {_P}><b>{n}.</b> {_question(r)}</p>")
    if earlier:
        body.append(f"<h4 {_H}>Still waiting on an answer from earlier this week</h4>")
        for r in sorted(earlier, key=lambda r: (r["date"], r["employee"])):
            n += 1
            questions.append({"q": n, "incident_id": r["id"], "employee": r["employee"],
                              "date": r["date"], "kind": r["kind"],
                              "allowed": sorted(ALLOWED[r["kind"]])})
            d = date.fromisoformat(r["date"])
            body.append(f"<p {_P}><b>{n}.</b> {d:%a} {d.month}/{d.day} — {_question(r)}</p>")

    actions = []
    for r in loc["rows"]:
        for f in r["flags"]:
            if f["message"].startswith("Missing clock-OUT"):
                actions.append(f"Fix the open time card for <b>{_esc(r['employee'])}</b> "
                               f"({_esc(r['actual'])}) in Toast before payroll.")
            if f["message"].startswith("MBP") and _meal_type(f["message"]) is None:
                actions.append(f"<b>{_esc(r['employee'])}</b> — {_esc(f['message'])}. Check the "
                               f"sign-out clipboard and correct the time card if it was an entry error.")
    if actions:
        body.append(f"<h4 {_H}>Action items</h4>")
        body += [f"<p {_P}>• {a}</p>" for a in actions]

    auto = [r for r in todays if r["status"] == "auto" and r["points"] > 0]
    if auto:
        body.append(f"<h4 {_H}>Attendance points added automatically</h4>")
        for r in sorted(auto, key=lambda r: -r["points"]):
            p = by_person.get(r["emp_id"], {})
            body.append(f"<p {_P}>• <b>{_esc(r['employee'])}</b> — {_esc(r['minutes'])} min late: "
                        f"{r['points']:g} point{'s' if r['points'] != 1 else ''} "
                        f"(current total {p.get('points_current', 0):g}). Reply if the schedule "
                        f"had changed and this should come off.</p>")

    report_html = la.render_html(report)
    wrap = ('<meta charset="utf-8">\n'
            '<div style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;'
            'max-width:820px;margin:auto;color:#1a1a1a;font-size:14px">')
    html_doc = (wrap + "<!--NARRATIVE-->" + "\n".join(body) + "</div>\n"
                + '<hr style="border:none;border-top:1px solid #ddd;margin:24px 0">\n' + report_html)
    result = {"kind": "daily", "date": day.isoformat(), "subject": subject,
              "totals": {"mbp": mbp, "ot_shifts": ot, "other_flags": other},
              "questions": questions, "auto_points": len(auto), "action_items": len(actions)}
    edir = out / "email"
    edir.mkdir(exist_ok=True)
    (edir / f"daily_{day.isoformat()}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False),
                                                        encoding="utf-8")
    (edir / f"daily_{day.isoformat()}.html").write_text(html_doc, encoding="utf-8")
    return result


def not_on_clock(data_dir: Path, first: date, last: date) -> list:
    """[(name, shifts)] scheduled in the period but with no recent time cards."""
    out = att_dir(Path(data_dir))
    have = {r["id"] for r in _read(out / "incidents.csv") if r["kind"] == "absent"}
    counts = {}
    for s in _read(out / "shifts.csv"):
        if s["no_show"] != "1" or not (first.isoformat() <= s["date"] <= last.isoformat()):
            continue
        base = f"{s['date'].replace('-', '')}-{s['emp_id']}-absent"
        iid = base if str(s.get("n", "1")) in ("1", "") else f"{base}-{s['n']}"
        if iid not in have:
            counts[s["employee"]] = counts.get(s["employee"], 0) + 1
    return sorted(counts.items())


def build_weekly_email(data_dir: Path, monday: date) -> dict:
    """End-of-week double check: every item of the week, answered or not, plus
    the week's sick-pay requests to confirm against payroll."""
    data_dir = Path(data_dir)
    out = att_dir(data_dir)
    sunday = monday + timedelta(days=6)
    state = load(data_dir, today=sunday + timedelta(days=1))
    week = [r for r in state["incidents"]
            if monday.isoformat() <= r["date"] <= sunday.isoformat() and r["type"] != "late_grace"]
    week.sort(key=lambda r: (r["date"], r["employee"], r["kind"]))
    open_items = [r for r in week if r["status"] in ("pending", "unreviewed")]
    answered = [r for r in week if r["resolution"]]
    sick = [r for r in week if r["type"] == "sick"]

    td = 'style="padding:6px;border:1px solid #ddd;vertical-align:top"'
    th = 'style="text-align:left;padding:6px;border:1px solid #ddd;background:#f5f5f5"'
    questions, rows, n = [], [], 0
    for r in week:
        n += 1
        questions.append({"q": n, "incident_id": r["id"], "employee": r["employee"],
                          "date": r["date"], "kind": r["kind"], "allowed": sorted(ALLOWED[r["kind"]])})
        d = date.fromisoformat(r["date"])
        if r["status"] in ("pending", "unreviewed"):
            status, bg = "<b>OPEN — needs an answer</b>", "#fff4e5"
        elif r["resolution"]:
            status, bg = "Answered: " + _answer_text(r), "#ffffff"
        else:
            status, bg = "Automatic (time card vs schedule)", "#ffffff"
        pts = f"{r['points']:g}" if r["status"] in ("auto", "confirmed") else "—"
        rows.append(f'<tr style="background:{bg}"><td {td}>{n}</td><td {td}>{d:%a} {d.month}/{d.day}</td>'
                    f'<td {td}><b>{_esc(r["employee"])}</b></td><td {td}>{_esc(r["label"])}<br>'
                    f'<span style="color:#666">{_esc(r["detail"])}</span></td>'
                    f'<td {td}><span style="white-space:nowrap">{_esc(r["scheduled"])}</span><br>'
                    f'<span style="white-space:nowrap">{_esc(r["actual"])}</span></td>'
                    f'<td {td}>{status}</td><td {td}>{pts}</td></tr>')

    parts = ['<meta charset="utf-8">',
             '<div style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;'
             'max-width:900px;margin:auto;color:#1a1a1a;font-size:14px">',
             f'<h2 style="margin-bottom:4px">Weekly attendance double check — {monday:%b} {monday.day} '
             f'to {sunday:%b} {sunday.day}</h2>',
             f'<p style="margin-top:0;color:#666">{LOCATION_NAME} · {len(week)} items · '
             f'{len(open_items)} open · {len(answered)} answered · {len(sick)} sick-pay requests</p>',
             "<!--NARRATIVE-->",
             '<p>Please reply all. Every item from the week is listed, including the ones already '
             'answered — if a recorded answer is wrong, reply with the number and the correction.</p>']
    if rows:
        parts.append(f'<table style="border-collapse:collapse;width:100%;font-size:13px"><tr>'
                     f'<th {th}>#</th><th {th}>Day</th><th {th}>Employee</th><th {th}>Item</th>'
                     f'<th {th}>Scheduled / actual</th><th {th}>Status</th><th {th}>Points</th></tr>'
                     + "".join(rows) + "</table>")
    else:
        parts.append("<p><b>No attendance items this week.</b></p>")
    parts.append('<h3 style="margin:22px 0 4px">Sick-pay requests this week</h3>')
    if sick:
        parts.append(f'<table style="border-collapse:collapse;font-size:13px"><tr><th {th}>Day</th>'
                     f'<th {th}>Employee</th><th {th}>Hours</th><th {th}>Payroll</th></tr>')
        for r in sick:
            d = date.fromisoformat(r["date"])
            pay = {"submitted": "Marked submitted", "verified": "Verified on payroll register",
                   "not_submitted": "<b>NOT submitted</b>"}.get(r["payroll"], "<b>Please confirm it was submitted in Gusto</b>")
            parts.append(f'<tr><td {td}>{d:%a} {d.month}/{d.day}</td><td {td}><b>{_esc(r["employee"])}</b></td>'
                         f'<td {td}>{_esc(r["sick_hours"] or "?")}</td><td {td}>{pay}</td></tr>')
        parts.append("</table><p>Please confirm each request was entered in Gusto. Once payroll has "
                     "run, these can be checked against the Gusto payroll register.</p>")
    else:
        parts.append("<p>None recorded. If anyone asked for sick pay this week and it is not listed, "
                     "reply with the name, the day and the hours.</p>")
    off_clock = not_on_clock(data_dir, monday, sunday)
    if off_clock:
        parts.append('<h3 style="margin:22px 0 4px">Scheduled, but no time cards</h3><p>'
                     + ", ".join(f"<b>{_esc(n)}</b> ({c} shifts)" for n, c in off_clock)
                     + f" — on the 7shifts schedule this week with no Toast time cards in the "
                       f"{CLOCK_USER_DAYS} days before. They are not tracked for attendance. Reply if "
                       f"any of them should be clocking in.</p>")
    parts.append("</div>")

    subject = (f"Labor Audit — Knotted weekly check {monday.isoformat()} to {sunday.isoformat()} — "
               f"{len(open_items)} open / {len(answered)} answered / {len(sick)} sick requests")
    result = {"kind": "weekly", "week_start": monday.isoformat(), "subject": subject,
              "items": len(week), "open": len(open_items), "answered": len(answered),
              "sick_requests": len(sick), "questions": questions}
    edir = out / "email"
    edir.mkdir(exist_ok=True)
    (edir / f"weekly_{monday.isoformat()}.json").write_text(json.dumps(result, indent=1, ensure_ascii=False),
                                                           encoding="utf-8")
    (edir / f"weekly_{monday.isoformat()}.html").write_text("\n".join(parts), encoding="utf-8")
    return result


# --------------------------------------------------------------------- cli
def _arg(argv, name, default=None):
    if name in argv:
        i = argv.index(name)
        if i + 1 < len(argv):
            return argv[i + 1]
    return default


def main(argv) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cmd = argv[0] if argv else ""
    yesterday = date.today() - timedelta(days=1)
    if cmd == "sync":
        start = date.fromisoformat(_arg(argv, "--from", (yesterday - timedelta(days=56)).isoformat()))
        print(f"[attendance] {sync(DATA, start, yesterday)}")
    elif cmd == "rebuild":
        print(f"[attendance] {len(rebuild(DATA))} ledger lines")
    elif cmd == "daily-email":
        day = date.fromisoformat(_arg(argv, "--date", yesterday.isoformat()))
        r = build_daily_email(DATA, day)
        print(json.dumps({k: v for k, v in r.items() if k != "questions"}, ensure_ascii=False))
        print(f"questions: {len(r['questions'])}")
    elif cmd == "weekly-email":
        last_monday = yesterday - timedelta(days=yesterday.weekday())
        monday = date.fromisoformat(_arg(argv, "--week", last_monday.isoformat()))
        r = build_weekly_email(DATA, monday - timedelta(days=monday.weekday()))
        print(json.dumps({k: v for k, v in r.items() if k != "questions"}, ensure_ascii=False))
    elif cmd == "answer" and len(argv) >= 3:
        row = record_answer(DATA, argv[1], argv[2], sick_hours=_arg(argv, "--sick-hours", ""),
                            note=_arg(argv, "--note", ""), by=_arg(argv, "--by", ""),
                            payroll=_arg(argv, "--payroll", ""))
        print(f"recorded: {row['incident_id']} -> {row['resolution']}")
    elif cmd == "answer-batch":
        import os
        try:
            answers = json.loads(os.environ.get("ANSWERS", "") or "[]")
            assert isinstance(answers, list) and all(isinstance(a, dict) for a in answers)
        except (ValueError, AssertionError):
            print("ANSWERS is not a JSON list of answers")
            return 2
        res = answer_batch(DATA, answers, by=os.environ.get("ANSWERED_BY", ""))
        print(f"recorded: {res['recorded']}  skipped: {len(res['skipped'])}")
        for line in res["skipped"]:
            print("  skipped", line)
    elif cmd == "payroll" and len(argv) >= 3:
        row = record_payroll(DATA, argv[1], argv[2])
        print(f"recorded: {row['incident_id']} payroll -> {row['payroll']}")
    elif cmd == "open":
        # what is still waiting for an answer (for whoever reads the replies)
        for r in load(DATA)["incidents"]:
            if r["status"] == "pending":
                print(f"{r['id']}  {r['date']}  {r['employee']}  {r['kind']}  {r['scheduled']} / {r['actual']}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
