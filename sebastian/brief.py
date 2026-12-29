"""The morning brief, built locally from Sebastian's records."""

from __future__ import annotations

import json
import threading
from datetime import datetime, time
from zoneinfo import ZoneInfo

from .approvals import ApprovalGate
from .fitness.core import brief_lines
from .gateway import Gateway, format_usd
from .store import Store


# Raise this when the brief's sections change, so an update replaces a brief stored earlier that day.
BRIEF_FORMAT = 2


def long_date(moment: datetime) -> str:
    return f"{moment:%A} {moment.day} {moment:%B %Y}"


class Briefer:
    def __init__(self, store: Store, gate: ApprovalGate, gateway: Gateway, zone: ZoneInfo, at: time):
        self.store = store
        self.gate = gate
        self.gateway = gateway
        self.zone = zone
        self.at = at
        self.coach = None

    def local_now(self) -> datetime:
        return self.store.clock().astimezone(self.zone)

    def build(self) -> dict:
        """Goals, including long-range ones, are deliberately left out.

        Today's training comes from the deterministic programme. Other coach items
        appear only when they are already tasks or attention items.
        """
        if self.coach is not None:
            self.coach.review()
        now = self.local_now()
        tasks = self.store.tasks()
        own = [t for t in tasks if not t["can_hand_off"]]
        delegable = [t for t in tasks if t["can_hand_off"]]

        attention = [{"id": a["id"], "title": a["title"], "kind": "note"} for a in self.store.attention()]
        for approval in self.gate.pending():
            attention.append({
                "id": approval["id"],
                "kind": "approval",
                "title": f"Approval {approval['id']} ({approval['label'].lower()}): {approval['summary']}",
            })
        cap = self.gateway.cap_nano
        spent = self.gateway.spent()
        if self.gateway.backend is None:
            attention.append({"kind": "system", "title": "The reasoning model is not connected."})
        elif cap == 0 or spent >= cap * 0.8:
            attention.append({
                "kind": "system",
                "title": f"Reasoning spend is {format_usd(spent)} of the {format_usd(cap)} monthly limit.",
            })

        training_items = []
        if self.coach is not None:
            plan = self.coach.today_plan()
            training_items = [{"title": line} for line in brief_lines(plan)]

        sections = [
            {"key": "training", "heading": "Today's training", "items": training_items},
            {"key": "tasks", "heading": "Your tasks",
             "items": [{"id": t["id"], "title": t["title"]} for t in own]},
            {"key": "delegable", "heading": "Tasks you could hand to me",
             "items": [{"id": t["id"], "title": t["title"]} for t in delegable]},
            {"key": "handoffs", "heading": "Handoffs in my care",
             "items": [{"id": h["id"], "title": h["title"]} for h in self.store.handoffs()]},
            {"key": "signoffs", "heading": "Finished work awaiting your sign-off",
             "items": [{"id": s["id"], "title": s["title"], "detail": s["detail"]}
                       for s in self.store.signoffs()]},
            {"key": "attention", "heading": "Needs your attention", "items": attention},
        ]
        greeting = "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 18 else "Good evening"
        brief = {
            "format": BRIEF_FORMAT,
            "day": now.date().isoformat(),
            "date": long_date(now),
            "greeting": f"{greeting}. Here is your brief for {long_date(now)}.",
            "sections": sections,
        }
        brief["text"] = render(brief)
        return brief

    def prepare(self) -> dict:
        brief = self.build()
        with self.store.transaction() as db:
            db.execute(
                "INSERT INTO briefs (day, body, created_at) VALUES (?, ?, ?) "
                "ON CONFLICT(day) DO UPDATE SET body = excluded.body, created_at = excluded.created_at",
                (brief["day"], json.dumps(brief, ensure_ascii=False), self.store.now()),
            )
            self.store.log("brief", day=brief["day"], text=brief["text"])
        return brief

    def today(self) -> dict | None:
        row = self.store.row("SELECT * FROM briefs WHERE day = ?", self.local_now().date().isoformat())
        if row is None:
            return None
        brief = json.loads(row["body"])
        brief["prepared_at"] = row["created_at"]
        return brief

    def tick(self) -> bool:
        """Prepare today's brief once the scheduled time has passed, or replace one from an older version."""
        stored = self.today()
        if stored is None:
            due = self.local_now().time() >= self.at
        else:
            due = stored.get("format") != BRIEF_FORMAT
        if due:
            self.prepare()
            return True
        return False

    def start(self, stop: threading.Event, interval: float = 30) -> threading.Thread:
        def run():
            while not stop.is_set():
                try:
                    self.tick()
                except Exception as exc:  # noqa: BLE001
                    print(f"Morning brief failed: {type(exc).__name__}", flush=True)
                stop.wait(interval)

        thread = threading.Thread(target=run, name="morning-brief", daemon=True)
        thread.start()
        return thread


def render(brief: dict) -> str:
    lines = [brief["greeting"]]
    empty = True
    for section in brief["sections"]:
        if not section["items"]:
            continue
        empty = False
        lines.append("")
        lines.append(f"{section['heading']}:")
        for item in section["items"]:
            prefix = f"{item['id']}. " if "id" in item and item.get("kind") != "approval" else "- "
            line = prefix + item["title"]
            if item.get("detail"):
                line += f" — {item['detail']}"
            lines.append(line)
    if empty:
        lines.append("")
        lines.append("Nothing is waiting for you today.")
    return "\n".join(lines)
