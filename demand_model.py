"""
Demand model: what a year of Knotted's own sales says about weather, holidays
and events, turned into the multipliers the forward projection applies.

Inputs (all under data/)
  sales_history.csv     daily net sales back to Dec 2025 (Toast Sales Summary
                        export). Sales_by_day.csv, refreshed daily from the
                        Toast API, overrides it for any date both hold.
  weather_history.csv   observed daily high / low / rain at the store
                        (Open-Meteo), extended every run by weather.py.
  events.csv            holidays and events: the past year's dates (history)
                        and the forward calendar, each row tagged with a `kind`
                        so next year's Labor Day learns from this year's.

Output
  demand_model.json     the fitted numbers plus the evidence behind each one.
                        Rewritten by refit() on every pipeline run, so the
                        model keeps learning as days accrue.

Method (kept deliberately plain; no dependencies beyond the stdlib)
  * Every day is compared with what an ordinary day of that weekday would have
    done. Three yardsticks, each used where it is the fair one:
      B  the other ordinary days of the same week, scaled by the local
         weekday pattern. Immune to the big level shifts in this history, so
         it is the first choice for a one-to-three-day event.
      T  the trailing recency-weighted baseline - exactly what the projection
         would have said for that day. Used when the whole week is special
         (Christmas, Thanksgiving) and B has nothing to compare against.
      A  the same weekday in the three weeks either side (median). Used for
         the smooth heat line and for week-long events, pooled by week.
    Holidays, closures and major-storm days are never used as anyone's
    "ordinary" yardstick.
  * Heat: a straight line fitted to ordinary days, % of sales lost per degree
    above HEAT_BASE_F.
  * Major storm: the average of the days with >= STORM_RAIN_IN of rain.
  * Events: occurrences of a kind are pooled (recent ones weigh more), and the
    pooled effect is applied to the next occurrence only if it clears the day-
    to-day noise (2 sigma); SHRINK of it is applied, since one year is thin.
"""
from __future__ import annotations

import csv
import json
import math
import random
import statistics as st
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

DATA_DIR = Path(__file__).resolve().parent / "data"
MODEL_FILE = "demand_model.json"
SALES_HISTORY_FILE = "sales_history.csv"
WEATHER_HISTORY_FILE = "weather_history.csv"
EVENTS_FILE = "events.csv"

HEAT_BASE_F = 88.0           # heat starts to cost sales above this high
HEAT_CAP_F = 106.0           # the line is not extrapolated past the hottest days seen
HEAT_DEFAULT_SLOPE = -0.007  # per degree F; used until enough hot days exist
HEAT_MIN_HOT_DAYS = 20
STORM_RAIN_IN = 2.0          # daily rain total that counts as a major storm
STORM_DEFAULT_MULT = 0.75
SHRINK = 0.8                 # share of a measured effect that is applied
HALF_LIFE_DAYS = 180         # an occurrence this old counts half as much
SIGMA_BAR = 2.0              # pooled effect must clear this many sigma
EFFECT_FLOOR, EFFECT_CEIL = 0.60, 2.00
BASELINE_EXCLUDE_MIN = 0.10  # event days moved by >= this are kept out of the baseline

# Kinds that are holidays in their own right. Their days are never an
# "ordinary" yardstick, and other events falling on them are not measured there.
SPECIAL_KINDS = {
    "holiday_major_monday", "holiday_weekday", "yom_kippur",
    "thanksgiving_monday", "thanksgiving_eve", "black_friday", "thanksgiving_weekend",
    "pre_christmas", "christmas_eve", "post_christmas",
    "new_year_run_up", "new_year_weekend", "july4",
}

_memo: Dict[str, object] = {}


# -----------------------------------------------------------------------------
# Loading
# -----------------------------------------------------------------------------

def _read_daily_csv(path: Path) -> Dict[date, float]:
    out: Dict[date, float] = {}
    if not path.exists():
        return out
    with path.open() as f:
        for r in csv.DictReader(f):
            try:
                d = datetime.strptime(str(r["yyyyMMdd"]).strip(), "%Y%m%d").date()
                out[d] = float(r.get("Net sales") or 0)
            except (KeyError, ValueError, TypeError):
                continue
    return out


def load_sales(data_dir: Path = DATA_DIR) -> Dict[date, float]:
    """{date: net sales}. Long export first, the API-refreshed file on top."""
    sales = _read_daily_csv(data_dir / SALES_HISTORY_FILE)
    sales.update(_read_daily_csv(data_dir / "Sales_by_day.csv"))
    return sales


def load_weather(data_dir: Path = DATA_DIR) -> Dict[date, dict]:
    """{date: {"hi", "lo", "precip_in"}} for observed days."""
    out: Dict[date, dict] = {}
    path = data_dir / WEATHER_HISTORY_FILE
    if path.exists():
        with path.open() as f:
            for r in csv.DictReader(f):
                try:
                    out[date.fromisoformat(r["date"])] = {
                        "hi": float(r["hi"]), "lo": float(r["lo"]),
                        "precip_in": float(r["precip_in"] or 0)}
                except (KeyError, ValueError, TypeError):
                    continue
    try:
        doc = json.loads((data_dir / "weather_cache.json").read_text(encoding="utf-8"))
        for iso, rec in doc.get("days", {}).items():
            if rec.get("kind") == "observed":
                out[date.fromisoformat(iso)] = {
                    "hi": float(rec["hi"]), "lo": float(rec["lo"]),
                    "precip_in": float(rec.get("precip_in") or 0)}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return out


def load_events(data_dir: Path = DATA_DIR) -> List[dict]:
    path = data_dir / EVENTS_FILE
    key = ("events", str(path))
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    hit = _memo.get(key)
    if hit and hit[0] == mtime:  # type: ignore[index]
        return hit[1]            # type: ignore[index]
    rows: List[dict] = []
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                rows.append({
                    "start": date.fromisoformat(r["start"]),
                    "end": date.fromisoformat(r["end"]),
                    "name": r["name"].strip(), "type": (r.get("type") or "").strip(),
                    "kind": r["kind"].strip(), "source": (r.get("source") or "").strip(),
                    "flag": (r.get("flag") or "").strip(),
                })
            except (KeyError, ValueError):
                continue
    _memo[key] = (mtime, rows)
    return rows


def _days(ev: dict) -> List[date]:
    out, d = [], ev["start"]
    while d <= ev["end"]:
        out.append(d)
        d += timedelta(days=1)
    return out


# -----------------------------------------------------------------------------
# Fitting
# -----------------------------------------------------------------------------

def _mad_sd(xs: List[float]) -> float:
    if len(xs) < 5:
        return 0.15
    m = st.median(xs)
    return 1.4826 * st.median([abs(x - m) for x in xs])


def _slope(xs: List[float], ys: List[float]) -> float:
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx <= 0:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx


def _pct(log_effect: float) -> float:
    return round((math.exp(log_effect) - 1) * 100, 1)


def fit(data_dir: Path = DATA_DIR, today: Optional[date] = None) -> dict:
    """Fit the model from the files in data_dir and return it as a dict."""
    sales = load_sales(data_dir)
    wx = load_weather(data_dir)
    events = load_events(data_dir)
    if len(sales) < 120:
        raise ValueError(f"only {len(sales)} days of sales history")
    last = max(sales)
    today = today or (last + timedelta(days=1))

    storm_days = {d for d, w in wx.items() if w["precip_in"] >= STORM_RAIN_IN}
    special: Set[date] = set(storm_days)
    for ev in events:
        if ev["kind"] in SPECIAL_KINDS:
            special.update(_days(ev))

    def normal(d: date) -> bool:
        return sales.get(d, 0) > 0 and d not in special

    def exp_a(d: date) -> Optional[float]:
        vals = [sales[n] for k in (1, 2, 3) for s in (-1, 1)
                for n in [d + timedelta(days=7 * k * s)] if normal(n)]
        return st.median(vals) if len(vals) >= 3 else None

    def dow_index(wk: date) -> Optional[Dict[int, float]]:
        ok = [x for x in (wk + timedelta(days=i) for i in range(7)) if normal(x)]
        if len(ok) < 6:
            return None
        m = sum(sales[x] for x in ok) / len(ok)
        return {x.weekday(): sales[x] / m for x in ok}

    pat_cache: Dict[date, Dict[int, float]] = {}

    def pattern(wk: date) -> Dict[int, float]:
        if wk not in pat_cache:
            acc: Dict[int, List[float]] = {i: [] for i in range(7)}
            for k in range(1, 5):
                for s in (-1, 1):
                    ix = dow_index(wk + timedelta(days=7 * k * s))
                    if ix:
                        for dow, v in ix.items():
                            acc[dow].append(v)
            pat_cache[wk] = {dow: st.median(v) for dow, v in acc.items() if len(v) >= 3}
        return pat_cache[wk]

    def exp_b(d: date) -> Optional[float]:
        wk = d - timedelta(days=d.weekday())
        pat = pattern(wk)
        if d.weekday() not in pat:
            return None
        lv = [sales[x] / pat[x.weekday()]
              for x in (wk + timedelta(days=i) for i in range(7))
              if x != d and normal(x) and x.weekday() in pat]
        return (sum(lv) / len(lv)) * pat[d.weekday()] if len(lv) >= 3 else None

    try:
        import config as _cfg
        t_weights = [float(x) for x in getattr(_cfg, "BASELINE_DOW_WEIGHTS", [5, 3, 1.5, 0.5])]
    except Exception:
        t_weights = [5.0, 3.0, 1.5, 0.5]
    first = min(sales)

    def exp_t(d: date) -> Optional[float]:
        vals, n = [], d - timedelta(days=7)
        while len(vals) < len(t_weights) and n >= first:
            if normal(n):
                vals.append(sales[n])
            n -= timedelta(days=7)
        if len(vals) < 2:
            return None
        w = t_weights[:len(vals)]
        return sum(a * b for a, b in zip(vals, w)) / sum(w)

    # ---- Heat: straight line on ordinary days -------------------------------
    ordinary = []          # (date, log ratio vs A, hi)
    for d in sorted(sales):
        if not normal(d) or d not in wx:
            continue
        e = exp_a(d)
        if e:
            ordinary.append((d, math.log(sales[d] / e), wx[d]["hi"]))
    hx = [max(0.0, min(hi, HEAT_CAP_F) - HEAT_BASE_F) for _, _, hi in ordinary]
    hy = [r for _, r, _ in ordinary]
    n_hot = sum(1 for x in hx if x > 0)
    slope, lo_ci, hi_ci, fitted = HEAT_DEFAULT_SLOPE, None, None, False
    if n_hot >= HEAT_MIN_HOT_DAYS:
        s = _slope(hx, hy)
        rng = random.Random(20261221)
        boots = []
        idx = range(len(hx))
        for _ in range(400):
            pick = [rng.choice(idx) for _ in idx]
            boots.append(_slope([hx[i] for i in pick], [hy[i] for i in pick]))
        boots.sort()
        lo_ci, hi_ci = boots[int(0.05 * len(boots))], boots[int(0.95 * len(boots)) - 1]
        if s < 0 and hi_ci < 0:          # only trust a line that is clearly negative
            slope, fitted = max(-0.015, s), True

    def heat_mult(hi: Optional[float]) -> float:
        if hi is None:
            return 1.0
        return max(0.80, 1.0 + slope * max(0.0, min(hi, HEAT_CAP_F) - HEAT_BASE_F))

    def bins(lo: float, hi: float) -> dict:
        xs = [r for _, r, t in ordinary if lo <= t < hi]
        if not xs:
            return {"n": 0, "avg_pct": None}
        return {"n": len(xs), "avg_pct": _pct(sum(xs) / len(xs)),
                "min_pct": _pct(min(xs)), "max_pct": _pct(max(xs)),
                "down": sum(1 for x in xs if x < 0), "up": sum(1 for x in xs if x >= 0)}

    heat = {
        "base_f": HEAT_BASE_F, "cap_f": HEAT_CAP_F,
        "slope_per_f": round(slope, 5), "fitted": fitted,
        "ci90_per_f": [round(lo_ci, 5), round(hi_ci, 5)] if lo_ci is not None else None,
        "hot_days": n_hot, "ordinary_days": len(ordinary),
        "bins": [dict(lo_f=lo, hi_f=hi, **bins(lo, hi))
                 for lo, hi in ((88, 92), (92, 95), (95, 100), (100, 120))],
    }

    # ---- Noise on ordinary days (after the heat line) ------------------------
    za, zb, zt = [], [], []
    by_week: Dict[date, List[float]] = {}
    for d, r, hi in ordinary:
        h = math.log(heat_mult(hi))
        za.append(r - h)
        by_week.setdefault(d - timedelta(days=d.weekday()), []).append(r - h)
        b, t = exp_b(d), exp_t(d)
        if b:
            zb.append(math.log(sales[d] / b) - h)
        if t:
            zt.append(math.log(sales[d] / t) - h)
    sd = {"A": _mad_sd(za), "B": _mad_sd(zb), "T": _mad_sd(zt),
          "W": _mad_sd([sum(v) / len(v) for v in by_week.values() if len(v) >= 5])}

    # ---- Rain: evidence only (no multiplier unless it is a major storm) ------
    def rain_stats(lo: float, hi: float) -> dict:
        xs = [r for d, r, _ in ordinary if lo <= wx[d]["precip_in"] < hi]
        if not xs:
            return {"days": 0, "median_pct": None, "min_pct": None, "max_pct": None,
                    "down": 0, "up": 0}
        return {"days": len(xs), "median_pct": _pct(st.median(xs)),
                "min_pct": _pct(min(xs)), "max_pct": _pct(max(xs)),
                "down": sum(1 for x in xs if x < 0), "up": sum(1 for x in xs if x >= 0)}

    rain = rain_stats(0.10, STORM_RAIN_IN)
    rain["bins"] = [dict(lo_in=lo, hi_in=hi, **rain_stats(lo, hi))
                    for lo, hi in ((0.10, 0.25), (0.25, 0.50), (0.50, 1.00), (1.00, STORM_RAIN_IN))]

    storms = []
    for d in sorted(storm_days):
        if sales.get(d, 0) > 0:
            e = exp_t(d) or exp_a(d)
            if e:
                storms.append((d, math.log(sales[d] / e)))
    storm_mult = STORM_DEFAULT_MULT
    if len(storms) >= 2:
        m = sum(r for _, r in storms) / len(storms)
        storm_mult = min(1.0, max(0.50, math.exp(SHRINK * m)))
    storm = {"rain_in": STORM_RAIN_IN, "mult": round(storm_mult, 3),
             "days": [{"date": d.isoformat(), "rain_in": wx[d]["precip_in"], "pct": _pct(r)}
                      for d, r in storms]}

    # ---- Events ---------------------------------------------------------------
    pooled: Dict[str, List[Tuple[date, float, float, str, str]]] = {}
    seen: Set[Tuple[str, date]] = set()
    watch: Dict[str, str] = {}     # kinds measured and shown, but never applied
    for ev in events:
        kind = ev["kind"]
        pooled.setdefault(kind, [])
        if ev["flag"].lower().startswith("watch"):
            watch[kind] = ev["flag"].split(":", 1)[-1].split(";")[0].strip()
        if ev["flag"].lower().startswith("skip"):
            continue
        days = [d for d in _days(ev) if d <= last and sales.get(d, 0) > 0]
        long_run = len(_days(ev)) >= 4      # week-long: B has nothing to compare to
        for d in days:
            if d in storm_days or (kind, d) in seen:
                continue
            if kind not in SPECIAL_KINDS and d in special:
                continue
            forced = ev["flag"].lower().replace(" ", "")
            if "yardstick:a" in forced:
                # The day's own week is not a fair comparison (e.g. a launch or a
                # viral post landed in it): compare to the same weekday either side.
                base, yard = exp_a(d), "A"
            elif "yardstick:t" in forced:
                # Compare with what the trailing baseline would have projected:
                # the fair test of "does the forecast need an adjustment here".
                base, yard = exp_t(d), "T"
            elif long_run and kind not in SPECIAL_KINDS:
                base, yard = exp_a(d), "A"
            else:
                b = exp_b(d)
                base, yard = (b, "B") if b else (exp_t(d), "T")
                if not base:
                    base, yard = exp_a(d), "A"
            if not base:
                continue
            seen.add((kind, d))
            hi = wx[d]["hi"] if d in wx else None
            eff = math.log(sales[d] / (base * heat_mult(hi)))
            w = 0.5 ** (max(0, (today - d).days) / HALF_LIFE_DAYS)
            pooled[kind].append((d, eff, w, yard, ev["name"]))

    kinds: Dict[str, dict] = {}
    for kind, obs in pooled.items():
        if not obs:
            kinds[kind] = {"days": 0, "measured_pct": None, "applied_mult": 1.0,
                           "applied_pct": 0.0, "bar_pct": None, "observations": []}
            continue
        # Days of a week-long event move together, so they are pooled into one
        # reading per week and held to the week-level noise instead.
        units = [(e, w) for _, e, w, _, _ in obs]
        noise = max(sd[y] for _, _, _, y, _ in obs)
        if any(y == "A" for _, _, _, y, _ in obs):
            wk: Dict[date, List[Tuple[float, float]]] = {}
            for d, e, w, _, _ in obs:
                wk.setdefault(d - timedelta(days=d.weekday()), []).append((e, w))
            units = [(sum(e for e, _ in v) / len(v), sum(w for _, w in v) / len(v))
                     for v in wk.values()]
            noise = sd["W"]
        sw = sum(w for _, w in units)
        mean = sum(e * w for e, w in units) / sw
        n_eff = sw * sw / sum(w * w for _, w in units)
        bar = SIGMA_BAR * noise / math.sqrt(n_eff)
        mult = 1.0
        if abs(mean) >= bar and kind not in watch:
            mult = min(EFFECT_CEIL, max(EFFECT_FLOOR, math.exp(SHRINK * mean)))
        kinds[kind] = {
            "watch": watch.get(kind),
            "days": len(obs), "measured_pct": _pct(mean),
            "bar_pct": _pct(math.copysign(bar, mean)),
            "applied_mult": round(mult, 3), "applied_pct": round((mult - 1) * 100, 1),
            "observations": [{"date": d.isoformat(), "name": nm, "pct": _pct(e), "yardstick": y}
                             for d, e, _, y, nm in sorted(obs)],
        }

    # Past event days that moved sales are kept out of the day-of-week baseline,
    # the same way storm days are.
    floor = today - timedelta(days=70)
    exclude: Set[str] = set()
    for ev in events:
        k = kinds.get(ev["kind"], {})
        if abs(k.get("applied_mult", 1.0) - 1.0) >= BASELINE_EXCLUDE_MIN:
            for d in _days(ev):
                if floor <= d < today and sales.get(d, 0) > 0:
                    exclude.add(d.isoformat())

    return {
        "fitted_on": today.isoformat(),
        "history": {"from": min(sales).isoformat(), "to": last.isoformat(), "days": len(sales)},
        "noise_sd_pct": {k: round(v * 100, 1) for k, v in sd.items()},
        "heat": heat, "storm": storm, "rain": rain,
        "kinds": dict(sorted(kinds.items())),
        "baseline_exclude": sorted(exclude),
    }


def refit(data_dir: Path = DATA_DIR, today: Optional[date] = None) -> dict:
    """Fit, write data/demand_model.json and bring this process's baseline
    exclusions in step. Never raises: a failed fit keeps the previous file."""
    try:
        doc = fit(data_dir, today)
        (data_dir / MODEL_FILE).write_text(json.dumps(doc, indent=1), encoding="utf-8")
        _memo.pop("model", None)
    except Exception as e:  # the dashboard must still render
        return {"ok": False, "error": str(e)}
    try:
        import config
        for iso in doc["baseline_exclude"]:
            if iso not in config.MANUAL_IGNORE_DATES:
                config.MANUAL_IGNORE_DATES.append(iso)
    except Exception:
        pass
    live = {k: v["applied_pct"] for k, v in doc["kinds"].items() if v["applied_mult"] != 1.0}
    return {"ok": True, "days": doc["history"]["days"],
            "heat_per_f": doc["heat"]["slope_per_f"], "storm_mult": doc["storm"]["mult"],
            "event_kinds_applied": live, "baseline_exclude": doc["baseline_exclude"]}


# -----------------------------------------------------------------------------
# Reading the fitted model (pure, offline)
# -----------------------------------------------------------------------------

def model(data_dir: Path = DATA_DIR) -> dict:
    path = data_dir / MODEL_FILE
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return {}
    hit = _memo.get("model")
    if hit and hit[0] == (str(path), mtime):  # type: ignore[index]
        return hit[1]                          # type: ignore[index]
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    _memo["model"] = ((str(path), mtime), doc)
    return doc


def heat_multiplier(hi: Optional[float]) -> float:
    """Sales multiplier for a day whose high is `hi` (1.0 at or below the base)."""
    if hi is None:
        return 1.0
    h = model().get("heat", {})
    slope = float(h.get("slope_per_f", HEAT_DEFAULT_SLOPE))
    base = float(h.get("base_f", HEAT_BASE_F))
    cap = float(h.get("cap_f", HEAT_CAP_F))
    return max(0.80, 1.0 + slope * max(0.0, min(float(hi), cap) - base))


def storm_multiplier() -> float:
    return float(model().get("storm", {}).get("mult", STORM_DEFAULT_MULT))


def events_on(d: date) -> List[dict]:
    """Calendar rows covering `d`, each with its kind's fitted numbers."""
    kinds = model().get("kinds", {})
    out = []
    for ev in load_events():
        if ev["start"] <= d <= ev["end"]:
            k = kinds.get(ev["kind"], {})
            out.append({**ev, "mult": float(k.get("applied_mult", 1.0)),
                        "measured_pct": k.get("measured_pct"), "days": int(k.get("days", 0)),
                        "bar_pct": k.get("bar_pct"), "obs": k.get("observations", []),
                        "watch": k.get("watch")})
    return out


def event_factor(d: date) -> Optional[Tuple[str, float]]:
    """(label, multiplier) for the strongest applied event on `d`, else None.
    One event per day: overlapping events are not stacked."""
    live = [e for e in events_on(d) if e["mult"] != 1.0]
    if not live:
        return None
    e = max(live, key=lambda x: abs(math.log(x["mult"])))
    return (e["name"], e["mult"])


if __name__ == "__main__":
    print(json.dumps(refit(), indent=1))
