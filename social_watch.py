"""
Social posts vs sales.

data/social_posts.csv is a log of posts about the store (third-party and our
own): date, platform, account, owner, plays, likes, comments, note. This module
measures what followed each sizeable post - sales in the 7 days after it
against the 7 days up to and including it - and reports whether a post big
enough to matter is live right now.

What a year of history shows (refitted from the log on every run):
  * two of the three posts above VIRAL_PLAYS were followed by very large lifts,
    within a day; the third (the largest by plays) was followed by none;
  * posts between MID_PLAYS and VIRAL_PLAYS show no consistent lift.
There are too few viral cases to set an automatic multiplier, so a live viral
post is FLAGGED on the dashboard with what the past ones did, not auto-applied.
The weighted baseline absorbs a real lift after one full week.
"""
from __future__ import annotations

import csv
import statistics as st
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, List, Optional

DATA_DIR = Path(__file__).parent / "data"
VIRAL_PLAYS = 500_000     # combined plays across platforms for one creator's post
MID_PLAYS = 40_000
WATCH_DAYS = 14           # how long a viral post stays flagged
CLUSTER_DAYS = 10         # posts this close to a viral one cannot be read separately


def _handle(a: str) -> str:
    return a.lower().replace(".", "").replace("_", "")


def load_posts(data_dir: Path = DATA_DIR) -> List[dict]:
    out: List[dict] = []
    try:
        with (data_dir / "social_posts.csv").open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                try:
                    d = date.fromisoformat(r["date"].strip())
                except (KeyError, ValueError):
                    continue
                plays = (r.get("plays") or "").replace(",", "").strip()
                out.append({"date": d, "platform": (r.get("platform") or "").strip(),
                            "account": (r.get("account") or "").strip(),
                            "owner": (r.get("owner") or "").strip(),
                            "plays": int(plays) if plays.isdigit() else None,
                            "likes": int((r.get("likes") or "0").replace(",", "") or 0),
                            "note": (r.get("note") or "").strip()})
    except OSError:
        pass
    return out


def _merged(posts: List[dict]) -> List[dict]:
    """One row per creator per post: the same video on Instagram, TikTok and
    YouTube within a few days counts once, with plays added together."""
    out: List[dict] = []
    for p in sorted(posts, key=lambda x: x["date"]):
        if p["plays"] is None:
            continue
        for m in out:
            if (_handle(m["account"]) == _handle(p["account"]) and p["platform"] not in m["platforms"]
                    and abs((p["date"] - m["date"]).days) <= CLUSTER_DAYS):
                m["plays"] += p["plays"]
                m["platforms"].add(p["platform"])
                break
        else:
            out.append({**p, "platforms": {p["platform"]}})
    return out


def _lift(sales: Dict[date, float], d: date) -> Optional[float]:
    before = [sales.get(d - timedelta(days=i), 0) for i in range(7)]
    after = [sales.get(d + timedelta(days=i), 0) for i in range(1, 8)]
    if sum(1 for v in before if v > 0) < 6 or sum(1 for v in after if v > 0) < 6:
        return None
    return (sum(after) / sum(before) - 1) * 100


def summary(data_dir: Path = DATA_DIR) -> dict:
    import demand_model
    sales = demand_model.load_sales(data_dir)
    posts = load_posts(data_dir)
    merged = _merged(posts)
    viral = [m for m in merged if m["plays"] >= VIRAL_PLAYS]
    for v in viral:
        v["lift"] = _lift(sales, v["date"])
        v["later"] = {}
        base = sum(sales.get(v["date"] - timedelta(days=i), 0) for i in range(7))
        for wk in (2, 4, 6):
            seg = [sales.get(v["date"] + timedelta(days=7 * (wk - 1) + i), 0) for i in range(1, 8)]
            if base and sum(1 for x in seg if x > 0) >= 6:
                v["later"][wk] = (sum(seg) / base - 1) * 100
    mid = []
    for m in merged:
        if not (MID_PLAYS <= m["plays"] < VIRAL_PLAYS):
            continue
        if any(abs((m["date"] - v["date"]).days) <= CLUSTER_DAYS for v in viral):
            continue
        lf = _lift(sales, m["date"])
        if lf is not None:
            mid.append({**m, "lift": lf})
    return {"viral": viral, "mid": mid,
            "latest": max((p["date"] for p in posts), default=None), "count": len(posts)}


def _plays(n: int) -> str:
    return f"{n / 1e6:.1f}M" if n >= 1e6 else f"{n / 1e3:.0f}K"


def week_note(week_dates: List[date], data_dir: Path = DATA_DIR) -> Optional[dict]:
    """{what, flag, detail} for the week's callout table, or None with no log."""
    s = summary(data_dir)
    if not s["count"]:
        return None
    first, last = week_dates[0], week_dates[-1]
    measured = [v for v in s["viral"] if v.get("lift") is not None]
    live = [v for v in s["viral"] if first - timedelta(days=WATCH_DAYS) <= v["date"] <= last]
    measured = [v for v in measured if v not in live]
    past = "; ".join(f"@{v['account']} {v['date']:%b} {v['date'].day} ({_plays(v['plays'])} plays) {v['lift']:+.0f}%"
                     for v in measured)
    detail = ""
    if past:
        detail += (f"Posts above {_plays(VIRAL_PLAYS)} plays, sales in the next 7 days against the 7 before: "
                   f"{past}. ")
        vl = [v["lift"] for v in measured]
        if min(vl) < 15 <= max(vl):
            detail += (f"Where a lift came it arrived within a day of posting, but {sum(1 for x in vl if x < 15)} of "
                       f"{len(vl)} brought none, so play count alone does not predict it. Watch the first "
                       "two days of sales after a big post.")
        else:
            detail += (f"Only {len(vl)} case{'s' if len(vl) != 1 else ''}, so the size is a guide, not a rule.")
        tails = [f"@{v['account']} " + ", ".join(f"wk {k} {x:+.0f}%" for k, x in sorted(v['later'].items()))
                 for v in measured if v.get("later") and v not in live]
        if tails:
            detail += " How it held afterward: " + "; ".join(tails) + "."
    if s["mid"]:
        lifts = [m["lift"] for m in s["mid"]]
        top = max(s["mid"], key=lambda m: m["lift"])
        detail += (f" Posts of {_plays(MID_PLAYS)}–{_plays(VIRAL_PLAYS)} plays ({len(lifts)} of them): "
                   f"{min(lifts):+.0f}% to {max(lifts):+.0f}%, median {st.median(lifts):+.0f}%, "
                   f"{sum(1 for x in lifts if x < 0)} down and {sum(1 for x in lifts if x >= 0)} up"
                   f" (largest: @{top['account']} {top['date']:%b} {top['date'].day}"
                   + (f", {top['note']}" if top["note"] else "") + "). No dependable lift at that size.")
    if live:
        v = max(live, key=lambda x: x["plays"])
        what = f"Viral post logged: @{v['account']} on {v['date']:%b} {v['date'].day}, {_plays(v['plays'])} plays"
        detail = ("Not applied automatically. The projection only picks a lift up once a full week of it is "
                  "in the weighted average, so this week is likely to run above the number shown. " + detail)
        return {"what": what, "flag": "watch", "detail": detail.strip()}
    latest = f"{s['latest']:%b} {s['latest'].day}, {s['latest'].year}" if s["latest"] else "n/a"
    return {"what": f"No post above {_plays(VIRAL_PLAYS)} plays in the last {WATCH_DAYS} days (log runs to {latest})",
            "flag": "none", "detail": detail.strip()}
