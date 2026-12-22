"""
Item-level hourly data loader.

Reads Item_hourly.csv (date,hour,item,qty) and produces per-DOW per-hour
averages for tracked items (Breakfast Sandwich, Chicken Caesar Wrap).

Honors config.MANUAL_IGNORE_DATES so holidays/anomalies don't skew the
typical-day averages.
"""
from __future__ import annotations
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Dict, Tuple, Set, List
import csv

import config


TRACKED_ITEMS = ["Breakfast Sandwich", "Chicken Caesar Wrap", "Galbi Breakfast Burrito"]
# Display labels (shorter for compact heatmap rows)
ITEM_LABELS = {
    "Breakfast Sandwich": "Bfast Sand",
    "Chicken Caesar Wrap": "Caesar Wrap",
    "Galbi Breakfast Burrito": "Galbi Burrito",
}


def _ignored_dates() -> Set[date]:
    s: Set[date] = set()
    for entry in getattr(config, "MANUAL_IGNORE_DATES", []):
        try:
            s.add(date.fromisoformat(entry))
        except (ValueError, TypeError):
            continue
    return s


def load_item_hourly(
    data_dir: Path,
    date_from: date = None,
    date_to: date = None,
    straight_weeks: int = None,
) -> Dict[Tuple[int, int, str], float]:
    """
    Returns {(dow, hour, item): avg_qty_per_day_of_week}

    straight_weeks: Baseline-tab view - plain average of the last N open
    occurrences of each weekday instead of the recency-weighted window.

    Reads Item_hourly.csv and averages quantities for each (DOW, hour, item),
    excluding manually-ignored dates.

    Optional date_from/date_to (inclusive) filter the rows considered.
    Useful for computing a "last week only" baseline distinct from the
    8-week historical baseline.

    Also tracks the number of days seen per DOW so the average is correct
    (some weeks may have one occurrence of a DOW, others might have multiple).
    """
    file = data_dir / "Item_hourly.csv"
    if not file.exists():
        return {}

    # No explicit range -> the projection baseline: recency-weighted and
    # launch-aware, on the same window as the sales baseline.
    if date_from is None and date_to is None:
        return _weighted_item_baseline(file, straight_weeks)

    ignored = _ignored_dates()

    # (dow, hour, item) -> [qty, qty, ...]
    bucket: Dict[Tuple[int, int, str], List[float]] = defaultdict(list)
    days_seen_per_dow: Dict[int, Set[date]] = defaultdict(set)

    with file.open() as f:
        reader = csv.DictReader(f)
        for row in reader:
            try:
                d = date.fromisoformat(row["date"])
            except (KeyError, ValueError):
                continue
            if d in ignored:
                continue
            if date_from and d < date_from:
                continue
            if date_to and d > date_to:
                continue
            try:
                h = int(row["hour"])
                qty = float(row["qty"])
            except (KeyError, ValueError):
                continue
            item = row["item"]
            if item not in TRACKED_ITEMS:
                continue
            bucket[(d.weekday(), h, item)].append(qty)
            days_seen_per_dow[d.weekday()].add(d)

    # Compute average per DOW: total qty / number of distinct days of that DOW
    result: Dict[Tuple[int, int, str], float] = {}
    for (dow, h, item), qtys in bucket.items():
        n_days = len(days_seen_per_dow[dow])
        if n_days == 0:
            continue
        result[(dow, h, item)] = sum(qtys) / n_days

    return result


def _weighted_item_baseline(file: Path, straight_weeks: int = None
                            ) -> Dict[Tuple[int, int, str], float]:
    """Per-(dow, hour, item) baseline built the same way as the sales baseline
    (csv_analyzer.weighted_dow_baseline): the most recent config.BASELINE_WEEKS
    occurrences of each weekday before the current week, weighted most-recent
    first by config.BASELINE_DOW_WEIGHTS.

    Launch-aware: an item only counts days on/after its first sale, so a new
    item (Galbi Burrito, launched Oct 30) is not averaged against months of
    zeros, and old viral-period volumes no longer inflate the current level."""
    ignored = _ignored_dates()
    n_weeks = int(getattr(config, "BASELINE_WEEKS", 4))
    weights = list(getattr(config, "BASELINE_DOW_WEIGHTS", [4, 3, 2, 1]))
    if straight_weeks:            # Baseline tab: plain average, nothing excluded
        ignored = set()
        n_weeks = int(straight_weeks)
        weights = [1.0] * n_weeks
    cutoff = None
    try:
        cutoff = date.fromisoformat(getattr(config, "BASELINE_HISTORY_CUTOFF", ""))
    except (TypeError, ValueError):
        pass

    qty: Dict[Tuple[date, int, str], float] = defaultdict(float)
    open_days: Set[date] = set()
    first_sale: Dict[str, date] = {}
    with file.open() as f:
        for row in csv.DictReader(f):
            try:
                d = date.fromisoformat(row["date"])
                h = int(row["hour"])
                q = float(row["qty"])
            except (KeyError, ValueError):
                continue
            item = row.get("item")
            if item not in TRACKED_ITEMS or d in ignored:
                continue
            qty[(d, h, item)] += q
            open_days.add(d)
            if q > 0 and (item not in first_sale or d < first_sale[item]):
                first_sale[item] = d

    hours_by_item: Dict[str, Set[int]] = defaultdict(set)
    for (_, h, item) in qty:
        hours_by_item[item].add(h)

    result: Dict[Tuple[int, int, str], float] = {}
    for item, launch in first_sale.items():
        live = [d for d in open_days if d >= launch]
        hist = [d for d in live if cutoff is None or d < cutoff]
        pool = hist or live   # launched this week: use what exists so far
        for dow in range(7):
            recent = sorted((d for d in pool if d.weekday() == dow), reverse=True)[:n_weeks]
            if not recent:
                continue
            w = weights[:len(recent)] or [1.0] * len(recent)
            if len(w) < len(recent):
                w = w + [w[-1]] * (len(recent) - len(w))
            denom = float(sum(w)) or 1.0
            for h in hours_by_item[item]:
                v = sum(qty.get((d, h, item), 0.0) * wi for d, wi in zip(recent, w)) / denom
                if v > 0:
                    result[(dow, h, item)] = v
    return result


def load_item_daily_totals(data_dir: Path) -> Dict[Tuple[int, str], float]:
    """
    Returns {(dow, item): avg_qty_per_day_of_week} — daily totals (sum over hours).
    """
    hourly = load_item_hourly(data_dir)
    daily: Dict[Tuple[int, str], float] = defaultdict(float)
    for (dow, h, item), qty in hourly.items():
        daily[(dow, item)] += qty
    return dict(daily)


def item_daily_by_date(
    data_dir: Path,
    cutoff: date = None,
) -> Dict[Tuple[date, str], float]:
    """{(date, item): qty/day} for tracked items, honoring MANUAL_IGNORE_DATES.

    If `cutoff` is given, only dates strictly before it are returned (so realized
    current-week days don't pollute item baselines/lift)."""
    file = data_dir / "Item_hourly.csv"
    if not file.exists():
        return {}
    ignored = _ignored_dates()
    out: Dict[Tuple[date, str], float] = defaultdict(float)
    with file.open() as f:
        for row in csv.DictReader(f):
            try:
                d = date.fromisoformat(row["date"])
            except (KeyError, ValueError):
                continue
            if d in ignored:
                continue
            if cutoff and d >= cutoff:
                continue
            item = row.get("item")
            if item not in TRACKED_ITEMS:
                continue
            try:
                out[(d, item)] += float(row["qty"])
            except (KeyError, ValueError):
                continue
    return dict(out)
