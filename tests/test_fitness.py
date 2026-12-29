import json
import unittest
from datetime import date
from pathlib import Path

from sebastian.fitness.core import (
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
from sebastian.fitness.settings import FitnessSettings


EXAMPLES = [
    (55, 55, 1, 5, "train as planned", 0.0),
    (52, 55, 1, 5, "train lighter", -5.5),
    (52, 55, 4, 5, "recovery day", -5.5),
    (50, 55, 2, 4, "train lighter", -9.1),
    (48, 55, 1, 5, "recovery day", -12.7),
    (48, 55, 5, 1, "recovery day", -12.7),
    (57, 55, 2, 2, "train lighter", 3.6),
]


class ProgramDataTests(unittest.TestCase):
    def setUp(self):
        self.program = load_program()

    def test_every_phase_day_and_session_is_loaded(self):
        phases = {item["id"]: item for item in self.program["phases"] if item["id"] != "before"}
        self.assertEqual(set(phases), {"week1", "week2", "week3", "week4", "main"})
        weekdays = {"Saturday", "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday"}
        for phase in phases.values():
            self.assertEqual(set(phase["days"]), weekdays)
            for session_id in phase["days"].values():
                self.assertIn(session_id, self.program["sessions"])
        self.assertEqual(self.program["language"], "en-GB")
        self.assertTrue(self.program["no_default_1130_reminder"])

    def test_romanian_deadlifts_only(self):
        names = []
        for session in self.program["sessions"].values():
            for exercise in session.get("exercises") or []:
                names.append(exercise["name"].lower())
        self.assertTrue(any("romanian deadlift" in name for name in names))
        self.assertFalse(any("block pull" in name or name == "deadlift" or "conventional" in name for name in names))
        self.assertTrue(any("block pull" in item.lower() for item in self.program["exclusions"]))

    def test_week_tables_match_the_spec(self):
        week1 = self.program["sessions"]["week1_full_body"]["exercises"]
        self.assertEqual(week1[0]["name"], "Goblet squat or back squat")
        self.assertEqual(week1[0]["sets"], 2)
        self.assertEqual(self.program["sessions"]["week2_upper"]["exercises"][0]["sets"], 3)
        self.assertEqual(self.program["sessions"]["week3_push"]["exercises"][0]["sets"], 2)
        self.assertEqual(self.program["sessions"]["week4_upper"]["exercises"][0]["sets"], 4)
        self.assertEqual(self.program["sessions"]["week4_pull"]["exercises"][-1]["sets"], 2)
        self.assertEqual(self.program["sessions"]["main_legs"]["exercises"][-1]["sets"], 4)
        self.assertEqual(self.program["sessions"]["main_upper"]["exercises"][0]["rir"], "2-3")
        self.assertIn("morning", self.program["mobility"])
        self.assertEqual(self.program["nutrition"]["daily_targets"]["energy_kcal"], 3050)
        self.assertEqual(self.program["nutrition"]["daily_targets"]["protein_g"], 245)
        self.assertTrue(any(item["name"] == "Inositol" and item["status"] == "Drop"
                            for item in self.program["supplements"]["stack"]))


class ResolverTests(unittest.TestCase):
    def test_required_dates(self):
        sat = resolve_day("2026-12-19")
        self.assertEqual(sat["phase"], "Week 1 ramp-up")
        self.assertEqual(sat["session_name"], "Full body, technique focus")
        self.assertEqual(sat["day_type"], "Training")

        tue = resolve_day("2026-12-22")
        self.assertEqual(tue["phase"], "Week 1 ramp-up")
        self.assertEqual(tue["day_type"], "Rest")
        self.assertEqual(tue["session_name"], "Rest")

        wed = resolve_day("2026-12-30")
        self.assertEqual(wed["phase"], "Week 2 ramp-up")
        self.assertEqual(wed["day_type"], "Rest")

        main = resolve_day("2027-01-16")
        self.assertEqual(main["phase"], "Main programme")
        self.assertEqual(main["weekday"], "Saturday")
        self.assertEqual(main["session_name"], "Upper body, strength focus")

    def test_current_week_and_before_programme(self):
        monday = resolve_day(date(2026, 12, 28))
        self.assertEqual(monday["phase_id"], "week2")
        self.assertEqual(monday["session_name"], "Upper body")
        before = resolve_day("2026-12-18")
        self.assertEqual(before["phase_id"], "before")


class ReadinessTests(unittest.TestCase):
    def test_worked_examples(self):
        for grip, baseline, soreness, sleep, verdict, pct in EXAMPLES:
            result = readiness(grip, [], soreness, sleep, "Training", baseline_kg=baseline)
            self.assertEqual(result["level"], verdict, (grip, soreness, sleep, result))
            self.assertAlmostEqual(result["pct"], pct, places=1)

    def test_boundaries_are_inclusive(self):
        planned = readiness(95, [], 1, 5, "Training", baseline_kg=100)
        self.assertEqual(planned["level"], "train as planned")
        self.assertAlmostEqual(planned["pct"], -5.0)
        lighter = readiness(90, [], 1, 5, "Training", baseline_kg=100)
        self.assertEqual(lighter["level"], "train lighter")
        self.assertAlmostEqual(lighter["pct"], -10.0)

    def test_fewer_than_seven_readings(self):
        result = readiness(55, [55, 54, 56, 55, 54, 55], 1, 5, "Training")
        self.assertEqual(result["level"], "phase plan")
        self.assertIn("fewer than a week of readings", result["reasons"][0])

    def test_missing_soreness_or_sleep_uses_grip_only(self):
        result = readiness(52, [], None, None, "Training", baseline_kg=55)
        self.assertEqual(result["level"], "train lighter")
        self.assertFalse(result["poor_soreness_or_sleep"])
        stepped = readiness(57, [], None, 2, "Training", baseline_kg=55)
        self.assertEqual(stepped["level"], "train lighter")
        self.assertTrue(stepped["poor_soreness_or_sleep"])

    def test_baseline_from_previous_readings(self):
        previous = [55, 55, 55, 55, 55, 55, 55]
        result = readiness(52, previous, 1, 5, "Training")
        self.assertEqual(result["level"], "train lighter")
        self.assertAlmostEqual(result["baseline_7day_kg"], 55)


class CalorieTests(unittest.TestCase):
    def test_slow_gain_adds_calories(self):
        result = calorie_adjustment(74.2, 74.0, 73.8)
        self.assertEqual(result["kcal_delta"], 200)
        self.assertTrue(result["protein_unchanged"])
        self.assertEqual(result["protein_g"], 245)

    def test_fast_gain_trims_and_keeps_protein(self):
        result = calorie_adjustment(75.6, 74.8, 74.0)
        self.assertIn("150 to 200", result["action"])
        self.assertTrue(result["protein_unchanged"])
        self.assertEqual(result["protein_g"], 245)
        chosen = calorie_adjustment(75.6, 74.8, 74.0, FitnessSettings(trim_kcal=150))
        self.assertEqual(chosen["kcal_delta"], -150)

    def test_otherwise_no_change(self):
        result = calorie_adjustment(74.5, 74.0, 73.6)
        self.assertEqual(result["action"], "no change")

    def test_missing_weeks_no_change(self):
        result = calorie_adjustment(74.5, 74.0, None)
        self.assertEqual(result["action"], "no change")
        self.assertEqual(result["reason"], "not enough data")

    def test_weekly_average_uses_saturday_weeks(self):
        weigh_ins = {
            "2026-12-26": 74.0,
            "2026-12-28": 74.2,
            "2026-12-19": 73.5,
        }
        week = weekly_average(weigh_ins, "2026-12-28")
        self.assertEqual(week["week_start"], "2026-12-26")
        self.assertAlmostEqual(week["average_kg"], 74.1)
        strict = weekly_average(weigh_ins, "2026-12-28", FitnessSettings(min_weigh_ins=4))
        self.assertTrue(strict["missing"])


class ProgressionDeloadCycleTests(unittest.TestCase):
    def test_double_progression_and_form(self):
        exercise = {"name": "Barbell bench press", "reps": "5-6", "region": "upper"}
        hold = next_weight(exercise, [6, 6, 5], True, 60)
        self.assertEqual(hold["action"], "build the reps back up")
        form = next_weight(exercise, [6, 6, 6], False, 60)
        self.assertEqual(form["reason"], "form comes first")
        ready = next_weight(exercise, [6, 6, 6], True, 60)
        self.assertEqual(ready["action"], "add the smallest weight increase next session")
        self.assertEqual(ready["increment_kg_range"], [1, 2.5])
        chosen = next_weight(exercise, [6, 6, 6], True, 60, FitnessSettings(upper_increment_kg=2.5))
        self.assertEqual(chosen["weight_kg"], 62.5)
        lower = next_weight({"reps": "8-10", "region": "lower"}, [10, 10], True, 80)
        self.assertEqual(lower["increment_kg_range"], [2.5, 5])

    def test_deload_rules(self):
        self.assertEqual(deload_due(3, True, False)["status"], "suggest deload now")
        self.assertEqual(deload_due(3, False, True)["status"], "suggest deload now")
        self.assertEqual(deload_due(6, False, False)["status"], "deload window open (every 6 to 8 weeks)")
        self.assertEqual(deload_due(4, False, False)["status"], "no deload")
        self.assertEqual(deload_due(None, False, False)["reason"], "deload count start is unset")

    def test_ashwagandha_cycle(self):
        unset = ashwagandha_status("2026-12-29")
        self.assertEqual(unset["status"], "unset")
        settings = FitnessSettings(
            ashwagandha_cycle_start=date(2026, 12, 1),
            ashwagandha_off_weeks=2,
        )
        on = ashwagandha_status("2026-12-29", settings)
        self.assertEqual(on["status"], "on")
        off = ashwagandha_status("2027-01-27", settings)
        self.assertEqual(off["status"], "off (cycle break)")

    def test_today_plan_adjusts_a_lighter_session(self):
        checkins = [{"day": f"2026-12-{day:02d}", "grip_kg": 55} for day in range(21, 28)]
        checkins.append({"day": "2026-12-28", "grip_kg": 52, "soreness": 1, "sleep_score": 5})
        plan = today_plan("2026-12-28", checkins=checkins)
        self.assertEqual(plan["readiness"]["level"], "train lighter")
        self.assertEqual(plan["session"]["exercises"][0]["sets"], 2)
        rest = today_plan("2026-12-30")
        self.assertEqual(rest["day_type"], "Rest")
        self.assertEqual(rest["nutrition"]["kind"], "rest_day")


class PackageDataTests(unittest.TestCase):
    def test_program_file_is_beside_the_module(self):
        path = Path(__file__).resolve().parent.parent / "sebastian" / "fitness" / "program.json"
        self.assertTrue(path.is_file())
