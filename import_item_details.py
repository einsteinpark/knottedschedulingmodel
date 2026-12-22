"""
Import a Toast "Item Selection Details" export into data/Item_hourly.csv.

    python import_item_details.py <export.csv> [<export.csv> ...]

Adds history for the tracked items (item_hourly.TRACKED_ITEMS) for days the
daily Toast sync never covered. Rules:

  * voided lines are dropped; quantity is summed by the hour the item was sent
  * a day is imported only if the file is COMPLETE for it - the file's net
    sales for the day must be within 5% of the day's known net sales. Toast
    cuts large exports off at a row limit, which leaves the last day partial.
  * days already in Item_hourly.csv are left alone (the live sync owns them)

An item's baseline starts at its first sale (item_hourly._weighted_item_baseline),
so days before a launch never count as zero-sales days for that item.
"""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

import demand_model
from item_hourly import TRACKED_ITEMS

DATA = Path(__file__).parent / "data"
TOLERANCE = 0.05


def read_export(path: Path):
    net = defaultdict(float)
    qty = defaultdict(float)
    with path.open(encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if (r.get("Void?") or "").strip().lower() == "true":
                continue
            try:
                t = datetime.strptime(r["Sent Date"].strip(), "%m/%d/%y %I:%M %p")
                net[t.date()] += float(r.get("Net Price") or 0)
                q = float(r.get("Qty") or 0)
            except (KeyError, ValueError):
                continue
            item = (r.get("Menu Item") or "").strip()
            if item in TRACKED_ITEMS and q:
                qty[(t.date(), t.hour, item)] += q
    return net, qty


def main(paths):
    sales = demand_model.load_sales(DATA)
    out = DATA / "Item_hourly.csv"
    rows = {}
    with out.open(newline="") as f:
        for r in csv.DictReader(f):
            rows[(r["date"], int(r["hour"]), r["item"])] = r["qty"]
    have = {date.fromisoformat(k[0]) for k in rows}
    added, partial, kept = set(), [], set()
    for p in paths:
        net, qty = read_export(Path(p))
        complete = set()
        for d, v in net.items():
            known = sales.get(d, 0)
            if known > 0 and abs(v / known - 1) <= TOLERANCE:
                complete.add(d)
            elif known > 0:
                partial.append((d, v / known))
        for (d, h, item), q in qty.items():
            if d in have:
                kept.add(d)
            elif d in complete:
                rows[(d.isoformat(), h, item)] = str(int(round(q)))
                added.add(d)
    with out.open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "hour", "item", "qty"])
        for k in sorted(rows):
            w.writerow([k[0], k[1], k[2], rows[k]])
    print(f"added {len(added)} days" + (f" ({min(added)} to {max(added)})" if added else ""))
    print(f"left alone (already synced): {len(kept)} days")
    for d, ratio in sorted(partial):
        print(f"skipped {d}: file has {ratio:.0%} of that day's sales (incomplete or mismatched)")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1:])
