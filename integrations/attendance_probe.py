"""
One-off, read-only probe: which fields do 7shifts and Toast expose for an
attendance tracker? Prints FIELD NAMES AND COUNTS ONLY - never a name, id,
email, wage, note or any other value tied to a person. The Actions log of this
repository is public.
"""
from __future__ import annotations

import os
import sys
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from integrations import sevenshifts_sync as ss                       # noqa: E402
from integrations.toast_sync import _get_token, _http_json, _cfg      # noqa: E402

SAFE_ENUMS = {"attendance_status", "status", "category", "type", "draft", "deleted", "open",
              "paid", "missed", "active", "approved", "partial"}


def keys(rows, label):
    ks = Counter()
    for r in rows:
        if isinstance(r, dict):
            ks.update(r.keys())
    print(f"  {label}: {len(rows)} rows; fields = {sorted(ks)}")


def enums(rows, label):
    for k in sorted(SAFE_ENUMS):
        vals = Counter()
        for r in rows:
            if isinstance(r, dict) and k in r and isinstance(r[k], (str, bool, int, type(None))):
                v = r[k]
                if isinstance(v, str) and (len(v) > 24 or "@" in v or " " in v):
                    v = "<text>"
                vals[v] += 1
        if vals and len(vals) <= 12:
            print(f"    {label}.{k}: {dict(vals)}")


def paged(path, params):
    out, cursor = [], None
    for _ in range(40):
        p = dict(params, limit=200)
        if cursor:
            p["cursor"] = cursor
        resp = ss._get(path, p)
        out.extend(resp.get("data", []) or [])
        cursor = ((resp.get("meta") or {}).get("cursor") or {}).get("next")
        if not cursor:
            break
    return out


def attempt(label, fn):
    try:
        return fn()
    except Exception as e:                      # noqa: BLE001
        msg = str(e)
        code = next((c for c in ("400", "401", "403", "404", "422", "429", "500") if f"-> {c}" in msg or f" {c}" in msg[:60]), "?")
        print(f"  {label}: FAILED ({type(e).__name__}, http {code})")
        return None


def main():
    end = date.today() - timedelta(days=1)
    start = end - timedelta(days=20)
    cid, loc = ss._cfg("SEVENSHIFTS_COMPANY_ID"), ss._cfg("SEVENSHIFTS_LOCATION_ID")
    win = {"start[gte]": f"{start}T00:00:00", "start[lte]": f"{end}T23:59:59"}

    print("== 7shifts ==")
    shifts = attempt("shifts", lambda: paged(f"/company/{cid}/shifts", dict(win, location_id=loc))) or []
    keys(shifts, "shifts"); enums(shifts, "shifts")
    late = [s.get("late_minutes") for s in shifts if isinstance(s, dict) and s.get("late_minutes")]
    print(f"    shifts with late_minutes > 0: {len(late)}")
    users = attempt("users", lambda: paged(f"/company/{cid}/users", {"location_id": loc})) or []
    keys(users, "users"); enums(users, "users")
    punches = attempt("time_punches", lambda: paged(f"/company/{cid}/time_punches",
                      {"location_id": loc, "clocked_in[gte]": f"{start}T00:00:00", "clocked_in[lte]": f"{end}T23:59:59"})) or []
    keys(punches, "time_punches"); enums(punches, "time_punches")
    if punches and isinstance(punches[0].get("breaks"), list):
        keys([b for p in punches for b in (p.get("breaks") or [])], "time_punches.breaks")
    toff = attempt("time_off", lambda: paged(f"/company/{cid}/time_off", {"location_id": loc})) or []
    keys(toff, "time_off"); enums(toff, "time_off")
    for extra in ("time_off_settings", "roles", "departments"):
        rows = attempt(extra, lambda e=extra: paged(f"/company/{cid}/{e}", {"location_id": loc}))
        if rows is not None:
            keys(rows, extra)
    for ev in ("shift_feedback", "log_book_comments", "events"):
        rows = attempt(ev, lambda e=ev: paged(f"/company/{cid}/{e}", {"location_id": loc}))
        if rows is not None:
            keys(rows, ev)

    print("== Toast ==")
    host, guid = _cfg("TOAST_HOSTNAME", required=True), _cfg("TOAST_RESTAURANT_GUID", required=True)
    headers = {"Authorization": f"Bearer {_get_token()}", "Toast-Restaurant-External-ID": guid}
    emps = attempt("employees", lambda: _http_json(f"https://{host}/labor/v1/employees", headers=headers)) or []
    keys(emps, "employees"); enums(emps, "employees")
    entries = []
    d = end - timedelta(days=6)
    while d <= end:
        got = attempt(f"timeEntries", lambda d=d: _http_json(
            f"https://{host}/labor/v1/timeEntries?businessDate={d:%Y%m%d}", headers=headers))
        entries.extend(got or [])
        d += timedelta(days=1)
    keys(entries, "timeEntries (7 days)")
    brks = [b for e in entries for b in (e.get("breaks") or []) if isinstance(b, dict)]
    keys(brks, "timeEntries.breaks"); enums(brks, "timeEntries.breaks")
    print(f"    breaks without both times: {sum(1 for b in brks if not (b.get('inDate') and b.get('outDate')))}")
    print(f"    entries with overtimeHours > 0: {sum(1 for e in entries if (e.get('overtimeHours') or 0) > 0)}")
    print(f"    entries flagged autoClockedOut: {sum(1 for e in entries if e.get('autoClockedOut'))}")
    shifts_t = attempt("toast shifts", lambda: _http_json(
        f"https://{host}/labor/v1/shifts?startDate={end - timedelta(days=6)}T00:00:00.000-0800&endDate={end}T23:59:59.000-0800",
        headers=headers))
    if shifts_t is not None:
        keys(shifts_t, "toast scheduled shifts")

    print("== Can the two rosters be matched? (counts only) ==")
    def norm(x):
        return "".join(ch for ch in str(x or "").lower() if ch.isalnum())
    t_email = {norm(e.get("email")) for e in emps if e.get("email") and not e.get("deleted")}
    s_email = {norm(u.get("email")) for u in users if u.get("email")}
    t_name = {norm(e.get("firstName")) + "|" + norm(e.get("lastName")) for e in emps if not e.get("deleted")}
    s_name = {norm(u.get("first_name")) + "|" + norm(u.get("last_name")) for u in users}
    worked = {(e.get("employeeReference") or {}).get("guid") for e in entries}
    print(f"  Toast employees (not deleted): {sum(1 for e in emps if not e.get('deleted'))}; "
          f"with a time entry in the last 7 days: {len(worked - {None})}")
    print(f"  7shifts users at this location: {len(users)}")
    print(f"  matched by email: {len(t_email & s_email)}; matched by first+last name: {len(t_name & s_name)}")
    ext = sum(1 for e in emps if e.get("externalEmployeeId"))
    print(f"  Toast employees with externalEmployeeId: {ext}; 7shifts users with employee_id/punch_id: "
          f"{sum(1 for u in users if u.get('employee_id') or u.get('punch_id'))}")


if __name__ == "__main__":
    main()
