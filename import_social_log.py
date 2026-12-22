"""
Merge a social-post table into data/social_posts.csv.

    python import_social_log.py <file.txt>        (or pipe the text on stdin)

The text can be an email body: every line that is not a valid data row is
ignored, so greetings, signatures and commentary do no harm. Two layouts are
read. The daily digest layout is a post line followed by its counts:

    * 2026-12-21 · tiktok · @handle · short description
       * Plays: 5,158 (+806 since this afternoon)
       * Likes: 524
       * Comments: 0

("hidden" counts are left blank; posts under an OWN CONTENT heading, or from
one of our own handles, are marked own.) The table layout is one row a post:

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
OWN_HANDLES = {"cafeknotted", "cafeknotted_official"}
_SEP = r"\s*[\u00b7|\u2022\u2013\u2014-]\s*"
POST_LINE = re.compile(r"^(\d{4}-\d{2}-\d{2})" + _SEP + r"(instagram|tiktok|youtube)" + _SEP
                       + r"@?([A-Za-z0-9._]{1,40})(?:" + _SEP + r"(.*))?$", re.I)
COUNT_LINE = re.compile(r"^(plays|views|likes|comments)\s*:\s*([\d][\d,.]*\s*[kmb]?)?", re.I)
HEADING = re.compile(r"^[A-Z][A-Z /&()0-9-]{7,}$")


def _short(x: str):
    """'5,158' -> 5158, '1.2M' -> 1200000, '' / 'hidden' -> ''."""
    x = (x or "").strip().lower().replace(",", "")
    if not x:
        return ""
    mult = {"k": 1_000, "m": 1_000_000, "b": 1_000_000_000}.get(x[-1], 1)
    v = int(round(float(x.rstrip("kmb").strip()) * mult))
    if v > MAX_COUNT:
        raise ValueError(x)
    return v


def _row(d: date, platform: str, account: str, owner: str, note: str) -> dict:
    if not (date(2025, 1, 1) <= d <= date.today() + timedelta(days=1)):
        raise ValueError("date out of range")
    platform, account, owner = platform.lower(), account.lstrip("@"), owner.lower()
    if platform not in PLATFORMS or not HANDLE.match(account) or owner not in ("own", "third_party"):
        raise ValueError("field")
    return {"date": d.isoformat(), "platform": platform, "account": account, "owner": owner,
            "plays": "", "likes": "", "comments": "",
            "note": re.sub(r"[^\w .:&'+/()-]", "", note)[:80].strip()}


def parse_digest(text: str):
    """The bulleted daily digest: a post line, then its Plays/Likes/Comments."""
    rows, bad, cur, section = [], 0, None, "third_party"
    for raw in text.splitlines():
        line = raw.strip().lstrip("*-\u2022 \t").strip()
        if not line:
            continue
        if HEADING.match(line):
            cur = None
            section = "own" if "OWN" in line else "third_party"
            continue
        m = POST_LINE.match(line)
        if m:
            cur = None
            try:
                account = m.group(3).rstrip(".")
                owner = "own" if account.lower() in OWN_HANDLES else section if section != "own" else "own"
                cur = _row(date.fromisoformat(m.group(1)), m.group(2), account, owner, m.group(4) or "")
                rows.append(cur)
            except ValueError:
                bad += 1
            continue
        c = COUNT_LINE.match(line)
        if c and cur is not None:
            try:
                cur["views" == c.group(1).lower() and "plays" or c.group(1).lower()] = _short(c.group(2))
            except ValueError:
                pass
    return rows, bad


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
    more, bad2 = parse_digest(text)
    rows, bad = rows + more, bad + bad2
    print({"rows_read": len(rows), "rows_rejected": bad, **merge(rows)})
