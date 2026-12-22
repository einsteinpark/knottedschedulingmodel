#!/usr/bin/env python3
"""
Daily Labor Compliance Audit — Knotted AD + WCC  (v2)
======================================================
In this repository the engine is driven by attendance.py (Arts District only,
using the dashboard's own secrets). Running this file directly still audits
both locations with the per-location variables listed below.

Pulls yesterday's Toast time entries and 7shifts scheduled shifts,
compares them, and flags. HOURS WORKED = clock span minus unpaid breaks
(8.5h clocked with a 30m unpaid meal = 8.0h worked); all OT and meal
rules run on hours worked. Flags:

  PUNCTUALITY   🟡 5-14 min late   🟠 15-29 min late   🔴 30+ min late
                🟡 early clock-in beyond grace (silent labor cost)
                Each late flag includes 8-week history counts:
                "Nth time >5 min / Nth time >15 min / Nth time >30 min late
                 in the past 8 weeks"

  MEAL BREAK PENALTIES (MBP) — 1 hr premium pay each, max 1/employee/day:
    • Worked > 5 hrs with no compliant unpaid 30-min break, on a shift
      scheduled for MORE than 6 hrs  -> MBP
    • Scheduled 6 hrs or less (waiver assumed) BUT actually clocked out
      past 6 hrs worked, with no compliant break by end of 5th hr -> MBP
    • Unpaid meal break taken but SHORTER than 30 min (29 min = full MBP)
    • Break taken but STARTED after end of 5th hour -> MBP
    • Worked > 10 hrs without a second compliant meal before end of
      10th hr -> noted (premium still capped at 1 hr/day)

  OVERTIME      🔴 daily OT (> 8h)   🔴 double time (> 12h)
                🔴 weekly OT (> 40h in workweek, Monday start)
                (actual OT only — no 'approaching OT' warnings)

  NO-SHOW       🔴 scheduled (and matched) but never clocked in

  SCHEDULE ADHERENCE
    🟡 clocked out 30+ min past scheduled end (labor creep)
    🟡 clocked out 30+ min before scheduled end
    🟠 worked under half of scheduled shift (reporting-time pay signal)
    🔴 7th consecutive day worked in the workweek (1.5x first 8h, 2x after)

  Employees in Toast but not 7shifts — IGNORED. Vice versa — IGNORED.
  Split shifts intentionally not flagged.
  Matching is by email address between the two systems.

Required env vars:
  TOAST_CLIENT_ID, TOAST_CLIENT_SECRET
  TOAST_GUID_AD, TOAST_GUID_WCC
  SEVENSHIFTS_API_KEY, SEVENSHIFTS_COMPANY_ID
  SEVENSHIFTS_LOC_AD, SEVENSHIFTS_LOC_WCC
Optional:
  AUDIT_DATE  (YYYY-MM-DD; defaults to yesterday, America/Los_Angeles)

Outputs in ./out/:  report_<date>.json  and  report_<date>.html
"""

import json
import os
import sys
import urllib.request
import urllib.parse
from datetime import datetime, timedelta, date, timezone
from zoneinfo import ZoneInfo

# ----------------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------------
try:
    TZ = ZoneInfo("America/Los_Angeles")
except Exception:                      # machine without a time zone database
    TZ = timezone(timedelta(hours=-8))
TOAST_HOST = "https://" + (os.environ.get("TOAST_HOSTNAME", "").strip() or "ws-api.toasttab.com")
SEVENSHIFTS_HOST = "https://api.7shifts.com"

LOCATIONS = [
    {"name": "Cafe Knotted — Arts District", "short": "AD",
     "toast_guid_env": "TOAST_GUID_AD", "sevenshifts_loc_env": "SEVENSHIFTS_LOC_AD"},
    {"name": "Cafe Knotted — Westfield Century City", "short": "WCC",
     "toast_guid_env": "TOAST_GUID_WCC", "sevenshifts_loc_env": "SEVENSHIFTS_LOC_WCC"},
]

# Punctuality thresholds (minutes)
LATE_YELLOW = 5
LATE_ORANGE = 15
LATE_RED = 30
EARLY_GRACE = 7

HISTORY_WEEKS = 8                  # lateness lookback window

# Meal Break Penalty rules
MBP_TRIGGER_HRS = 5.0              # working past this requires a meal (unless validly waived)
MBP_WAIVER_MAX_SCHED_HRS = 6.0     # waiver assumed when SCHEDULED <= 6h...
MBP_WAIVER_MAX_WORKED_HRS = 6.0    # ...and void if they actually WORK > 6h
MBP_DEADLINE_HRS = 5.0             # compliant meal must START before end of 5th hr
MBP_MIN_MINUTES = 30               # unpaid break < 30 min = full MBP
BREAK_OVERAGE_GRACE_MIN = 5        # unpaid break > 30 + this = 'break too long' flag
SECOND_MEAL_AFTER_HRS = 10.0
SECOND_MEAL_DEADLINE_HRS = 10.0

# Overtime
OT_DAILY_HRS = 8.0
OT_DOUBLE_HRS = 12.0
OT_WEEKLY_HRS = 40.0
WORKWEEK_START = 0                 # 0 = Monday

# Schedule adherence & other CA flags
LATE_OUT_GRACE_MIN = 30            # clocked out this many min PAST scheduled end -> flag
EARLY_OUT_GRACE_MIN = 30           # clocked out this many min BEFORE scheduled end -> flag

# Manual identity matches — for people the automatic matcher can't safely
# link (e.g. legal name in Toast, nickname in 7shifts, different emails).
# Format: "toast email": "7shifts email"   (exact addresses as stored)
MANUAL_MATCHES = {
    # "chimei.chong@example.com": "jamie@example.com",
}

SEVERITY_RANK = {"RED": 3, "ORANGE": 2, "YELLOW": 1}
# HTML-entity colored dots — render reliably in email clients (emojis often don't)
SEV_DOT = {
    "RED": '<span style="color:#c62828;font-size:14px">&#9679;</span>',
    "ORANGE": '<span style="color:#ef6c00;font-size:14px">&#9679;</span>',
    "YELLOW": '<span style="color:#f9a825;font-size:14px">&#9679;</span>',
}


def env(name, required=True):
    val = os.environ.get(name, "").strip()
    if required and not val:
        sys.exit(f"Missing required environment variable: {name}")
    return val


# ----------------------------------------------------------------------------
# HTTP helper (stdlib only)
# ----------------------------------------------------------------------------
def http_json(method, url, headers=None, body=None, params=None):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode() or "null")
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        raise RuntimeError(f"{method} {url} -> HTTP {e.code}: {detail}") from e


# ----------------------------------------------------------------------------
# Toast API
# ----------------------------------------------------------------------------
def toast_token():
    resp = http_json("POST", f"{TOAST_HOST}/authentication/v1/authentication/login",
                     body={"clientId": env("TOAST_CLIENT_ID"),
                           "clientSecret": env("TOAST_CLIENT_SECRET"),
                           "userAccessType": "TOAST_MACHINE_CLIENT"})
    return resp["token"]["accessToken"]


def toast_headers(token, guid):
    return {"Authorization": f"Bearer {token}", "Toast-Restaurant-External-ID": guid}


def _toast_iso(d, end=False):
    """LA-local midnight (or end of day) -> Toast ISO-8601 UTC string."""
    local = datetime(d.year, d.month, d.day, 23, 59, 59 if end else 0, tzinfo=TZ) if end \
        else datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=TZ)
    u = local.astimezone(timezone.utc)
    return u.strftime("%Y-%m-%dT%H:%M:%S.000+0000")


def toast_time_entries_range(token, guid, start_day, end_day):
    """All time entries between two local dates inclusive. Toast limits
    date-range queries to ~30 days, so we chunk in 28-day windows."""
    out = []
    chunk_start = start_day
    while chunk_start <= end_day:
        chunk_end = min(chunk_start + timedelta(days=27), end_day)
        out.extend(http_json(
            "GET", f"{TOAST_HOST}/labor/v1/timeEntries",
            headers=toast_headers(token, guid),
            params={"startDate": _toast_iso(chunk_start),
                    "endDate": _toast_iso(chunk_end, end=True)},
        ) or [])
        chunk_start = chunk_end + timedelta(days=1)
    return out


def toast_employees(token, guid):
    """{employee_guid: {'name', 'email'}}"""
    out = {}
    emps = http_json("GET", f"{TOAST_HOST}/labor/v1/employees",
                     headers=toast_headers(token, guid)) or []
    for e in emps:
        name = " ".join(filter(None, [e.get("firstName"), e.get("lastName")])) \
               or e.get("externalEmployeeId") or e["guid"][:8]
        out[e["guid"]] = {"name": name, "email": (e.get("email") or "").lower().strip(),
                          "deleted": bool(e.get("deleted"))}
    return out


# ----------------------------------------------------------------------------
# 7shifts API
# ----------------------------------------------------------------------------
def ss_headers():
    return {"Authorization": f"Bearer {env('SEVENSHIFTS_API_KEY')}"}


def sevenshifts_users(company_id):
    out, cursor = {}, None
    while True:
        params = {"limit": 100}
        if cursor:
            params["cursor"] = cursor
        resp = http_json("GET", f"{SEVENSHIFTS_HOST}/v2/company/{company_id}/users",
                         headers=ss_headers(), params=params)
        for u in resp.get("data", []):
            name = " ".join(filter(None, [u.get("first_name"), u.get("last_name")]))
            out[u["id"]] = {"name": name, "email": (u.get("email") or "").lower().strip(),
                            "active": bool(u.get("active", True))}
        cursor = (resp.get("meta", {}).get("cursor", {}) or {}).get("next")
        if not cursor:
            return out


def sevenshifts_shifts_range(company_id, location_id, start_day, end_day):
    """All published, non-deleted shifts for a location across a local date range."""
    start = datetime(start_day.year, start_day.month, start_day.day, 0, 0, tzinfo=TZ)
    end = datetime(end_day.year, end_day.month, end_day.day, 23, 59, 59, tzinfo=TZ)
    out, cursor = [], None
    while True:
        params = {"location_id": location_id, "start[gte]": start.isoformat(),
                  "start[lte]": end.isoformat(), "deleted": "false",
                  "draft": "false", "limit": 100}
        if cursor:
            params["cursor"] = cursor
        resp = http_json("GET", f"{SEVENSHIFTS_HOST}/v2/company/{company_id}/shifts",
                         headers=ss_headers(), params=params)
        out.extend(resp.get("data", []))
        cursor = (resp.get("meta", {}).get("cursor", {}) or {}).get("next")
        if not cursor:
            return out


# ----------------------------------------------------------------------------
# Parsing / matching helpers
# ----------------------------------------------------------------------------
def parse_ts(ts):
    if not ts:
        return None
    ts = ts.replace("Z", "+00:00")
    if len(ts) >= 5 and (ts[-5] in "+-") and ":" not in ts[-5:]:
        ts = ts[:-2] + ":" + ts[-2:]
    return datetime.fromisoformat(ts).astimezone(TZ)


def hours_between(a, b):
    return (b - a).total_seconds() / 3600.0 if (a and b) else 0.0


def fmt(dt):
    return dt.strftime("%I:%M %p").lstrip("0") if dt else "—"


def ordinal(n):
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1:'st',2:'nd',3:'rd'}.get(n % 10, 'th')}"


def _email_exact(email):
    return email.lower().strip()


def _email_gmail_norm(email):
    """Gmail ignores dots and +tags in the local part — strip them so
    first.last21@gmail.com == firstlast21@gmail.com (same inbox)."""
    e = email.lower().strip()
    if "@" not in e:
        return e
    local, dom = e.split("@", 1)
    local = local.split("+")[0]
    if dom in ("gmail.com", "googlemail.com"):
        return local.replace(".", "") + "@gmail.com"
    return local + "@" + dom


def _email_loose(email):
    """Dots stripped on ANY domain — weaker evidence, so callers must also
    confirm the names agree before trusting this."""
    e = email.lower().strip()
    if "@" not in e:
        return e
    local, dom = e.split("@", 1)
    return local.split("+")[0].replace(".", "") + "@" + dom


def _name_tokens(name):
    return set("".join(c if c.isalnum() else " " for c in (name or "").lower()).split())


def _names_agree(a, b):
    """'Sean Sharif' vs 'Sean Ahmed Sharif' -> True (one is a subset of the
    other, with at least first+last present)."""
    ta, tb = _name_tokens(a), _name_tokens(b)
    if len(ta) < 2 or len(tb) < 2:
        return False
    return ta <= tb or tb <= ta


def build_email_map(toast_emps, ss_users):
    """toast_guid <-> sevenshifts user_id. Tiered matching:
      1. exact email
      2. gmail-normalized email (dots/+tags ignored — guaranteed same inbox)
      3. dot-stripped email on any domain, ONLY if the names also agree
      4. unique exact name match for anyone still unmatched
    One-to-one: a 7shifts user is never matched to two Toast employees.
    Unmatched on either side are simply ignored downstream."""
    by_exact, by_gnorm, by_loose, by_name = {}, {}, {}, {}
    for uid, v in ss_users.items():
        if v["email"]:
            by_exact.setdefault(_email_exact(v["email"]), uid)
            by_gnorm.setdefault(_email_gmail_norm(v["email"]), uid)
            by_loose.setdefault(_email_loose(v["email"]), uid)
        toks = frozenset(_name_tokens(v["name"]))
        if toks:
            by_name.setdefault(toks, []).append(uid)

    fwd, used = {}, set()

    def claim(tg, uid):
        if uid is not None and uid not in used:
            fwd[tg] = uid
            used.add(uid)
            return True
        return False

    # tier 0: manual overrides declared in MANUAL_MATCHES
    if MANUAL_MATCHES:
        manual = {_email_exact(k): _email_exact(v) for k, v in MANUAL_MATCHES.items()}
        for tg, i in toast_emps.items():
            target = manual.get(_email_exact(i["email"])) if i["email"] else None
            if target:
                claim(tg, by_exact.get(target))

    # tiers 1 + 2: email evidence strong enough on its own
    for tg, i in toast_emps.items():
        if not i["email"]:
            continue
        if claim(tg, by_exact.get(_email_exact(i["email"]))):
            continue
        claim(tg, by_gnorm.get(_email_gmail_norm(i["email"])))

    # tier 3: looser email, requires name agreement
    for tg, i in toast_emps.items():
        if tg in fwd or not i["email"]:
            continue
        uid = by_loose.get(_email_loose(i["email"]))
        if uid is not None and uid not in used and _names_agree(i["name"], ss_users[uid]["name"]):
            claim(tg, uid)

    # tier 4: emails gave nothing — match on exact name, only if unambiguous
    for tg, i in toast_emps.items():
        if tg in fwd:
            continue
        toks = frozenset(_name_tokens(i["name"]))
        cands = by_name.get(toks, [])
        if len(cands) == 1 and cands[0] not in used:
            claim(tg, cands[0])

    rev = {v: k for k, v in fwd.items()}
    return fwd, rev


def parse_breaks(clock_in, breaks):
    """-> list of dicts: {'start_off_hrs', 'minutes', 'paid'}"""
    out = []
    for b in breaks or []:
        b_in, b_out = parse_ts(b.get("inDate")), parse_ts(b.get("outDate"))
        if not b_in or not b_out:
            continue
        out.append({"start_off_hrs": hours_between(clock_in, b_in),
                    "minutes": (b_out - b_in).total_seconds() / 60.0,
                    "paid": bool(b.get("paid"))})
    return out


def break_details(breaks):
    """Human-readable break info for the report: each break's start/end time,
    duration in minutes, paid/unpaid — plus total unpaid minutes."""
    items, total_unpaid = [], 0.0
    for b in breaks or []:
        b_in, b_out = parse_ts(b.get("inDate")), parse_ts(b.get("outDate"))
        if not b_in or not b_out:
            continue
        mins = (b_out - b_in).total_seconds() / 60.0
        if not b.get("paid"):
            total_unpaid += mins
        items.append({"start": fmt(b_in), "end": fmt(b_out),
                      "minutes": round(mins), "paid": bool(b.get("paid"))})
    return items, round(total_unpaid)


# ----------------------------------------------------------------------------
# Flag engine
# ----------------------------------------------------------------------------
def check_punctuality(sched_start, clock_in, history_counts):
    """history_counts = (n_over5, n_over15, n_over30) INCLUDING today."""
    delta_min = (clock_in - sched_start).total_seconds() / 60.0
    n5, n15, n30 = history_counts
    if delta_min >= LATE_RED:
        hist = (f"{ordinal(n5)} time >5 min, {ordinal(n15)} time >15 min, "
                f"{ordinal(n30)} time >30 min late in past {HISTORY_WEEKS} wks")
        return "RED", f"Clocked in {delta_min:.0f} min late — {hist}"
    if delta_min >= LATE_ORANGE:
        hist = f"{ordinal(n5)} time >5 min, {ordinal(n15)} time >15 min late in past {HISTORY_WEEKS} wks"
        return "ORANGE", f"Clocked in {delta_min:.0f} min late — {hist}"
    if delta_min >= LATE_YELLOW:
        hist = f"{ordinal(n5)} time >5 min late in past {HISTORY_WEEKS} wks"
        return "YELLOW", f"Clocked in {delta_min:.0f} min late — {hist}"
    if delta_min <= -EARLY_GRACE:
        return "YELLOW", f"Clocked in {abs(delta_min):.0f} min EARLY (unscheduled labor cost)"
    return None, None


def check_meal_break_penalties(worked_hrs, sched_hrs, breaks_parsed):
    """Returns (flags, penalty_count). penalty_count capped at 1 per shift/day
    (CA caps meal premiums at one hour of pay per workday).

    Break-conduct rules (apply to EVERY unpaid break, any shift length):
      • < 30 min unpaid       -> RED MBP (29 min = full penalty)
      • > 35 min unpaid       -> YELLOW 'break too long' (5-min grace past 30)
    Timing/compliance rules (shifts worked > 5 h):
      • no compliant meal, late meal, waiver-void, missing second meal
    """
    flags = []
    unpaid = [b for b in breaks_parsed if not b["paid"]]
    wm = round(worked_hrs * 60)          # whole minutes, avoids float fuzz

    # --- per-break conduct rules ---
    short_flagged = False
    for b in unpaid:
        if b["minutes"] < MBP_MIN_MINUTES:
            flags.append(("RED", f"MBP: unpaid meal break only {b['minutes']:.0f} min "
                                 f"(<{MBP_MIN_MINUTES} min = full penalty) — 1 hr premium pay"))
            short_flagged = True
        elif b["minutes"] > MBP_MIN_MINUTES + BREAK_OVERAGE_GRACE_MIN:
            over = b["minutes"] - MBP_MIN_MINUTES
            flags.append(("YELLOW", f"BREAK TOO LONG: unpaid break ran {b['minutes']:.0f} min "
                                    f"({over:.0f} min past the 30-min meal)"))

    # --- timing/compliance rules ---
    # Minute-precise: exactly 5h00m worked = no meal required (penalty
    # territory starts at 5h01m). Exactly 6h00m at clock-out = waiver holds
    # (voided at 6h01m).
    if wm > round(MBP_TRIGGER_HRS * 60):
        compliant_first = [b for b in unpaid
                           if b["minutes"] >= MBP_MIN_MINUTES and b["start_off_hrs"] < MBP_DEADLINE_HRS]
        if not compliant_first and not short_flagged:
            late_start = [b for b in unpaid if b["minutes"] >= MBP_MIN_MINUTES
                          and b["start_off_hrs"] >= MBP_DEADLINE_HRS]
            waiver_eligible = (sched_hrs is not None
                               and round(sched_hrs * 60) <= round(MBP_WAIVER_MAX_SCHED_HRS * 60)
                               and wm <= round(MBP_WAIVER_MAX_WORKED_HRS * 60))
            if late_start:
                h = min(b["start_off_hrs"] for b in late_start)
                flags.append(("RED", f"MBP: meal break started at hour {h:.1f} "
                                     f"(must start before end of hour {MBP_DEADLINE_HRS:.0f}) — 1 hr premium pay"))
            elif waiver_eligible:
                pass  # scheduled <=6h, worked <=6h, no break taken: waiver assumed, OK
            elif sched_hrs is not None and sched_hrs <= MBP_WAIVER_MAX_SCHED_HRS:
                flags.append(("RED", f"MBP: scheduled {sched_hrs:.1f} h (waiver range) but worked "
                                     f"{worked_hrs:.1f} h past 6 with no meal by hour "
                                     f"{MBP_DEADLINE_HRS:.0f} — waiver void, 1 hr premium pay"))
            else:
                flags.append(("RED", f"MBP: worked {worked_hrs:.1f} h on a "
                                     f"{'%.1f h scheduled' % sched_hrs if sched_hrs else 'long'} shift "
                                     f"with no compliant 30-min unpaid meal — 1 hr premium pay"))

        if wm > round(SECOND_MEAL_AFTER_HRS * 60):
            compliant_all = [b for b in unpaid if b["minutes"] >= MBP_MIN_MINUTES
                             and b["start_off_hrs"] < SECOND_MEAL_DEADLINE_HRS]
            if len(compliant_all) < 2:
                flags.append(("RED", f"MBP: {worked_hrs:.1f} h shift requires a SECOND meal "
                                     f"before end of hour {SECOND_MEAL_DEADLINE_HRS:.0f} — not taken"))

    penalty_count = 1 if any(s == "RED" and m.startswith("MBP") for s, m in flags) else 0
    return flags, penalty_count


def check_overtime(worked_hrs, weekly_hrs):
    """Both daily and weekly OT, evaluated together. Flags only ACTUAL OT.
    Minute-precise boundaries: exactly 8h00m = NO flag; OT starts at 8h01m.
    Same convention for double time (12h01m) and weekly (40h00m ok, 40h01m flags)."""
    flags = []
    wm = round(worked_hrs * 60)          # whole minutes, avoids float fuzz
    if wm > round(OT_DOUBLE_HRS * 60):
        flags.append(("RED", f"DOUBLE TIME: {worked_hrs:.1f} h today (2x pay after hour 12)"))
    elif wm > round(OT_DAILY_HRS * 60):
        flags.append(("RED", f"DAILY OT: {worked_hrs:.1f} h today ({worked_hrs - OT_DAILY_HRS:.1f} h at 1.5x)"))
    if round(weekly_hrs * 60) > round(OT_WEEKLY_HRS * 60):
        flags.append(("RED", f"WEEKLY OT: {weekly_hrs:.1f} h this workweek "
                             f"({weekly_hrs - OT_WEEKLY_HRS:.1f} h over 40)"))
    return flags


def check_schedule_adherence(sched_end, clock_out, worked_hrs, sched_hrs):
    """Late clock-outs (labor creep), early clock-outs, and the
    reporting-time-pay signal (worked less than half the scheduled shift)."""
    flags = []
    if sched_end and clock_out:
        over_min = (clock_out - sched_end).total_seconds() / 60.0
        if over_min >= LATE_OUT_GRACE_MIN:
            flags.append(("YELLOW", f"Clocked out {over_min:.0f} min PAST scheduled end "
                                    f"(unapproved labor creep — check who authorized)"))
        elif over_min <= -EARLY_OUT_GRACE_MIN:
            flags.append(("YELLOW", f"Clocked out {abs(over_min):.0f} min BEFORE scheduled end"))
    if sched_hrs and sched_hrs >= 2 and worked_hrs and worked_hrs < sched_hrs / 2:
        flags.append(("ORANGE", f"Worked only {worked_hrs:.1f} h of a {sched_hrs:.1f} h scheduled "
                                f"shift (under half) — if sent home, reporting-time pay may be owed "
                                f"(half of schedule, min 2 / max 4 hrs)"))
    return flags


# ----------------------------------------------------------------------------
# 8-week lateness history
# ----------------------------------------------------------------------------
def build_lateness_history(entries, shifts, rev_map, hist_start, audit_day):
    """For every matched employee, count how many times in the window
    (hist_start..audit_day inclusive) they clocked in >5 / >15 / >30 min
    after their nearest scheduled shift start that day.
    Returns {toast_guid: [n_over5, n_over15, n_over30]}."""
    sched = {}   # (toast_guid, local_date) -> [shift starts]
    for s in shifts:
        tguid = rev_map.get(s.get("user_id"))
        st = parse_ts(s.get("start"))
        if tguid and st:
            sched.setdefault((tguid, st.date()), []).append(st)

    counts = {}
    for e in entries:
        eguid = (e.get("employeeReference") or {}).get("guid")
        ci = parse_ts(e.get("inDate"))
        if not eguid or not ci or not (hist_start <= ci.date() <= audit_day):
            continue
        starts = sched.get((eguid, ci.date()))
        if not starts:
            continue
        nearest = min(starts, key=lambda st: abs((st - ci).total_seconds()))
        delta = (ci - nearest).total_seconds() / 60.0
        c = counts.setdefault(eguid, [0, 0, 0])
        if delta >= LATE_YELLOW:
            c[0] += 1
        if delta >= LATE_ORANGE:
            c[1] += 1
        if delta >= LATE_RED:
            c[2] += 1
    return counts


# ----------------------------------------------------------------------------
# Per-location audit
# ----------------------------------------------------------------------------
def audit_location(loc, audit_day, token, company_id, ss_users):
    guid = env(loc["toast_guid_env"])
    ss_loc = env(loc["sevenshifts_loc_env"])

    toast_emps = toast_employees(token, guid)
    fwd_map, rev_map = build_email_map(toast_emps, ss_users)

    hist_start = audit_day - timedelta(weeks=HISTORY_WEEKS) + timedelta(days=1)
    all_entries = toast_time_entries_range(token, guid, hist_start, audit_day)
    all_shifts = sevenshifts_shifts_range(company_id, ss_loc, hist_start, audit_day)

    lateness_hist = build_lateness_history(all_entries, all_shifts, rev_map,
                                           hist_start, audit_day)

    # ---- today's data ----
    def local_date_of(ts):
        d = parse_ts(ts)
        return d.date() if d else None

    today_entries = [e for e in all_entries if local_date_of(e.get("inDate")) == audit_day]
    today_shifts = []
    for s in all_shifts:
        st = parse_ts(s.get("start"))
        if st and st.date() == audit_day and rev_map.get(s.get("user_id")):
            today_shifts.append(s)   # ignore shifts for users not matched to Toast

    # workweek-to-date hours AND days worked per employee
    # (weekly hours are net of unpaid breaks, matching the daily calculation)
    week_start = audit_day - timedelta(days=(audit_day.weekday() - WORKWEEK_START) % 7)
    weekly_hours, days_worked = {}, {}
    for e in all_entries:
        ci, co = parse_ts(e.get("inDate")), parse_ts(e.get("outDate"))
        eguid = (e.get("employeeReference") or {}).get("guid")
        if ci and eguid and week_start <= ci.date() <= audit_day:
            days_worked.setdefault(eguid, set()).add(ci.date())
            if co:
                unpaid = sum(b["minutes"] for b in parse_breaks(ci, e.get("breaks"))
                             if not b["paid"]) / 60.0
                weekly_hours[eguid] = weekly_hours.get(eguid, 0.0) + max(
                    hours_between(ci, co) - unpaid, 0.0)

    # scheduled shifts for today by matched toast guid
    sched_by_emp = {}
    for s in today_shifts:
        tguid = rev_map[s["user_id"]]
        sched_by_emp.setdefault(tguid, []).append(
            {"start": parse_ts(s.get("start")), "end": parse_ts(s.get("end"))})

    # group today's entries per matched+scheduled employee, sorted by clock-in
    entries_by_emp = {}
    for e in today_entries:
        eguid = (e.get("employeeReference") or {}).get("guid")
        if not eguid or eguid not in fwd_map or eguid not in sched_by_emp:
            continue   # in Toast but not in 7shifts, or nothing scheduled -> ignore
        entries_by_emp.setdefault(eguid, []).append(e)

    rows = []
    totals = {"mbp": 0, "ot_shifts": 0}
    seen = set(entries_by_emp.keys())

    for eguid, emp_entries in entries_by_emp.items():
        name = toast_emps[eguid]["name"]
        sched_list = sched_by_emp[eguid]
        emp_entries.sort(key=lambda e: parse_ts(e.get("inDate")) or datetime.max.replace(tzinfo=TZ))

        for e in emp_entries:
            ci, co = parse_ts(e.get("inDate")), parse_ts(e.get("outDate"))
            sched = min(sched_list, key=lambda s: abs((s["start"] - ci).total_seconds())) if ci else sched_list[0]
            sched_hrs = hours_between(sched["start"], sched["end"]) if sched["end"] else None
            breaks_parsed = parse_breaks(ci, e.get("breaks"))
            unpaid_break_hrs = sum(b["minutes"] for b in breaks_parsed if not b["paid"]) / 60.0
            span_hrs = hours_between(ci, co)
            # Hours WORKED = clock span minus unpaid breaks. (e.g. 8.5h clocked
            # with a 30m unpaid meal = 8.0h worked -> no OT.) Paid breaks count
            # as hours worked under CA law and are not deducted.
            worked_hrs = max(span_hrs - unpaid_break_hrs, 0.0)

            flags = []
            if ci and sched["start"]:
                sev, msg = check_punctuality(sched["start"], ci,
                                             tuple(lateness_hist.get(eguid, [0, 0, 0])))
                if sev:
                    flags.append((sev, msg))

            # split shifts intentionally not flagged (don't occur at these locations)

            if ci and co:
                mbp_flags, mbp_count = check_meal_break_penalties(
                    worked_hrs, sched_hrs, breaks_parsed)
                flags += mbp_flags
                totals["mbp"] += mbp_count
                ot_flags = check_overtime(worked_hrs, weekly_hours.get(eguid, 0.0))
                flags += ot_flags
                if any(("OT" in m or "DOUBLE" in m) and s == "RED" for s, m in ot_flags):
                    totals["ot_shifts"] += 1
                flags += check_schedule_adherence(sched["end"], co, worked_hrs, sched_hrs)
            elif ci and not co:
                flags.append(("ORANGE", "Missing clock-OUT (open time entry — fix before payroll)"))

            # 7th consecutive day in this workweek (CA: 1.5x first 8h, 2x after)
            if len(days_worked.get(eguid, ())) >= 7:
                flags.append(("RED", "7th CONSECUTIVE DAY this workweek — 1.5x first 8 h, 2x after"))

            if flags:
                br_items, br_total = break_details(e.get("breaks"))
                rows.append({
                    "employee": name,
                    "scheduled": f"{fmt(sched['start'])}–{fmt(sched['end'])}",
                    "actual": f"{fmt(ci)}–{fmt(co)}",
                    "hours": round(worked_hrs, 2) if (ci and co) else None,
                    "week_hours": round(weekly_hours.get(eguid, 0.0), 1),
                    "breaks": br_items,
                    "break_total_unpaid_min": br_total,
                    "flags": [{"severity": s, "message": m} for s, m in flags],
                    "worst": max((s for s, _ in flags), key=lambda s: SEVERITY_RANK[s]),
                })

    # matched + scheduled today but never clocked in -> NO-SHOW
    for tguid, sch_list in sched_by_emp.items():
        if tguid in seen:
            continue
        name = toast_emps.get(tguid, {}).get("name", tguid[:8])
        for sch in sch_list:
            rows.append({
                "employee": name,
                "scheduled": f"{fmt(sch['start'])}–{fmt(sch['end'])}",
                "actual": "no clock-in",
                "hours": None,
                "week_hours": round(weekly_hours.get(tguid, 0.0), 1),
                "breaks": [],
                "break_total_unpaid_min": 0,
                "flags": [{"severity": "RED", "message": "NO-SHOW: scheduled but never clocked in"}],
                "worst": "RED",
            })

    rows.sort(key=lambda r: -SEVERITY_RANK[r["worst"]])
    return {"location": loc["name"], "short": loc["short"], "totals": totals, "rows": rows}


# ----------------------------------------------------------------------------
# Range audit (used by attendance.py): fetch once, index by day, audit any day
# ----------------------------------------------------------------------------
def build_index(entries, shifts):
    """{'entries': {date: [entry]}, 'shifts': {date: [shift]}} keyed by the
    LOCAL date of clock-in / scheduled start. Deleted records are dropped."""
    idx = {"entries": {}, "shifts": {}}
    for e in entries:
        if e.get("deleted"):
            continue
        ci = parse_ts(e.get("inDate"))
        if ci:
            idx["entries"].setdefault(ci.date(), []).append(e)
    for s in shifts:
        if s.get("deleted") or s.get("draft"):
            continue
        st = parse_ts(s.get("start"))
        if st:
            idx["shifts"].setdefault(st.date(), []).append(s)
    return idx


def _days(a, b):
    d = a
    while d <= b:
        yield d
        d += timedelta(days=1)


def audit_day_from_index(loc_name, short, audit_day, toast_emps, fwd_map, rev_map, idx):
    """Same rules and flags as audit_location(), for one day, from data that was
    fetched once for a whole range. Returns (location_report, shift_facts) where
    shift_facts has one record per matched scheduled shift - flagged or not -
    with the numbers the attendance ledger needs."""
    hist_start = audit_day - timedelta(weeks=HISTORY_WEEKS) + timedelta(days=1)
    hist_entries = [e for d in _days(hist_start, audit_day) for e in idx["entries"].get(d, [])]
    hist_shifts = [s for d in _days(hist_start, audit_day) for s in idx["shifts"].get(d, [])]
    lateness_hist = build_lateness_history(hist_entries, hist_shifts, rev_map, hist_start, audit_day)

    today_entries = idx["entries"].get(audit_day, [])
    today_shifts = [s for s in idx["shifts"].get(audit_day, []) if rev_map.get(s.get("user_id"))]

    week_start = audit_day - timedelta(days=(audit_day.weekday() - WORKWEEK_START) % 7)
    weekly_hours, days_worked = {}, {}
    for d in _days(week_start, audit_day):
        for e in idx["entries"].get(d, []):
            ci, co = parse_ts(e.get("inDate")), parse_ts(e.get("outDate"))
            eguid = (e.get("employeeReference") or {}).get("guid")
            if not (ci and eguid):
                continue
            days_worked.setdefault(eguid, set()).add(ci.date())
            if co:
                unpaid = sum(b["minutes"] for b in parse_breaks(ci, e.get("breaks"))
                             if not b["paid"]) / 60.0
                weekly_hours[eguid] = weekly_hours.get(eguid, 0.0) + max(hours_between(ci, co) - unpaid, 0.0)

    sched_by_emp = {}
    for s in today_shifts:
        st, en = parse_ts(s.get("start")), parse_ts(s.get("end"))
        sched_by_emp.setdefault(rev_map[s["user_id"]], []).append({"start": st, "end": en})
    for lst in sched_by_emp.values():
        lst.sort(key=lambda s: s["start"])

    entries_by_emp = {}
    for e in today_entries:
        eguid = (e.get("employeeReference") or {}).get("guid")
        if not eguid or eguid not in fwd_map or eguid not in sched_by_emp:
            continue
        entries_by_emp.setdefault(eguid, []).append(e)

    rows, facts = [], []
    totals = {"mbp": 0, "ot_shifts": 0}

    for eguid, emp_entries in entries_by_emp.items():
        name = toast_emps[eguid]["name"]
        sched_list = sched_by_emp[eguid]
        emp_entries.sort(key=lambda e: parse_ts(e.get("inDate")))
        per_shift = {}                       # index in sched_list -> facts being built

        for e in emp_entries:
            ci, co = parse_ts(e.get("inDate")), parse_ts(e.get("outDate"))
            si = min(range(len(sched_list)), key=lambda i: abs((sched_list[i]["start"] - ci).total_seconds()))
            sched = sched_list[si]
            sched_hrs = hours_between(sched["start"], sched["end"]) if sched["end"] else None
            breaks_parsed = parse_breaks(ci, e.get("breaks"))
            unpaid_break_hrs = sum(b["minutes"] for b in breaks_parsed if not b["paid"]) / 60.0
            worked_hrs = max(hours_between(ci, co) - unpaid_break_hrs, 0.0)

            flags, mbp_msgs, ot_msgs = [], [], []
            sev, msg = check_punctuality(sched["start"], ci, tuple(lateness_hist.get(eguid, [0, 0, 0])))
            if sev:
                flags.append((sev, msg))
            if co:
                mbp_flags, mbp_count = check_meal_break_penalties(worked_hrs, sched_hrs, breaks_parsed)
                flags += mbp_flags
                totals["mbp"] += mbp_count
                mbp_msgs = [m for s, m in mbp_flags if s == "RED" and m.startswith("MBP")]
                ot_flags = check_overtime(worked_hrs, weekly_hours.get(eguid, 0.0))
                flags += ot_flags
                ot_msgs = [m for s, m in ot_flags if s == "RED"]
                if any(("OT" in m or "DOUBLE" in m) and s == "RED" for s, m in ot_flags):
                    totals["ot_shifts"] += 1
                flags += check_schedule_adherence(sched["end"], co, worked_hrs, sched_hrs)
            else:
                flags.append(("ORANGE", "Missing clock-OUT (open time entry — fix before payroll)"))
            if len(days_worked.get(eguid, ())) >= 7:
                flags.append(("RED", "7th CONSECUTIVE DAY this workweek — 1.5x first 8 h, 2x after"))

            f = per_shift.setdefault(si, {
                "date": audit_day.isoformat(), "employee": name, "guid": eguid,
                "sched_start": sched["start"].isoformat(),
                "sched_end": sched["end"].isoformat() if sched["end"] else None,
                "scheduled": f"{fmt(sched['start'])}–{fmt(sched['end'])}",
                "sched_hrs": round(sched_hrs, 2) if sched_hrs else None,
                "first_in": ci, "last_out": None, "open": False, "worked_hrs": 0.0,
                "mbp": [], "ot": [], "no_show": False})
            f["first_in"] = min(f["first_in"], ci)
            if co:
                f["last_out"] = max(f["last_out"], co) if f["last_out"] else co
                f["worked_hrs"] += worked_hrs
            else:
                f["open"] = True
            f["mbp"] += mbp_msgs
            f["ot"] += ot_msgs

            if flags:
                br_items, br_total = break_details(e.get("breaks"))
                rows.append({
                    "employee": name,
                    "scheduled": f"{fmt(sched['start'])}–{fmt(sched['end'])}",
                    "actual": f"{fmt(ci)}–{fmt(co)}",
                    "hours": round(worked_hrs, 2) if co else None,
                    "week_hours": round(weekly_hours.get(eguid, 0.0), 1),
                    "breaks": br_items,
                    "break_total_unpaid_min": br_total,
                    "flags": [{"severity": s, "message": m} for s, m in flags],
                    "worst": max((s for s, _ in flags), key=lambda s: SEVERITY_RANK[s]),
                })

        for si, f in per_shift.items():
            sched = sched_list[si]
            late = (f["first_in"] - sched["start"]).total_seconds() / 60.0
            f["late_min"] = int(late) if late >= 1 else 0
            f["early_out_min"] = 0
            if sched["end"] and f["last_out"] and not f["open"]:
                early = (sched["end"] - f["last_out"]).total_seconds() / 60.0
                f["early_out_min"] = int(early) if early >= EARLY_OUT_GRACE_MIN else 0
            f["actual"] = f"{fmt(f['first_in'])}–{fmt(f['last_out'])}"
            f["worked_hrs"] = round(f["worked_hrs"], 2)
            f["first_in"] = f["first_in"].isoformat()
            f["last_out"] = f["last_out"].isoformat() if f["last_out"] else None
            facts.append(f)
        # A second scheduled shift the same day that nobody clocked in for is not
        # called a no-show here: split shifts are intentionally not flagged.

    for tguid, sch_list in sched_by_emp.items():
        if tguid in entries_by_emp:
            continue
        name = toast_emps.get(tguid, {}).get("name", tguid[:8])
        for sch in sch_list:
            sched_hrs = hours_between(sch["start"], sch["end"]) if sch["end"] else None
            rows.append({
                "employee": name,
                "scheduled": f"{fmt(sch['start'])}–{fmt(sch['end'])}",
                "actual": "no clock-in", "hours": None,
                "week_hours": round(weekly_hours.get(tguid, 0.0), 1),
                "breaks": [], "break_total_unpaid_min": 0,
                "flags": [{"severity": "RED", "message": "NO-SHOW: scheduled but never clocked in"}],
                "worst": "RED",
            })
            facts.append({
                "date": audit_day.isoformat(), "employee": name, "guid": tguid,
                "sched_start": sch["start"].isoformat(),
                "sched_end": sch["end"].isoformat() if sch["end"] else None,
                "scheduled": f"{fmt(sch['start'])}–{fmt(sch['end'])}",
                "sched_hrs": round(sched_hrs, 2) if sched_hrs else None,
                "first_in": None, "last_out": None, "open": False, "worked_hrs": 0.0,
                "mbp": [], "ot": [], "no_show": True, "late_min": 0, "early_out_min": 0,
                "actual": "no clock-in"})

    rows.sort(key=lambda r: -SEVERITY_RANK[r["worst"]])
    return ({"location": loc_name, "short": short, "totals": totals, "rows": rows}, facts)


# ----------------------------------------------------------------------------
# HTML report
# ----------------------------------------------------------------------------
def render_html(report):
    day = report["audit_date"]
    css_sev = {"RED": "#fdecea", "ORANGE": "#fff4e5", "YELLOW": "#fffde7"}
    parts = [f"""<div style="font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;max-width:820px;margin:auto;color:#1a1a1a">
<h2 style="margin-bottom:4px">Daily Labor Audit — {day}</h2>
<p style="margin-top:0;color:#666">Toast Time Entries vs 7Shifts Schedule · Meal Break Penalties &amp; OT</p>"""]

    for loc in report["locations"]:
        t = loc["totals"]
        parts.append(f"""<h3 style="border-bottom:2px solid #333;padding-bottom:4px">{loc['location']}</h3>
<p>Meal Break Penalties: <b>{t['mbp']}</b> (= {t['mbp']} hr premium pay) &nbsp;·&nbsp; OT shifts: <b>{t['ot_shifts']}</b></p>""")
        if not loc["rows"]:
            parts.append('<p style="color:#2e7d32"><b>&#10003; Clean day — no flags.</b></p>')
            continue
        parts.append("""<table style="border-collapse:collapse;width:100%;font-size:13px">
<tr style="background:#f5f5f5"><th style="text-align:left;padding:6px;border:1px solid #ddd">Employee</th>
<th style="text-align:left;padding:6px;border:1px solid #ddd">Scheduled (7Shifts)</th>
<th style="text-align:left;padding:6px;border:1px solid #ddd">Actual (Toast)</th>
<th style="text-align:left;padding:6px;border:1px solid #ddd">Breaks</th>
<th style="text-align:left;padding:6px;border:1px solid #ddd">Hrs (wk)</th>
<th style="text-align:left;padding:6px;border:1px solid #ddd">Flags</th></tr>""")
        for r in loc["rows"]:
            bg = css_sev[r["worst"]]
            flags_html = "<br>".join(f"{SEV_DOT[f['severity']]} {f['message']}" for f in r["flags"])
            hrs = f"{r['hours']:.1f}" if r["hours"] is not None else "—"
            brs = r.get("breaks") or []
            if brs:
                breaks_html = "<br>".join(
                    f"{b['start']}–{b['end']} · {b['minutes']}m {'paid' if b['paid'] else 'unpaid'}"
                    for b in brs)
                breaks_html += f"<br><b>Total unpaid: {r.get('break_total_unpaid_min', 0)}m</b>"
            else:
                breaks_html = "no break" if r["actual"] != "no clock-in" else "—"
            parts.append(f"""<tr style="background:{bg}">
<td style="padding:6px;border:1px solid #ddd"><b>{r['employee']}</b></td>
<td style="padding:6px;border:1px solid #ddd">{r['scheduled']}</td>
<td style="padding:6px;border:1px solid #ddd">{r['actual']}</td>
<td style="padding:6px;border:1px solid #ddd;white-space:nowrap">{breaks_html}</td>
<td style="padding:6px;border:1px solid #ddd">{hrs} ({r['week_hours']})</td>
<td style="padding:6px;border:1px solid #ddd">{flags_html}</td></tr>""")
        parts.append("</table>")

    parts.append('<p style="color:#999;font-size:11px;margin-top:24px">Automated report — verify against Toast before payroll action.</p></div>')
    return "\n".join(parts)


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def main():
    override = os.environ.get("AUDIT_DATE", "").strip()
    audit_day = date.fromisoformat(override) if override else (datetime.now(TZ).date() - timedelta(days=1))

    token = toast_token()
    company_id = env("SEVENSHIFTS_COMPANY_ID")
    ss_users = sevenshifts_users(company_id)

    report = {"audit_date": audit_day.isoformat(),
              "generated_at": datetime.now(TZ).isoformat(),
              "locations": [audit_location(loc, audit_day, token, company_id, ss_users)
                            for loc in LOCATIONS]}

    os.makedirs("out", exist_ok=True)
    with open(f"out/report_{audit_day.isoformat()}.json", "w") as f:
        json.dump(report, f, indent=2)
    with open(f"out/report_{audit_day.isoformat()}.html", "w") as f:
        f.write(render_html(report))

    mbp = sum(l["totals"]["mbp"] for l in report["locations"])
    print(f"Audit complete for {audit_day}: {mbp} meal break penalties across both locations.")


if __name__ == "__main__":
    main()
