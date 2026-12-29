"""Plain deterministic rules for the fitness coach. The model must not override these."""

from __future__ import annotations

import copy
import json
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from statistics import mean

from .settings import FitnessSettings

PROGRAM_PATH = Path(__file__).with_name("program.json")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
LEVELS = ("train as planned", "train lighter", "recovery day")
WEEK1_START = date(2026, 12, 19)


@lru_cache(maxsize=1)
def load_program() -> dict:
    return json.loads(PROGRAM_PATH.read_text(encoding="utf-8"))


def _as_date(value: date | datetime | str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def long_day(value: date | datetime | str) -> str:
    day = _as_date(value)
    return f"{day:%a} {day.day} {day:%b %Y}"


def phase_for(value: date | datetime | str) -> dict:
    day = _as_date(value)
    program = load_program()
    if day < WEEK1_START:
        return next(item for item in program["phases"] if item["id"] == "before")
    week = ((day - WEEK1_START).days // 7) + 1
    phase_id = {1: "week1", 2: "week2", 3: "week3", 4: "week4"}.get(week, "main")
    return next(item for item in program["phases"] if item["id"] == phase_id)


def resolve_day(value: date | datetime | str) -> dict:
    day = _as_date(value)
    program = load_program()
    phase = phase_for(day)
    weekday = WEEKDAYS[day.weekday()]
    if phase["id"] == "before":
        return {
            "date": day.isoformat(),
            "label": long_day(day),
            "weekday": weekday,
            "phase_id": "before",
            "phase": phase["name"],
            "day_type": "before",
            "session_id": None,
            "session_name": "Before programme",
            "session": None,
            "rir": None,
        }
    session_id = phase["days"][weekday]
    session = copy.deepcopy(program["sessions"][session_id])
    day_type = "Training" if session["kind"] == "training" else "Rest"
    return {
        "date": day.isoformat(),
        "label": long_day(day),
        "weekday": weekday,
        "phase_id": phase["id"],
        "phase": phase["name"],
        "day_type": day_type,
        "session_id": session_id,
        "session_name": session["name"],
        "session": session,
        "rir": session.get("rir") or phase.get("rir"),
        "sessions_planned": phase.get("sessions_planned"),
    }


def _baseline(previous_readings: list[float], settings: FitnessSettings, today_grip_kg: float | None) -> float | None:
    readings = [float(item) for item in previous_readings if item is not None]
    if settings.baseline_includes_today and today_grip_kg is not None:
        readings = [float(today_grip_kg), *readings]
    if len(readings) < 7:
        return None
    return mean(readings[:7])


def readiness(
    today_grip_kg: float | None,
    previous_readings: list[float],
    soreness: int | None,
    sleep: int | None,
    day_type: str,
    settings: FitnessSettings | None = None,
    baseline_kg: float | None = None,
) -> dict:
    settings = settings or FitnessSettings()
    reasons: list[str] = []
    missing = []
    if today_grip_kg is None:
        missing.append("grip")
    if soreness is None:
        missing.append("soreness")
    if sleep is None:
        missing.append("sleep")

    if baseline_kg is None:
        earlier = list(previous_readings)
        if settings.baseline_window == "last_7_calendar_days":
            earlier = earlier[:7]
        baseline = _baseline(earlier, settings, today_grip_kg)
        reading_count = len([item for item in earlier if item is not None])
        if settings.baseline_includes_today and today_grip_kg is not None:
            reading_count += 1
    else:
        baseline = float(baseline_kg)
        reading_count = 7

    if today_grip_kg is None or baseline is None:
        reasons = (
            ["fewer than a week of readings: train as the phase plan says"]
            if baseline is None
            else ["grip reading missing: train as the phase plan says"]
        )
        result = {
            "baseline_7day_kg": None,
            "pct": None,
            "level": "phase plan",
            "grip_level": None,
            "reasons": reasons,
            "session_adjustment": "session as written for the phase and day",
            "missing": missing,
            "poor_soreness_or_sleep": False,
            "day_type": day_type,
        }
        if day_type == "Rest" and settings.show_readiness_on_rest_days:
            result["session_adjustment"] = "rest day: the verdict is logged, and there is no lifting session to adjust"
        return result

    pct = (float(today_grip_kg) - baseline) / baseline * 100
    if pct >= settings.train_as_planned_pct:
        level = "train as planned"
    elif pct >= settings.train_lighter_pct:
        level = "train lighter"
    else:
        level = "recovery day"
    grip_level = level

    poor = (soreness is not None and soreness >= 4) or (sleep is not None and sleep <= 2)
    if poor and level != "recovery day":
        level = LEVELS[LEVELS.index(level) + 1]
        reasons.append("moved down a step: soreness or sleep poor")

    adjustments = {
        "train as planned": "session as written",
        "train lighter": "drop 1 set per exercise, +1 to 2 reps in reserve",
        "recovery day": "mobility/rest, or move the session",
    }
    session_adjustment = adjustments[level]
    if day_type == "Rest":
        session_adjustment = "rest day: the verdict is logged, and there is no lifting session to adjust"

    return {
        "baseline_7day_kg": baseline,
        "pct": pct,
        "level": level,
        "grip_level": grip_level,
        "reasons": reasons,
        "session_adjustment": session_adjustment,
        "missing": missing,
        "poor_soreness_or_sleep": poor,
        "day_type": day_type,
        "today_grip_kg": float(today_grip_kg),
    }


def apply_readiness(session: dict | None, verdict: dict) -> dict | None:
    if not session or session.get("kind") != "training":
        return session
    adjusted = copy.deepcopy(session)
    level = verdict.get("level")
    if level == "train lighter":
        for exercise in adjusted.get("exercises") or []:
            exercise["sets"] = max(0, int(exercise["sets"]) - 1)
            exercise["rir_adjust"] = "+1 to 2"
        adjusted["readiness_adjusted"] = True
        adjusted["adjustment"] = verdict.get("session_adjustment")
    elif level == "recovery day":
        adjusted["readiness_adjusted"] = True
        adjusted["adjustment"] = verdict.get("session_adjustment")
        adjusted["recovery_choice"] = ["mobility/rest", "move the session"]
    else:
        adjusted["readiness_adjusted"] = False
        adjusted["adjustment"] = verdict.get("session_adjustment") or "session as written"
    return adjusted


def week_start_saturday(value: date | datetime | str) -> date:
    day = _as_date(value)
    return day - timedelta(days=(day.weekday() - 5) % 7)


def week_start_monday(value: date | datetime | str) -> date:
    day = _as_date(value)
    return day - timedelta(days=day.weekday())


def week_bounds(value: date | datetime | str, settings: FitnessSettings | None = None) -> tuple[date, date]:
    settings = settings or FitnessSettings()
    start = week_start_monday(value) if settings.weight_week == "monday_sunday" else week_start_saturday(value)
    return start, start + timedelta(days=6)


def weekly_average(
    weigh_ins: dict[str, float],
    week: date | datetime | str,
    settings: FitnessSettings | None = None,
) -> dict:
    settings = settings or FitnessSettings()
    start, end = week_bounds(week, settings)
    values = []
    for stamp, weight in weigh_ins.items():
        day = _as_date(stamp)
        if start <= day <= end and weight is not None:
            values.append(float(weight))
    too_few = settings.min_weigh_ins is not None and len(values) < settings.min_weigh_ins
    missing = not values or too_few
    return {
        "week_start": start.isoformat(),
        "week_end": end.isoformat(),
        "count": len(values),
        "average_kg": None if missing else mean(values),
        "missing": missing,
        "reason": "not enough data" if missing else None,
    }


def calorie_adjustment(
    avg_this_week: float | None,
    avg_last_week: float | None,
    avg_two_weeks_ago: float | None,
    settings: FitnessSettings | None = None,
    protein_target_g: float = 245,
) -> dict:
    settings = settings or FitnessSettings()
    if None in (avg_this_week, avg_last_week, avg_two_weeks_ago):
        return {
            "action": "no change",
            "reason": "not enough data",
            "kcal_delta": 0,
            "protein_g": protein_target_g,
            "protein_unchanged": True,
        }
    change_this_week = avg_this_week - avg_last_week
    change_last_week = avg_last_week - avg_two_weeks_ago
    if change_this_week < 0.25 and change_last_week < 0.25:
        return {
            "action": "add about 200 kcal/day from fat or carbohydrate",
            "reason": "gained less than 0.25 kg a week for two weeks",
            "kcal_delta": settings.add_kcal,
            "protein_g": protein_target_g,
            "protein_unchanged": True,
            "needs_confirmation": True,
        }
    if change_this_week > 0.75 and change_last_week > 0.75:
        trim = settings.trim_kcal
        action = (
            f"trim about {trim} kcal/day, mostly from fats and carbohydrate; keep protein the same"
            if trim is not None
            else "trim about 150 to 200 kcal/day, mostly from fats and carbohydrate; keep protein the same"
        )
        return {
            "action": action,
            "reason": "gained more than 0.75 kg a week for two weeks",
            "kcal_delta": None if trim is None else -trim,
            "kcal_delta_range": [-200, -150],
            "protein_g": protein_target_g,
            "protein_unchanged": True,
            "needs_confirmation": True,
        }
    return {
        "action": "no change",
        "reason": "weekly gain is within the planned range",
        "kcal_delta": 0,
        "protein_g": protein_target_g,
        "protein_unchanged": True,
    }


def _rep_top(reps: str) -> int:
    text = str(reps).replace(" per leg", "").strip()
    if "-" in text:
        return int(text.split("-")[-1])
    return int(text.split()[0])


def next_weight(
    exercise: dict,
    last_session_sets: list[int],
    form_ok: bool,
    current_weight_kg: float | None,
    settings: FitnessSettings | None = None,
) -> dict:
    settings = settings or FitnessSettings()
    top = _rep_top(exercise.get("reps") or exercise.get("reps_label") or "0")
    region = exercise.get("region") or "upper"
    if current_weight_kg is None:
        return {
            "weight_kg": None,
            "action": "pick a starting weight",
            "reason": load_program()["progression"]["starting_weights"],
        }
    if not form_ok:
        return {
            "weight_kg": current_weight_kg,
            "action": "keep the weight",
            "reason": "form comes first",
        }
    if last_session_sets and all(reps >= top for reps in last_session_sets):
        chosen = settings.upper_increment_kg if region == "upper" else settings.lower_increment_kg
        span = (
            load_program()["progression"]["upper_increment_kg"]
            if region == "upper"
            else load_program()["progression"]["lower_increment_kg"]
        )
        if chosen is None:
            return {
                "weight_kg": current_weight_kg,
                "action": "add the smallest weight increase next session",
                "increment_kg_range": span,
                "reason": f"top of the range reached on every set; usual increase {span[0]} to {span[1]} kg",
            }
        return {
            "weight_kg": current_weight_kg + chosen,
            "action": "add weight",
            "increment_kg": chosen,
            "reason": "top of the range reached on every set",
        }
    return {
        "weight_kg": current_weight_kg,
        "action": "build the reps back up",
        "reason": "stay within the rep range",
    }


def deload_due(
    weeks_since_last_deload: int | None,
    lifts_stalled_two_weeks_in_a_row: bool,
    feels_run_down: bool,
    settings: FitnessSettings | None = None,
) -> dict:
    settings = settings or FitnessSettings()
    program = load_program()
    prescription = program["deload"]["prescription"]
    if lifts_stalled_two_weeks_in_a_row or feels_run_down:
        return {
            "status": "suggest deload now",
            "prescription": prescription,
            "needs_confirmation": True,
        }
    if weeks_since_last_deload is None:
        return {
            "status": "no deload",
            "reason": "deload count start is unset",
            "prescription": prescription,
            "needs_confirmation": False,
        }
    if weeks_since_last_deload >= settings.deload_window_weeks:
        return {
            "status": "deload window open (every 6 to 8 weeks)",
            "prescription": prescription,
            "needs_confirmation": True,
        }
    return {"status": "no deload", "prescription": prescription, "needs_confirmation": False}


def ashwagandha_status(today: date | datetime | str, settings: FitnessSettings | None = None) -> dict:
    settings = settings or FitnessSettings()
    if settings.ashwagandha_cycle_start is None or settings.ashwagandha_off_weeks is None:
        return {
            "status": "unset",
            "reason": "cycle start date or break length is not set",
            "on_weeks": 8,
            "off_weeks": settings.ashwagandha_off_weeks,
        }
    if settings.ashwagandha_off_weeks not in (2, 3, 4):
        return {
            "status": "unset",
            "reason": "break length must be 2, 3 or 4 weeks",
            "on_weeks": 8,
            "off_weeks": settings.ashwagandha_off_weeks,
        }
    day = _as_date(today)
    on_days = 8 * 7
    off_days = settings.ashwagandha_off_weeks * 7
    cycle_len = on_days + off_days
    pos = (day - settings.ashwagandha_cycle_start).days % cycle_len
    if pos < 0:
        return {"status": "unset", "reason": "cycle has not started", "days_until_change": None}
    if pos < on_days:
        return {"status": "on", "days_until_change": on_days - pos, "on_weeks": 8, "off_weeks": settings.ashwagandha_off_weeks}
    return {
        "status": "off (cycle break)",
        "days_until_change": cycle_len - pos,
        "on_weeks": 8,
        "off_weeks": settings.ashwagandha_off_weeks,
    }


def previous_grip_readings(checkins: list[dict], today: date | str) -> list[float]:
    day = _as_date(today).isoformat()
    readings = []
    for row in sorted(checkins, key=lambda item: item["day"], reverse=True):
        if row["day"] >= day:
            continue
        if row.get("grip_kg") is None:
            continue
        readings.append(float(row["grip_kg"]))
    return readings


def progression_hints(session: dict | None, sets: list[dict], settings: FitnessSettings | None = None) -> list[dict]:
    if not session or session.get("kind") != "training":
        return []
    settings = settings or FitnessSettings()
    hints = []
    by_exercise: dict[str, list[dict]] = {}
    for item in sets:
        by_exercise.setdefault(item["exercise"], []).append(item)
    for exercise in session.get("exercises") or []:
        logged = by_exercise.get(exercise["name"]) or []
        if not logged:
            continue
        last_day = max(item["day"] for item in logged)
        last = [item for item in logged if item["day"] == last_day]
        reps = [int(item["reps"]) for item in last if item.get("reps") is not None]
        weights = [float(item["load_kg"]) for item in last if item.get("load_kg") is not None]
        form_ok = not any("form" in (item.get("how") or "").lower() and "broke" in (item.get("how") or "").lower() for item in last)
        current = weights[-1] if weights else None
        hint = next_weight(exercise, reps, form_ok, current, settings)
        hint["exercise"] = exercise["name"]
        hint["last_day"] = last_day
        hint["last_reps"] = reps
        hint["last_weight_kg"] = current
        hints.append(hint)
    return hints


def today_plan(
    value: date | datetime | str,
    checkins: list[dict] | None = None,
    weigh_ins: dict[str, float] | None = None,
    sets: list[dict] | None = None,
    settings: FitnessSettings | None = None,
    feels_run_down: bool = False,
    lifts_stalled: bool = False,
) -> dict:
    settings = settings or FitnessSettings()
    program = load_program()
    resolved = resolve_day(value)
    day = resolved["date"]
    checkins = checkins or []
    today_row = next((row for row in checkins if row["day"] == day), None) or {}
    previous = previous_grip_readings(checkins, day)
    verdict = readiness(
        today_row.get("grip_kg"),
        previous,
        today_row.get("soreness"),
        today_row.get("sleep_score"),
        resolved["day_type"] if resolved["day_type"] in {"Training", "Rest"} else "Rest",
        settings,
    )
    session = apply_readiness(resolved.get("session"), verdict)
    warmup = None
    stretch = None
    if session and session.get("kind") == "training":
        warmup = program["warmups"].get(session.get("warmup"))
        stretch = program["mobility"]["post_gym"].get(session.get("stretch"))
    nutrition_key = "training_day" if resolved["day_type"] == "Training" else "rest_day"
    weeks = []
    weigh_ins = weigh_ins or {}
    start, _ = week_bounds(day, settings)
    for offset in (0, 7, 14):
        weeks.append(weekly_average(weigh_ins, start - timedelta(days=offset), settings))
    calories = calorie_adjustment(
        weeks[0]["average_kg"], weeks[1]["average_kg"], weeks[2]["average_kg"], settings,
    )
    weeks_since = None
    if settings.deload_count_start is not None:
        weeks_since = max(0, (_as_date(day) - settings.deload_count_start).days // 7)
    thursday = None
    if resolved["weekday"] == "Thursday":
        thursday = program["mobility"]["thursday"]
    return {
        "date": day,
        "label": resolved["label"],
        "phase": resolved["phase"],
        "phase_id": resolved["phase_id"],
        "weekday": resolved["weekday"],
        "day_type": resolved["day_type"],
        "session_name": resolved["session_name"],
        "rir": resolved.get("rir"),
        "session": session,
        "warmup": warmup,
        "stretch": stretch,
        "morning": program["mobility"]["morning"],
        "night": program["mobility"]["night"],
        "thursday_mobility": thursday,
        "dual_task": program["dual_task_warmup"] if resolved["day_type"] == "Training" else None,
        "after_training": program["mobility"]["after_training_note"] if resolved["day_type"] == "Training" else None,
        "readiness": verdict,
        "checkin": today_row or None,
        "nutrition": {
            "targets": program["nutrition"]["daily_targets"],
            "timeline": program["nutrition"][nutrition_key],
            "shake": program["nutrition"]["shake"] if resolved["day_type"] == "Training" else None,
            "kind": nutrition_key,
        },
        "supplements": {
            "schedule": program["supplements"]["training_day" if resolved["day_type"] == "Training" else "rest_day"],
            "ashwagandha": ashwagandha_status(day, settings),
            "notes": program["supplements"]["notes"],
        },
        "calories": calories,
        "weekly_weights": weeks,
        "progression": progression_hints(resolved.get("session"), sets or [], settings),
        "deload": deload_due(weeks_since, lifts_stalled, feels_run_down, settings),
        "safety": program["safety"],
        "session_window": program["session_window"],
        "settings_unset": settings.unset(),
    }


def brief_lines(plan: dict) -> list[str]:
    lines = [
        f"{plan['label']}: {plan['phase']}.",
        f"{plan['day_type']} day · {plan['session_name']}.",
    ]
    if plan.get("rir") and plan["day_type"] == "Training":
        lines.append(f"Effort: {plan['rir']} reps in reserve.")
    readiness = plan.get("readiness") or {}
    if readiness.get("level"):
        extra = f" ({'; '.join(readiness.get('reasons') or [])})" if readiness.get("reasons") else ""
        lines.append(f"Readiness: {readiness['level']}{extra}.")
        if plan["day_type"] == "Training" and readiness.get("session_adjustment"):
            lines.append(readiness["session_adjustment"] + ".")
    session = plan.get("session") or {}
    if session.get("kind") == "training" and readiness.get("level") != "recovery day":
        for exercise in session.get("exercises") or []:
            lines.append(
                f"{exercise['name']}: {exercise['sets']} × {exercise.get('reps_label') or exercise['reps']}, rest {exercise['rest']}."
            )
    elif session.get("plan"):
        lines.append(session["plan"])
    if plan["day_type"] == "Training" and plan.get("warmup"):
        lines.append("Warm-up: " + plan["warmup"])
    if plan.get("thursday_mobility"):
        lines.append("Thursday mobility workout, 30 to 45 min.")
    ash = (plan.get("supplements") or {}).get("ashwagandha") or {}
    if ash.get("status") and ash["status"] != "unset":
        lines.append(f"Ashwagandha: {ash['status']}.")
    calories = plan.get("calories") or {}
    if calories.get("action") and calories["action"] != "no change":
        lines.append("Calories: " + calories["action"] + ". Confirm before the target changes.")
    lines.append(plan.get("safety") or "")
    return [line for line in lines if line]
