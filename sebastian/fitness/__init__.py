"""Deterministic fitness-coach programme, rules and today's plan."""

from .core import (
    ashwagandha_status,
    calorie_adjustment,
    deload_due,
    load_program,
    next_weight,
    readiness,
    resolve_day,
    today_plan,
    weekly_average,
)
from .settings import FitnessSettings

__all__ = [
    "FitnessSettings",
    "ashwagandha_status",
    "calorie_adjustment",
    "deload_due",
    "load_program",
    "next_weight",
    "readiness",
    "resolve_day",
    "today_plan",
    "weekly_average",
]
