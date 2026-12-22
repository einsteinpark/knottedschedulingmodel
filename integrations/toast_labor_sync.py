"""
Toast Labor API -> actualized labor per day (FOH/BOH split, costed).

Pulls clock-in TIME ENTRIES for a date range and splits them by job:
    Barista / Cashier  -> FOH
    Production Cook     -> BOH
Everything else (managers, salaried roles) is skipped — only hourly FOH/BOH
counts here. Each entry is costed by its Toast hourly wage (overtime at 1.5x),
falling back to config role wages if an entry has no wage.

Writes data/actual_labor.csv (enriched format the dashboard reads):
    date, foh_hours, foh_cost, boh_hours, boh_cost, total_hours

CREDENTIALS COME FROM ENVIRONMENT VARIABLES ONLY (shared with toast_sync).
Requires the LABOR scope on the Toast API credential. Never print wages/tokens.

This is best-effort: run_weekly wraps the call so a missing scope or API hiccup
degrades to "no actual labor yet" (dashboard shows 'pending') instead of failing
the daily run.
"""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List

import config
from .toast_sync import _get_token, _http_json, _cfg


def _classify_job(title: str):
    """Map a Toast job title to 'foh' | 'boh' | None (skip)."""
    t = (title or "").lower()
    if "barista" in t or "cashier" in t or "front of house" in t:
        return "foh"
    if "cook" in t or "kitchen" in t or "production" in t or "back of house" in t:
        return "boh"
    return None


def _fetch_jobs(host: str, headers: dict) -> Dict[str, str]:
    """{jobGuid: title} from /labor/v1/jobs."""
    jobs: Dict[str, str] = {}
    data = _http_json(f"https://{host}/labor/v1/jobs", headers=headers)
    for j in (data or []):
        g = j.get("guid")
        if g:
            jobs[g] = j.get("title") or j.get("name") or ""
    return jobs


def _fetch_time_entries(host: str, headers: dict, start: date, end: date) -> List[dict]:
    """Time entries per business date (mirrors the ordersBulk businessDate pattern)."""
    out: List[dict] = []
    d = start
    while d <= end:
        url = f"https://{host}/labor/v1/timeEntries?businessDate={d.strftime('%Y%m%d')}"
        batch = _http_json(url, headers=headers)
        if isinstance(batch, list):
            out.extend(batch)
        d += timedelta(days=1)
    return out


def _entry_hours(te: dict) -> tuple:
    """(regular_hours, overtime_hours) for a time entry, with an in/out fallback."""
    reg = te.get("regularHours")
    ot = te.get("overtimeHours")
    try:
        reg = float(reg) if reg is not None else 0.0
        ot = float(ot) if ot is not None else 0.0
    except (TypeError, ValueError):
        reg = ot = 0.0
    if reg + ot <= 0:
        # Fall back to clocked in/out duration (only if fully clocked out).
        try:
            a = datetime.fromisoformat(te["inDate"].replace("Z", "+00:00"))
            b = datetime.fromisoformat(te["outDate"].replace("Z", "+00:00"))
            reg = max(0.0, (b - a).total_seconds() / 3600.0)
            ot = 0.0
        except (KeyError, ValueError, TypeError, AttributeError):
            pass
    return reg, ot


def _aggregate(entries: List[dict], jobs: Dict[str, str],
               foh_default: float, boh_default: float) -> Dict[date, Dict[str, float]]:
    """Pure aggregation (unit-testable): time entries -> per-day FOH/BOH hours+cost."""
    by_day: Dict[date, Dict[str, float]] = defaultdict(
        lambda: {"foh_hours": 0.0, "foh_cost": 0.0,
                 "boh_hours": 0.0, "boh_cost": 0.0, "total_hours": 0.0})
    for te in entries:
        if te.get("deleted"):
            continue
        bd = te.get("businessDate")
        try:
            if bd:
                d = datetime.strptime(str(bd), "%Y%m%d").date()
            else:
                d = datetime.fromisoformat(te["inDate"].replace("Z", "+00:00")).date()
        except (KeyError, ValueError, TypeError, AttributeError):
            continue
        reg, ot = _entry_hours(te)
        hrs = reg + ot
        if hrs <= 0:
            continue
        jref = te.get("jobReference") or {}
        jguid = jref.get("guid") if isinstance(jref, dict) else None
        dept = _classify_job(jobs.get(jguid, ""))
        wage = te.get("hourlyWage")
        try:
            wage = float(wage) if wage else None
        except (TypeError, ValueError):
            wage = None
        rec = by_day[d]
        rec["total_hours"] += hrs
        if dept == "foh":
            w = wage if wage else foh_default
            rec["foh_hours"] += hrs
            rec["foh_cost"] += reg * w + ot * w * 1.5
        elif dept == "boh":
            w = wage if wage else boh_default
            rec["boh_hours"] += hrs
            rec["boh_cost"] += reg * w + ot * w * 1.5
    return dict(by_day)


def labor_by_day(start: date, end: date) -> Dict[date, Dict[str, float]]:
    host = _cfg("TOAST_HOSTNAME", required=True)
    guid = _cfg("TOAST_RESTAURANT_GUID", required=True)
    token = _get_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Toast-Restaurant-External-ID": guid,
    }
    jobs = _fetch_jobs(host, headers)
    entries = _fetch_time_entries(host, headers, start, end)
    foh_default = float(getattr(config, "AVG_FOH_WAGE", 20.0))
    boh_default = float(getattr(config, "AVG_BOH_WAGE", 21.0))
    return _aggregate(entries, jobs, foh_default, boh_default)


def write_actual_labor(data_dir: Path, start: date, end: date) -> dict:
    """Pull Toast clock-in labor for [start, end] and MERGE it into
    actual_labor.csv. Rows for dates outside the pulled range are kept, so a
    completed week's labor survives the roll-over (the Previous Week tab reads
    it). Pulled dates overwrite their existing rows (late clock-out edits)."""
    if start > end:
        return {"days": 0, "note": "no completed days in range"}
    entries, jobs = _pull(start, end)
    by_day = _aggregate(entries, jobs,
                        float(getattr(config, "AVG_FOH_WAGE", 20.0)),
                        float(getattr(config, "AVG_BOH_WAGE", 21.0)))
    # Per-shift clock-in / clock-out / break times for the day charts. Best
    # effort: a problem here must never cost the day's labor totals.
    shift_note = None
    try:
        from .toast_sync import _tz
        shift_note = write_actual_shifts(data_dir, _shift_rows(entries, jobs, _tz()), start, end)
    except Exception as e:  # noqa: BLE001
        shift_note = f"skipped: {type(e).__name__}"
    path = data_dir / "actual_labor.csv"
    cols = ["date", "foh_hours", "foh_cost", "boh_hours", "boh_cost", "total_hours"]
    rows: Dict[str, List[str]] = {}
    if path.exists():
        with path.open() as f:
            for r in csv.DictReader(f):
                key = (r.get("date") or "").strip()
                if key:
                    rows[key] = [key] + [r.get(c, "") or "" for c in cols[1:]]
    for d, r in by_day.items():
        rows[d.isoformat()] = [d.isoformat(),
                               f'{r["foh_hours"]:.1f}', f'{r["foh_cost"]:.2f}',
                               f'{r["boh_hours"]:.1f}', f'{r["boh_cost"]:.2f}',
                               f'{r["total_hours"]:.1f}']
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for key in sorted(rows):
            w.writerow(rows[key])
    return {
        "days": len(by_day),
        "foh_cost": round(sum(r["foh_cost"] for r in by_day.values()), 2),
        "boh_cost": round(sum(r["boh_cost"] for r in by_day.values()), 2),
        "total_hours": round(sum(r["total_hours"] for r in by_day.values()), 1),
        "shifts": shift_note,
    }


# -----------------------------------------------------------------------------
# Per-shift detail (clock-in, clock-out, breaks) for the day charts
# -----------------------------------------------------------------------------
# data/actual_shifts.csv:  date, dept, job, start_min, end_min, breaks
#   start_min / end_min   minutes after local midnight of the business date
#   breaks                "735-765u;600-610p"  (u = unpaid meal, p = paid rest)
# The repository and the published page are public, so this file carries NO
# employee names, ids or wages - only the job title and the times.

SHIFT_COLS = ["date", "dept", "job", "start_min", "end_min", "breaks"]


def _pull(start: date, end: date):
    host = _cfg("TOAST_HOSTNAME", required=True)
    guid = _cfg("TOAST_RESTAURANT_GUID", required=True)
    headers = {"Authorization": f"Bearer {_get_token()}",
               "Toast-Restaurant-External-ID": guid}
    return _fetch_time_entries(host, headers, start, end), _fetch_jobs(host, headers)


def _ts(x):
    """Toast timestamp ('2026-12-14T15:02:11.000+0000' or ...Z) -> aware datetime."""
    if not x:
        return None
    s = str(x).strip().replace("Z", "+00:00")
    m = re.match(r"^(.*[+-]\d{2})(\d{2})$", s)
    if m:
        s = f"{m.group(1)}:{m.group(2)}"
    try:
        t = datetime.fromisoformat(s)
    except ValueError:
        return None
    if t.tzinfo is None:
        from datetime import timezone
        t = t.replace(tzinfo=timezone.utc)
    return t


def _job_label(title: str) -> str:
    t = re.sub(r"[^A-Za-z &/-]", "", title or "").strip()
    return t[:28] or "Staff"


def _shift_rows(entries: List[dict], jobs: Dict[str, str], tz) -> Dict[date, List[list]]:
    """Pure (unit-testable): time entries -> {business date: [csv rows]}."""
    out: Dict[date, List[list]] = defaultdict(list)
    for te in entries:
        if te.get("deleted"):
            continue
        a, b = _ts(te.get("inDate")), _ts(te.get("outDate"))
        if not a or not b or not (300 <= (b - a).total_seconds() <= 20 * 3600):
            continue      # still clocked in, a clock-in slip, or a forgotten clock-out
        bd = te.get("businessDate")
        try:
            d = datetime.strptime(str(bd), "%Y%m%d").date() if bd else a.astimezone(tz).date()
        except ValueError:
            continue
        midnight = datetime(d.year, d.month, d.day, tzinfo=tz)

        def mins(t):
            return int(round((t - midnight).total_seconds() / 60))

        jref = te.get("jobReference") or {}
        title = jobs.get(jref.get("guid") if isinstance(jref, dict) else None, "")
        dept = _classify_job(title) or "other"
        brks = []
        for br in te.get("breaks") or []:
            if not isinstance(br, dict) or br.get("missed"):
                continue
            x, y = _ts(br.get("inDate")), _ts(br.get("outDate"))
            if x and y and a <= x < y <= b:
                brks.append((mins(x), mins(y), "p" if br.get("paid") else "u"))
        out[d].append([d.isoformat(), dept, _job_label(title), mins(a), mins(b),
                       ";".join(f"{s}-{e}{k}" for s, e, k in sorted(brks))])
    return dict(out)


def write_actual_shifts(data_dir: Path, by_day: Dict[date, List[list]],
                        start: date, end: date) -> str:
    """Merge into actual_shifts.csv: dates inside [start, end] are replaced by
    what was just pulled, everything else is kept."""
    path = data_dir / "actual_shifts.csv"
    keep: List[list] = []
    if path.exists():
        with path.open(newline="") as f:
            for r in csv.DictReader(f):
                try:
                    d = date.fromisoformat((r.get("date") or "").strip())
                except ValueError:
                    continue
                if not (start <= d <= end):
                    keep.append([r.get(c, "") or "" for c in SHIFT_COLS])
    new = [row for rows in by_day.values() for row in rows]
    order = {"foh": 0, "boh": 1, "other": 2}
    rows = sorted(keep + new, key=lambda r: (r[0], order.get(r[1], 3), int(r[3])))
    with path.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(SHIFT_COLS)
        w.writerows(rows)
    return f"{len(new)} shifts over {len(by_day)} days"


def _avg_wages(entries: List[dict], jobs: Dict[str, str]) -> dict:
    """Pure: time entries -> hours-weighted average wage per position.
    Returns {'foh_wage','boh_wage','foh_hours','boh_hours'} (wage None if no hrs)."""
    agg = {"foh": [0.0, 0.0], "boh": [0.0, 0.0]}  # dept -> [wage*hours, hours]
    for te in entries:
        if te.get("deleted"):
            continue
        reg, ot = _entry_hours(te)
        hrs = reg + ot
        if hrs <= 0:
            continue
        jref = te.get("jobReference") or {}
        jguid = jref.get("guid") if isinstance(jref, dict) else None
        dept = _classify_job(jobs.get(jguid, ""))
        wage = te.get("hourlyWage")
        try:
            wage = float(wage) if wage else None
        except (TypeError, ValueError):
            wage = None
        if dept not in ("foh", "boh") or wage is None or wage <= 0:
            continue
        agg[dept][0] += wage * hrs
        agg[dept][1] += hrs
    out = {}
    for dept in ("foh", "boh"):
        wsum, hsum = agg[dept]
        out[f"{dept}_wage"] = round(wsum / hsum, 2) if hsum else None
        out[f"{dept}_hours"] = round(hsum, 1)
    return out


def derive_position_wages(start: date, end: date) -> dict:
    """Rolling hours-weighted average hourly wage per position from Toast clock-in
    over [start, end]. FOH = Barista/Cashier, BOH = Production Cook."""
    host = _cfg("TOAST_HOSTNAME", required=True)
    guid = _cfg("TOAST_RESTAURANT_GUID", required=True)
    token = _get_token()
    headers = {
        "Authorization": f"Bearer {token}",
        "Toast-Restaurant-External-ID": guid,
    }
    jobs = _fetch_jobs(host, headers)
    entries = _fetch_time_entries(host, headers, start, end)
    return _avg_wages(entries, jobs)
