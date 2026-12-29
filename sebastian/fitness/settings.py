"""Open questions stay configurable. Documented defaults are used only where the spec gives one."""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import date


@dataclass
class FitnessSettings:
    # Open question 3. The precise pseudocode uses the 7 morning readings before today.
    baseline_includes_today: bool = False
    baseline_window: str = "last_7_readings"  # last_7_readings | last_7_calendar_days
    # Open question 4. Suggestion in the spec: missing soreness or sleep cannot count as poor.
    missing_soreness_sleep: str = "grip_only"
    # Open question 2. Suggestion: still log the verdict on rest days; no lifting session to adjust.
    show_readiness_on_rest_days: bool = True
    readiness_changes_thursday_mobility: bool = False
    # Thresholds from the gym guide; configurable because the guide says to adjust them later.
    train_as_planned_pct: float = -5.0
    train_lighter_pct: float = -10.0
    # Open question 9. Programme weeks run Saturday to Friday. Minimum weigh-ins and trim size stay unset.
    weight_week: str = "saturday_friday"
    min_weigh_ins: int | None = None
    trim_kcal: int | None = None
    add_kcal: int = 200
    # Open question 10. Pseudocode opens the window at 6 weeks. Count start stays unset.
    deload_window_weeks: int = 6
    deload_count_start: date | None = None
    # Open question 11.
    ashwagandha_cycle_start: date | None = None
    ashwagandha_off_weeks: int | None = None
    # Progression increments stay as the spec ranges until Toby picks a plate size.
    upper_increment_kg: float | None = None
    lower_increment_kg: float | None = None
    # Open questions 6 to 8.
    e1rm_formula: str | None = None
    one_rm_test_cadence: str | None = None
    show_rpe: bool = False
    # Open question 12. Optional supplements stay listed as "if used".
    optional_supplements: dict | None = None
    # Open question 18. Keep the guide wording.
    after_training_wording: str = "guide"

    def unset(self) -> list[str]:
        names = []
        for item in fields(self):
            value = getattr(self, item.name)
            if value is None:
                names.append(item.name)
        return names

    @classmethod
    def from_mapping(cls, data: dict | None) -> "FitnessSettings":
        settings = cls()
        if not data:
            return settings
        for item in fields(cls):
            if item.name not in data:
                continue
            value = data[item.name]
            if item.name in {"deload_count_start", "ashwagandha_cycle_start"} and isinstance(value, str) and value:
                value = date.fromisoformat(value)
            setattr(settings, item.name, value)
        return settings
