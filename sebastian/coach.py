"""Daily coaching records, profile, and stall checks, kept in the local store."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .approvals import ApprovalGate
from .fitness.core import brief_lines, today_plan
from .fitness.settings import FitnessSettings
from .store import Store

DOMAINS = {
    "learning": "Daily learning",
    "mental": "Mental training",
    "physical": "Physical training",
    "macros": "Macros",
    "workout": "Workouts",
    "fitness": "Fitness goals",
}
STALL_AFTER = timedelta(days=7)
MACRO_KEYS = ("kcal", "protein", "carbs", "fat")
MEASUREMENTS = {
    "weight": ("Weight", "kg"),
    "height": ("Height", "cm"),
    "chest": ("Chest", "cm"),
    "waist": ("Waist", "cm"),
    "hips": ("Hips", "cm"),
    "arm": ("Arm", "cm"),
    "thigh": ("Thigh", "cm"),
    "body_fat": ("Body fat", "%"),
}
PHASES = {
    "mass": "Year 1 mass",
    "strength": "Overall strength and hypertrophy",
}
TRAINING_DOMAINS = {"physical", "workout", "fitness"}
RECOVERY = re.compile(
    r"\b(sore|soreness|aching|too tired|i(?:'m| am) tired|exhausted|wiped out|knackered)\b",
    re.I,
)


def proposed_approach(goal: dict) -> str:
    current = (goal.get("plan") or "").strip() or "the current approach"
    title = goal["title"]
    return (
        f"Change the approach for {title}: keep the aim, break {current} into smaller daily steps, "
        "and review again in a week."
    )


def _parse(stamp: str | None) -> datetime | None:
    if not stamp:
        return None
    moment = datetime.fromisoformat(stamp)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def _number(value, label: str) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"Please give a number for {label}.") from None
    if number < 0:
        raise ValueError(f"Please give a number for {label}.")
    return number


class Coach:
    def __init__(self, store: Store, gate: ApprovalGate, zone):
        self.store = store
        self.gate = gate
        self.zone = zone

    def today(self) -> str:
        return self.store.clock().astimezone(self.zone).date().isoformat()

    def snapshot(self) -> dict:
        self.review()
        profile = self.store.coach_profile()
        today = self.today()
        return {
            "domains": [{"id": key, "label": label} for key, label in DOMAINS.items()],
            "measurements": [{"id": key, "label": label, "unit": unit} for key, (label, unit) in MEASUREMENTS.items()],
            "phases": [{"id": key, "label": label} for key, label in PHASES.items()],
            "goals": self.store.coach_goals(),
            "entries": self.store.coach_entries(30),
            "today": self.store.coach_entries(30, today),
            "profile": profile,
            "targets": self.targets(),
            "today_macros": self.today_macros(),
            "recent_measurements": self.store.coach_measurements(20),
            "today_measurements": self.store.coach_measurements(20, today),
            "sets": self.store.coach_sets(30),
            "today_sets": self.store.coach_sets(30, today),
            "session": self.store.coach_session(today),
            "today_plan": self.today_plan(),
            "checkin": self.store.fitness_checkin(today),
        }

    def fitness_settings(self) -> FitnessSettings:
        return FitnessSettings.from_mapping(self.store.fitness_settings())

    def today_plan(self) -> dict:
        today = self.today()
        return today_plan(
            today,
            checkins=self.store.fitness_checkins(90),
            weigh_ins=self.store.bodyweight_series(),
            sets=self.store.coach_sets(200),
            settings=self.fitness_settings(),
        )

    def save_checkin(self, grip_kg=None, soreness=None, sleep=None, bodyweight_kg=None, notes: str = "") -> dict:
        values = {}
        if grip_kg not in (None, ""):
            values["grip_kg"] = _number(grip_kg, "grip")
        if soreness not in (None, ""):
            score = int(float(soreness))
            if score < 1 or score > 5:
                raise ValueError("Soreness is scored from 1 to 5.")
            values["soreness"] = score
        if sleep not in (None, ""):
            score = int(float(sleep))
            if score < 1 or score > 5:
                raise ValueError("Sleep is scored from 1 to 5.")
            values["sleep_score"] = score
        if bodyweight_kg not in (None, ""):
            values["bodyweight_kg"] = _number(bodyweight_kg, "bodyweight")
        if notes:
            values["notes"] = str(notes).strip()
        if not values:
            raise ValueError("Please give a grip reading, soreness, sleep or bodyweight.")
        row = self.store.save_fitness_checkin(self.today(), **values)
        if row.get("bodyweight_kg") is not None:
            self.store.add_coach_measurement(self.today(), "weight", float(row["bodyweight_kg"]), "kg")
            self.store.save_coach_profile(weight_kg=float(row["bodyweight_kg"]))
        return row

    def targets(self) -> dict:
        profile = self.store.coach_profile() or {}
        return {key: profile.get(key) for key in MACRO_KEYS}

    def today_macros(self) -> dict:
        totals = {key: 0.0 for key in MACRO_KEYS}
        logged = False
        for entry in self.store.coach_entries(80, self.today()):
            if entry["domain"] != "macros":
                continue
            metrics = entry.get("metrics") or {}
            if not any(metrics.get(key) not in (None, "") for key in MACRO_KEYS):
                continue
            logged = True
            for key in MACRO_KEYS:
                if metrics.get(key) not in (None, ""):
                    totals[key] += float(metrics[key])
        totals["logged"] = logged
        return totals

    def add_goal(self, title: str, domain: str, plan: str = "", target: float | None = None,
                 unit: str = "", lower_better: bool = False) -> dict:
        if domain not in DOMAINS:
            raise ValueError("Please choose a coaching area.")
        return self.store.add_coach_goal(title, domain, plan, target, unit, lower_better)

    def log(self, domain: str, note: str, goal_id: int | None = None, value: float | None = None,
            metrics: dict | None = None) -> dict:
        if domain not in DOMAINS:
            raise ValueError("Please choose a coaching area.")
        cleaned = {}
        for key in MACRO_KEYS:
            if not metrics or metrics.get(key) in (None, ""):
                continue
            try:
                cleaned[key] = float(metrics[key])
            except (TypeError, ValueError):
                raise ValueError("Please give numbers for macros.") from None
        metrics = cleaned
        if goal_id is not None:
            goal = self.store.get("coach_goals", goal_id)
            if goal["status"] != "open":
                raise ValueError("That coaching goal is no longer open.")
            domain = goal["domain"]
        entry = self.store.add_coach_entry(domain, note, self.today(), goal_id, value, metrics)
        if goal_id is not None:
            self._note_progress(goal_id, value)
        self.review()
        return entry

    def save_profile(self, **fields) -> dict:
        current = dict(self.store.coach_profile() or {})
        allowed = {
            "weight_kg", "height_cm", "sex", "notes", "phase", "phase_notes", "mobility",
            "kcal", "protein", "carbs", "fat", "accepts_more_fat",
        }
        values = {}
        for key, raw in fields.items():
            if key not in allowed or raw in (None, ""):
                continue
            if key in {"weight_kg", "height_cm", "kcal", "protein", "carbs", "fat"}:
                values[key] = _number(raw, key.replace("_", " "))
            elif key == "accepts_more_fat":
                values[key] = 1 if raw in (True, 1, "1", "true", "yes") else 0
            elif key == "phase":
                phase = str(raw).strip().lower()
                if phase not in PHASES:
                    raise ValueError("Please choose mass, or strength.")
                values[key] = phase
            else:
                values[key] = str(raw).strip()
        if not values and current:
            return current
        if "phase" not in values and not current:
            values["phase"] = "mass"
        return self.store.save_coach_profile(**values)

    def load_profile_file(self, path: Path) -> dict:
        resolved = path.expanduser().resolve()
        repo = Path(__file__).resolve().parent.parent
        if resolved.is_relative_to(repo):
            raise ValueError("Keep the coach profile outside the code checkout.")
        payload = json.loads(resolved.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("The coach profile file must be a JSON object.")
        return self.save_profile(**payload)

    def set_phase(self, phase: str) -> dict:
        return self.save_profile(phase=phase)

    def log_macros(self, kcal=None, protein=None, carbs=None, fat=None, note: str = "") -> dict:
        metrics = {
            "kcal": _number(kcal, "kcal"),
            "protein": _number(protein, "protein"),
            "carbs": _number(carbs, "carbs"),
            "fat": _number(fat, "fat"),
        }
        metrics = {key: value for key, value in metrics.items() if value is not None}
        if not metrics:
            raise ValueError("Please give at least one macro number.")
        bits = []
        labels = {"kcal": "kcal", "protein": "g protein", "carbs": "g carbohydrate", "fat": "g fat"}
        for key in MACRO_KEYS:
            if key in metrics:
                bits.append(f"{metrics[key]:g} {labels[key]}")
        text = note.strip() or ", ".join(bits)
        return self.log("macros", text, metrics=metrics)

    def log_measurement(self, kind: str, value, unit: str = "") -> dict:
        kind = str(kind or "").strip().lower().replace(" ", "_").replace("-", "_")
        aliases = {"wt": "weight", "kg": "weight", "ht": "height", "bf": "body_fat", "bodyfat": "body_fat"}
        kind = aliases.get(kind, kind)
        if kind not in MEASUREMENTS:
            raise ValueError("Please choose weight, height, chest, waist, hips, arm, thigh or body fat.")
        number = _number(value, MEASUREMENTS[kind][0].lower())
        if number is None:
            raise ValueError(f"Please give a number for {MEASUREMENTS[kind][0].lower()}.")
        unit = (unit or MEASUREMENTS[kind][1]).strip() or MEASUREMENTS[kind][1]
        item = self.store.add_coach_measurement(self.today(), kind, number, unit)
        if kind == "weight":
            self.store.save_coach_profile(weight_kg=number)
        elif kind == "height":
            self.store.save_coach_profile(height_cm=number)
        return item

    def log_set(self, exercise: str, how: str, reps=None, load_kg=None, set_number=None) -> dict:
        exercise = str(exercise or "").strip()
        how = str(how or "").strip()
        if not exercise:
            raise ValueError("Please name the exercise.")
        if not how:
            raise ValueError("Please say how the set went.")
        reps_n = None if reps in (None, "") else int(float(reps))
        load = _number(load_kg, "the load")
        number = None if set_number in (None, "") else int(float(set_number))
        return self.store.add_coach_set(self.today(), exercise, how, number, reps_n, load)

    def hear(self, text: str) -> str | None:
        if not RECOVERY.search(text or ""):
            return None
        reason = "sore" if re.search(r"\b(sore|soreness|aching)\b", text, re.I) else "tired"
        return self.propose_lighter(reason)

    def propose_lighter(self, reason: str) -> str:
        reason = "sore" if str(reason).lower().startswith("sore") else "tired"
        proposal = self._lighter_text(reason)
        signed = [goal for goal in self.store.coach_goals() if goal["signed_off"] and goal["domain"] in TRAINING_DOMAINS]
        existing = self.store.coach_session(self.today())
        if existing and existing["status"] in {"applied", "waiting_approval"} and existing["reason"] == reason:
            return self._session_reply(existing)
        session = self.store.add_coach_session(self.today(), reason, proposal, "proposed")
        if signed:
            approval = self.gate.request(
                "session_change",
                f"Use a lighter session today because you are {reason}",
                {"session_id": session["id"], "day": session["day"], "proposal": proposal,
                 "goal_ids": [goal["id"] for goal in signed]},
            )
            session = self.store.update_coach_session(
                session["id"], status="waiting_approval", approval_id=approval["id"],
            )
            return (
                f"You sound {reason}. I propose a lighter session for today: {proposal} "
                f"A signed-off training plan is in place, so this waits for your approval "
                f"(request {approval['id']})."
            )
        session = self.store.update_coach_session(session["id"], status="applied")
        return f"You sound {reason}. I propose a lighter session for today: {proposal}"

    def apply_session(self, session_id: int) -> str:
        session = self.store.get("coach_sessions", session_id)
        self.store.update_coach_session(session_id, status="applied")
        return f"Approved. Today's session is lighter: {session['proposal']}"

    def model_context(self) -> str:
        profile = self.store.coach_profile()
        plan = self.today_plan()
        lines = [
            "Today's programme (computed locally; do not override readiness, calories, progression or deload):",
            f"- {plan['label']}: {plan['phase']}, {plan['day_type']} day, {plan['session_name']}.",
            f"- Readiness: {plan['readiness'].get('level')}.",
        ]
        if not profile:
            return "\n".join(lines)
        phase = PHASES.get(profile.get("phase") or "mass", profile.get("phase") or "mass")
        lines.extend([
            "Coach profile (local records):",
            f"- Weight {self._fmt(profile.get('weight_kg'))} kg, height {self._fmt(profile.get('height_cm'))} cm"
            + (f", {profile['sex']}" if profile.get("sex") else ""),
            f"- Goal phase: {phase}. {profile.get('phase_notes') or ''}".rstrip(),
        ])
        if profile.get("notes"):
            lines.append(f"- Notes: {profile['notes']}")
        if profile.get("mobility"):
            lines.append(f"- Mobility: {profile['mobility']}")
        targets = self.targets()
        if any(targets.get(key) is not None for key in MACRO_KEYS):
            lines.append(
                "- Daily targets: "
                f"{self._fmt(targets.get('kcal'))} kcal, "
                f"{self._fmt(targets.get('protein'))} g protein, "
                f"{self._fmt(targets.get('carbs'))} g carbohydrate, "
                f"{self._fmt(targets.get('fat'))} g fat."
            )
        if profile.get("accepts_more_fat"):
            lines.append("- Extra dietary fat is acceptable.")
        today = self.today_macros()
        if today.get("logged"):
            lines.append(
                "- Today's macros so far: "
                f"{today['kcal']:g} kcal, {today['protein']:g} g protein, "
                f"{today['carbs']:g} g carbohydrate, {today['fat']:g} g fat."
            )
        session = self.store.coach_session(self.today())
        if session:
            lines.append(f"- Today's session: {session['status']}. {session['proposal']}")
        sets = self.store.coach_sets(6, self.today())
        if sets:
            lines.append("- Today's sets:")
            for item in sets:
                load = f" at {item['load_kg']:g} kg" if item.get("load_kg") is not None else ""
                reps = f"{item['reps']} reps" if item.get("reps") is not None else "a set"
                lines.append(f"  - {item['exercise']}: {reps}{load}. {item['how']}")
        measures = self.store.coach_measurements(6)
        if measures:
            lines.append("- Recent measurements:")
            for item in measures:
                label = MEASUREMENTS.get(item["kind"], (item["kind"], item["unit"]))[0]
                lines.append(f"  - {item['day']} {label}: {item['value']:g} {item['unit']}")
        return "\n".join(lines)

    def summary(self) -> str:
        snap = self.snapshot()
        plan = snap.get("today_plan") or {}
        lines = ["Coaching records:"]
        if plan:
            lines.extend(brief_lines(plan))
        profile = snap["profile"]
        if profile:
            phase = PHASES.get(profile.get("phase") or "mass", profile.get("phase") or "")
            lines.append(
                f"Profile: {self._fmt(profile.get('weight_kg'))} kg, "
                f"{self._fmt(profile.get('height_cm'))} cm. Phase: {phase}."
            )
            targets = snap["targets"]
            if any(targets.get(key) is not None for key in MACRO_KEYS):
                lines.append(
                    "Targets: "
                    f"{self._fmt(targets.get('kcal'))} kcal, "
                    f"{self._fmt(targets.get('protein'))} g protein, "
                    f"{self._fmt(targets.get('carbs'))} g carbohydrate, "
                    f"{self._fmt(targets.get('fat'))} g fat."
                )
        today = snap["today_macros"]
        if today.get("logged"):
            lines.append(
                "Today's macros: "
                f"{today['kcal']:g} kcal, {today['protein']:g} g protein, "
                f"{today['carbs']:g} g carbohydrate, {today['fat']:g} g fat."
            )
        if snap["session"]:
            lines.append(f"Today's session: {snap['session']['proposal']}")
        if not snap["goals"] and not snap["entries"] and not profile and not plan:
            return "No coaching records yet."
        for goal in snap["goals"]:
            stall = " (stalled)" if goal["stalled"] else ""
            lines.append(f"{goal['id']}. {goal['title']}{stall}")
            if goal["plan"]:
                lines.append(f"   {goal['plan']}")
        for entry in snap["entries"][:8]:
            lines.append(f"- {entry['day']} {DOMAINS.get(entry['domain'], entry['domain'])}: {entry['note']}")
        for item in snap["today_sets"][:8]:
            lines.append(f"- Set: {item['exercise']} — {item['how']}")
        return "\n".join(lines)

    def change_plan(self, goal_id: int, plan: str) -> tuple[str, dict]:
        return self.gate.change_coach_plan(goal_id, plan)

    def sign_off_plan(self, goal_id: int) -> dict:
        return self.store.sign_off_coach_plan(goal_id)

    def review(self) -> list[dict]:
        """Flag tracked goals that have stopped moving, and propose a changed approach."""
        flagged = []
        now = self.store.clock().astimezone(timezone.utc)
        for goal in self.store.coach_goals():
            if self._met(goal):
                if goal["stalled"]:
                    self._clear_stall(goal)
                continue
            last = _parse(goal["last_progress_at"] or goal["created_at"])
            if last is None or now - last < STALL_AFTER:
                continue
            flagged.append(self._flag(goal))
        return flagged

    def _lighter_text(self, reason: str) -> str:
        profile = self.store.coach_profile() or {}
        phase = profile.get("phase") or "mass"
        why = "soreness" if reason == "sore" else "tiredness"
        focus = (
            "Keep the mass work easy rather than chasing load."
            if phase == "mass"
            else "Keep the main lifts, drop the heaviest sets, and leave hypertrophy volume lighter."
        )
        mobility = profile.get("mobility") or "Finish with mobility drills."
        return (
            f"Because of {why}, cut today's working sets by about a third, use an easier load, "
            f"and stop if anything feels sharp. {focus} {mobility}"
        )

    def _session_reply(self, session: dict) -> str:
        if session["status"] == "waiting_approval":
            return (
                f"A lighter session for today is already waiting for your approval"
                f"{' (request ' + str(session['approval_id']) + ')' if session.get('approval_id') else ''}."
            )
        return f"Today's session is already lighter: {session['proposal']}"

    @staticmethod
    def _fmt(value) -> str:
        if value is None:
            return "unknown"
        number = float(value)
        return f"{number:g}"

    def _note_progress(self, goal_id: int, value: float | None) -> None:
        goal = self.store.get("coach_goals", goal_id)
        if value is None:
            self.store.mark_coach_progress(goal_id)
            self._clear_attention(goal)
            return
        previous = [row["value"] for row in self.store.coach_values(goal_id) if row["value"] is not None]
        earlier = previous[:-1]
        improved = not earlier or (
            value < min(earlier) if goal["lower_better"] else value > max(earlier)
        )
        if improved or goal["target"] is None:
            self.store.mark_coach_progress(goal_id)
            self._clear_attention(goal)

    def _met(self, goal: dict) -> bool:
        if goal["target"] is None:
            return False
        values = [row["value"] for row in self.store.coach_values(goal["id"])]
        if not values:
            return False
        best = min(values) if goal["lower_better"] else max(values)
        return best <= goal["target"] if goal["lower_better"] else best >= goal["target"]

    def _flag(self, goal: dict) -> dict:
        proposal = goal["proposed"] or proposed_approach(goal)
        pending = self.gate.pending_coach_change(goal["id"])
        if goal["signed_off"]:
            if pending is None and goal["plan"] != proposal:
                self.gate.change_coach_plan(goal["id"], proposal)
            note = f"Coach: “{goal['title']}” has stalled. A change to the signed-off plan is waiting for your approval."
        else:
            if goal["plan"] != proposal:
                self.gate.change_coach_plan(goal["id"], proposal)
            note = f"Coach: “{goal['title']}” has stalled. I have proposed a changed approach."
        attention_id = goal["attention_id"]
        if attention_id:
            try:
                item = self.store.get("attention", attention_id)
                if item["status"] == "open":
                    self.store.mark_coach_stall(goal["id"], proposal, attention_id)
                    return self.store.get("coach_goals", goal["id"])
            except LookupError:
                pass
        attention = self.store.add_attention(note)
        self.store.mark_coach_stall(goal["id"], proposal, attention["id"])
        return self.store.get("coach_goals", goal["id"])

    def _clear_stall(self, goal: dict) -> None:
        self.store.mark_coach_progress(goal["id"], goal["last_progress_at"])
        self._clear_attention(goal)

    def _clear_attention(self, goal: dict) -> None:
        attention_id = goal.get("attention_id")
        if not attention_id:
            return
        try:
            item = self.store.get("attention", attention_id)
        except LookupError:
            return
        if item["status"] == "open":
            self.store.clear_attention(attention_id)
