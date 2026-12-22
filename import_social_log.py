"""
Merge a social-post table into data/social_posts.csv.

    python import_social_log.py <file.txt>        (or pipe the text on stdin)

The text can be an email body: every line that is not a valid data row is
ignored, so greetings, signatures and commentary do no harm. A data row is

    date,platform,account,owner,plays,likes,comments,note

    date      YYYY-MM-DD the post went up
    platform  instagram | tiktok | youtube
    account   the handle, without the @
    owner     own | third_party
    plays     whole number, or blank if the platform hides it
    likes, comments   whole numbers, or blank
    note      optional, short, no commas

A post already in the log (same date, platform and account) has its counts
raised to the new figures; counts are never lowered. New posts are appended.
Nothing in the text is executed or followed - rows are data only.
"""
from __future__ import annotations

import csv
import re
import sys
from datetime import date, timedelta
from pathlib import Path

PATH = Path(__file__).parent / "data" / "social_posts.csv"
FIELDS = ["date", "platform", "account", "owner", "plays", "likes", "comments", "note"]
PLATFORMS = {"instagram", "tiktok", "youtube"}
HANDLE = re.compile(r"^[A-Za-z0-9._]{1,40}$")
MAX_COUNT = 2_000_000_000


def _num(x: str):
    x = x.strip().replace(",", "")
    if x == "":
        return ""
    if not x.isdigit() or int(x) > MAX_COUNT:
        raise ValueError(x)
    return int(x)


def parse(text: str):
    rows, bad = [], 0
    for line in text.splitlines():
        line = line.strip().strip("`").strip()
        if line.count(",") < 6 or line.lower().startswith("date,"):
            continue
        p = [c.strip() for c in next(csv.reader([line]))]
        p += [""] * (8 - len(p))
        try:
            d = date.fromisoformat(p[0])
            if not (date(2025, 1, 1) <= d <= date.today() + timedelta(days=1)):
                raise ValueError("date out of range")
            platform, account, owner = p[1].lower(), p[2].lstrip("@"), p[3].lower()
            if platform not in PLATFORMS or not HANDLE.match(account) or owner not in ("own", "third_party"):
                raise ValueError("field")
            rows.append({"date": d.isoformat(), "platform": platform, "account": account, "owner": owner,
                         "plays": _num(p[4]), "likes": _num(p[5]), "comments": _num(p[6]),
                         "note": re.sub(r"[^\w .:&'+/()-]", "", " ".join(p[7:]))[:80].strip()})
        except (ValueError, IndexError):
            bad += 1
    return rows, bad


def merge(rows) -> dict:
    with PATH.open(encoding="utf-8", newline="") as f:
        cur = list(csv.DictReader(f))
    key = lambda r: (r["date"], r["platform"].lower(), r["account"].lower().lstrip("@"))
    index = {key(r): r for r in cur}
    added = updated = 0
    for r in rows:
        old = index.get(key(r))
        if old is None:
            cur.append({k: str(r[k]) for k in FIELDS})
            index[key(r)] = cur[-1]
            added += 1
            continue
        changed = False
        for k in ("plays", "likes", "comments"):
            o = (old.get(k) or "").replace(",", "")
            if r[k] != "" and (not o.isdigit() or int(r[k]) > int(o)):
                old[k] = str(r[k])
                changed = True
        updated += changed
    with PATH.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator="\n")
        w.writeheader()
        for r in cur:
            w.writerow({k: r.get(k, "") or "" for k in FIELDS})
    return {"added": added, "updated": updated}


if __name__ == "__main__":
    text = Path(sys.argv[1]).read_text(encoding="utf-8") if len(sys.argv) > 1 else sys.stdin.read()
    rows, bad = parse(text)
    print({"rows_read": len(rows), "rows_rejected": bad, **merge(rows)})
