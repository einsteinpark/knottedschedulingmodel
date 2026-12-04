"""
Operating goals, read from config in one place so every tab words them the
same way.

  TOTAL   total labor (FOH + BOH + manager) as a share of net sales
  FOH / BOH / MGR   component goals
  HOURLY  FOH + BOH, for views that leave manager salaries out
  REVENUE weekly net-sales target
"""
from __future__ import annotations

import config

TOTAL = float(getattr(config, "LABOR_TARGET_PCT", 0.32))
FOH = float(getattr(config, "FOH_LABOR_GOAL_PCT", 0.135))
BOH = float(getattr(config, "BOH_LABOR_GOAL_PCT", 0.125))
MGR = float(getattr(config, "MANAGER_LABOR_GOAL_PCT", 0.055))
HOURLY = float(getattr(config, "HOURLY_LABOR_GOAL_PCT", FOH + BOH))
REVENUE = float(getattr(config, "WEEKLY_REVENUE_TARGET", 0.0))


def gap(pct: float, goal_frac: float) -> float:
    """Percentage points over (+) or under (-) the goal. `pct` is 0-100."""
    return pct - goal_frac * 100.0


def gap_phrase(pct: float, goal_frac: float) -> str:
    g = gap(pct, goal_frac)
    if abs(g) < 0.05:
        return "at goal"
    return f"{abs(g):.1f} pts over" if g > 0 else f"{abs(g):.1f} pts under"


def pct_meta(pct: float, goal_frac: float) -> str:
    """Summary-card line, e.g. 'Goal 13.5% · 2.5 pts over'."""
    return f"Goal {goal_frac * 100:.1f}% · {gap_phrase(pct, goal_frac)}"


def revenue_meta(sales: float, weeks: float = 1.0) -> str:
    """Summary-card line, e.g. 'Target $27,618 · 91% of target'."""
    if REVENUE <= 0:
        return ""
    target = REVENUE * weeks
    return f"Target ${target:,.0f} · {sales / target * 100:.0f}% of target"
