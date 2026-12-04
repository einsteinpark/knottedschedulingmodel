"""
Live weather for the projection (Open-Meteo: free, no API key, no account).

What this does
  * refresh_cache()  - the ONE place that touches the network. Pulls the last
    14 days (observed) + the next 16 days (forecast) for the store and merges
    them into data/weather_cache.json. Called once per run by run_weekly.py.
    Best-effort: on any failure the previous cache is kept and the run goes on.
  * everything else reads that cache file (pure, offline, deterministic):
      factor_for(d)   -> optional day adjustment for the projection
      week_blurbs()   -> the "Weather" driver-factor bullets for a week
      day_tag(d)      -> short per-day chip text ("72°/58° · dry")

Why the thresholds are what they are (Knotted's own sales vs LA weather,
Jun 1 - Dec 2 2026, each day vs dry same-weekday neighbours):
  * Ordinary rain does NOT move sales in a consistent direction: 16 rain days
    of 0.05-2.0 in ranged from -20% to +41% with a median near 0. So ordinary
    rain is reported in the blurb but gets NO multiplier.
  * A major storm does: Tue Dec 1 (3.3 in) ran about -50%. One observation, so
    the applied multiplier is damped to -25%.
  * Heat: 95-99F days ran a median of about -5%, 100F+ days about -14%
    (28 days). Applied damped: -3% and -8%.
These are estimates - tune the constants below as more weather days accrue.
"""
from __future__ import annotations

import json
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Arts District store. Century City is ~11 miles west on the same weather
# system; one point is enough at daily resolution.
LATITUDE = 34.0395
LONGITUDE = -118.2330
TIMEZONE = "America/Los_Angeles"

CACHE_PATH = Path(__file__).resolve().parent / "data" / "weather_cache.json"
PAST_DAYS = 14        # observed days re-pulled each run
FORECAST_DAYS = 16    # Open-Meteo's maximum horizon
KEEP_DAYS = 150       # history retained in the cache

# ---- Adjustment rules (see module docstring for the evidence) ----
STORM_RAIN_IN = 2.0       # daily rain total that counts as a major storm
STORM_MIN_POP = 60        # forecast days also need >= this % chance of rain
STORM_MULT = 0.75         # -25% all day
NOTE_RAIN_IN = 0.25       # rain worth mentioning (no multiplier)
HEAT_EXTREME_F = 100.0
HEAT_EXTREME_MULT = 0.92  # -8% all day
HEAT_HIGH_F = 95.0
HEAT_HIGH_MULT = 0.97     # -3% all day

_DAY = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
_memo: Dict[str, object] = {"mtime": None, "data": None}


def _label(d: date) -> str:
    return f"{_DAY[d.weekday()]} {d:%b} {d.day}"


# -----------------------------------------------------------------------------
# Cache I/O
# -----------------------------------------------------------------------------

def load_cache() -> dict:
    """The cached weather document ({} if it has never been fetched)."""
    try:
        mtime = CACHE_PATH.stat().st_mtime
    except OSError:
        return {}
    if _memo["mtime"] == mtime and _memo["data"] is not None:
        return _memo["data"]  # type: ignore[return-value]
    try:
        data = json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    _memo["mtime"], _memo["data"] = mtime, data
    return data


def _fetch() -> dict:
    url = (
        "https://api.open-meteo.com/v1/forecast"
        f"?latitude={LATITUDE}&longitude={LONGITUDE}"
        "&daily=temperature_2m_max,temperature_2m_min,precipitation_sum,"
        "precipitation_probability_max,weathercode"
        "&temperature_unit=fahrenheit&precipitation_unit=inch"
        f"&timezone={TIMEZONE.replace('/', '%2F')}"
        f"&past_days={PAST_DAYS}&forecast_days={FORECAST_DAYS}"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "weekly-dashboard"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def refresh_cache() -> dict:
    """Fetch observed + forecast days and merge them into the cache file.
    Never raises: returns {"ok": False, "error": ...} and leaves the old cache
    in place if the API is unreachable."""
    try:
        daily = _fetch()["daily"]
    except Exception as e:  # network / API hiccup must not sink the run
        return {"ok": False, "error": str(e)}

    old = load_cache()
    days: Dict[str, dict] = dict(old.get("days", {}))
    times: List[str] = daily["time"]
    today = date.fromisoformat(times[min(PAST_DAYS, len(times) - 1)])
    for i, iso in enumerate(times):
        hi = daily["temperature_2m_max"][i]
        lo = daily["temperature_2m_min"][i]
        if hi is None or lo is None:
            continue
        days[iso] = {
            "hi": round(hi), "lo": round(lo),
            "precip_in": round(daily["precipitation_sum"][i] or 0.0, 2),
            "pop": daily["precipitation_probability_max"][i],
            "code": daily["weathercode"][i],
            "kind": "observed" if date.fromisoformat(iso) < today else "forecast",
        }
    floor = (today - timedelta(days=KEEP_DAYS)).isoformat()
    days = {k: v for k, v in sorted(days.items()) if k >= floor}

    # Observed major-storm days are dropped from the day-of-week baseline so a
    # washed-out day does not drag the next month of projections for that weekday.
    exclude = sorted(k for k, v in days.items()
                     if v.get("kind") == "observed" and _is_storm(v))
    doc = {
        "source": "open-meteo.com",
        "latitude": LATITUDE, "longitude": LONGITUDE,
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "as_of": today.isoformat(),
        "days": days,
        "baseline_exclude": exclude,
    }
    CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
    CACHE_PATH.write_text(json.dumps(doc, indent=1), encoding="utf-8")
    _memo["mtime"] = None

    # Keep this process's ignore list in step (config read the old file on import).
    try:
        import config
        for iso in exclude:
            if iso not in config.MANUAL_IGNORE_DATES:
                config.MANUAL_IGNORE_DATES.append(iso)
    except Exception:
        pass
    last = max(days) if days else None
    return {"ok": True, "days": len(days), "forecast_through": last,
            "baseline_exclude": exclude}


# -----------------------------------------------------------------------------
# Rules
# -----------------------------------------------------------------------------

def _is_storm(rec: dict) -> bool:
    if (rec.get("precip_in") or 0.0) < STORM_RAIN_IN:
        return False
    if rec.get("kind") == "forecast":
        return (rec.get("pop") or 0) >= STORM_MIN_POP
    return True


def day(d: date) -> Optional[dict]:
    return load_cache().get("days", {}).get(d.isoformat())


def factor_for(d: date) -> Optional[Tuple[str, float, float, str]]:
    """Day adjustment (name, sales_mult, orders_mult, scope) or None."""
    rec = day(d)
    if not rec:
        return None
    verb = "forecast" if rec.get("kind") == "forecast" else "observed"
    if _is_storm(rec):
        return (f"Major storm {verb} ({rec['precip_in']:.1f} in rain)",
                STORM_MULT, STORM_MULT, "all")
    hi = rec.get("hi")
    if hi is not None and hi >= HEAT_EXTREME_F:
        return (f"Extreme heat {verb} ({hi}°F)",
                HEAT_EXTREME_MULT, HEAT_EXTREME_MULT, "all")
    if hi is not None and hi >= HEAT_HIGH_F:
        return (f"Heat {verb} ({hi}°F)", HEAT_HIGH_MULT, HEAT_HIGH_MULT, "all")
    return None


def day_tag(d: date) -> str:
    """Short chip for a day header, '' when there is no data for the date."""
    rec = day(d)
    if not rec:
        return ""
    rain = rec.get("precip_in") or 0.0
    if rec.get("kind") == "forecast":
        pop = rec.get("pop") or 0
        if rain >= 0.05 and pop >= 30:
            wet = f"rain {pop}% · {rain:.1f} in"
        elif pop >= 30:
            wet = f"rain {pop}%"
        else:
            wet = "dry"
    else:
        wet = f"rain {rain:.1f} in" if rain >= 0.05 else "dry"
    return f"{rec['hi']}° / {rec['lo']}° · {wet}"


# -----------------------------------------------------------------------------
# Driver-factor prose
# -----------------------------------------------------------------------------

def week_blurbs(week_dates: List[date]) -> List[str]:
    """'Weather' bullets for the driver-factors panel, generated from the cache
    so they roll with the weeks. '#SUB:' items render as nested sub-bullets."""
    doc = load_cache()
    recs = [(d, doc.get("days", {}).get(d.isoformat())) for d in week_dates]
    have = [(d, r) for d, r in recs if r]
    if not have:
        return ["Weather: no forecast data available for this week yet (the "
                "forecast reaches 16 days out) — no weather multiplier applied."]

    as_of = doc.get("as_of")
    try:
        stamp = _label(date.fromisoformat(as_of))
    except (TypeError, ValueError):
        stamp = "unknown"
    kinds = {r.get("kind") for _, r in have}
    if kinds == {"observed"}:
        basis = "observed"
    elif kinds == {"forecast"}:
        basis = "forecast"
    else:
        basis = "observed through yesterday, forecast for the rest"

    his = [r["hi"] for _, r in have]
    los = [r["lo"] for _, r in have]
    warm_d, warm_r = max(have, key=lambda x: x[1]["hi"])
    head = (f"Weather (Open-Meteo, refreshed {stamp}; {basis}): highs "
            f"{min(his)}–{max(his)}°F, lows {min(los)}–{max(los)}°F, warmest "
            f"{_label(warm_d)} ({warm_r['hi']}°).")

    wet = []
    for d, r in have:
        rain = r.get("precip_in") or 0.0
        if r.get("kind") == "forecast":
            if rain >= NOTE_RAIN_IN and (r.get("pop") or 0) >= 40:
                wet.append(f"{_label(d)} ({rain:.1f} in, {r.get('pop')}% chance)")
        elif rain >= NOTE_RAIN_IN:
            wet.append(f"{_label(d)} ({rain:.1f} in)")
    if wet:
        head += " Rain: " + ", ".join(wet) + "."
    else:
        pops = [r.get("pop") for _, r in have
                if r.get("kind") == "forecast" and r.get("pop") is not None]
        head += (f" Dry all week (max rain chance {max(pops)}%)." if pops
                 else " No meaningful rain.")

    applied = []
    for d, _ in have:
        f = factor_for(d)
        if f:
            applied.append(f"{_label(d)}: {f[0]} → {(f[1] - 1) * 100:+.0f}%")
    if applied:
        head += " Weather multiplier applied — " + "; ".join(applied) + "."
    else:
        head += (" No major storm or 95°+ day, so no weather multiplier is "
                 "applied.")
    missing = [d for d, r in recs if not r]
    if missing:
        head += (f" {_label(missing[0])} onward is past the 16-day forecast "
                 "horizon and fills in automatically on later runs.")

    out = [head]
    out.append(
        "#SUB: Rules, set from Knotted's own sales vs LA weather since June: "
        f"a major storm (≥{STORM_RAIN_IN:.0f} in of rain) → "
        f"{(STORM_MULT - 1) * 100:+.0f}% all day; ordinary rain is reported but "
        "not adjusted (16 rain days showed no consistent effect, median ~0%); "
        f"{HEAT_HIGH_F:.0f}–{HEAT_EXTREME_F - 1:.0f}°F → "
        f"{(HEAT_HIGH_MULT - 1) * 100:+.0f}%, {HEAT_EXTREME_F:.0f}°F+ → "
        f"{(HEAT_EXTREME_MULT - 1) * 100:+.0f}%.")
    recent_floor = (week_dates[0] - timedelta(days=35)).isoformat()
    excl = [e for e in doc.get("baseline_exclude", [])
            if recent_floor <= e < week_dates[0].isoformat()]
    if excl:
        names = ", ".join(_label(date.fromisoformat(e)) for e in excl)
        out.append(
            f"#SUB: Storm day(s) left out of the day-of-week baseline so a "
            f"washed-out day does not drag this week's projection: {names}.")
    return out


if __name__ == "__main__":
    print(refresh_cache())
