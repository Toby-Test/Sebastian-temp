"""The approval gate. Nothing gated runs without an explicit decision."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable

from .store import Store

KINDS = {
    "send": "Send",
    "spend": "Spend",
    "outbound": "Outbound action",
    "plan_change": "Plan change",
    "session_change": "Lighter session",
}

NOT_CONNECTED = {
    "send": "Approved and recorded. No mailbox is connected, so nothing was sent.",
    "spend": "Approved and recorded. No payment method is connected, so nothing was paid.",
    "outbound": "Approved and recorded. No outside service is connected, so nothing left this machine.",
}


class ApprovalError(ValueError):
    pass


def digest_of(kind: str, summary: str, payload: dict) -> str:
    canonical = json.dumps(
        {"kind": kind, "summary": summary, "payload": payload},
        sort_keys=True, ensure_ascii=False, separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


def _decode(item: dict) -> dict:
    item = dict(item)
    item["payload"] = json.loads(item["payload"])
    item["label"] = KINDS[item["kind"]]
    return item


class ApprovalGate:
    def __init__(self, store: Store):
        self.store = store
        self._handlers: dict[str, Callable[[dict], str]] = {
            "plan_change": self._apply_plan_change,
            "session_change": self._apply_session_change,
        }
        self.coach = None

    def connect(self, kind: str, handler: Callable[[dict], str]) -> None:
        """Attach a future connector. It only ever runs after approval."""
        if kind not in NOT_CONNECTED:
            raise ApprovalError(f"Cannot connect {kind}")
        self._handlers[kind] = handler

    def request(self, kind: str, summary: str, payload: dict | None = None) -> dict:
        if kind not in KINDS:
            raise ApprovalError(
                "I can only gate a send, a spend, an outbound action, a plan change or a lighter session."
            )
        summary = summary.strip()
        if not summary:
            raise ApprovalError("Please say what needs approving.")
        payload = payload or {}
        digest = digest_of(kind, summary, payload)
        with self.store.transaction() as db:
            cur = db.execute(
                "INSERT INTO approvals (kind, summary, payload, digest, created_at) VALUES (?, ?, ?, ?, ?)",
                (kind, summary, json.dumps(payload, sort_keys=True), digest, self.store.now()),
            )
            self.store.log(
                "approval", event="requested", id=cur.lastrowid, kind=kind,
                summary=summary, payload=payload, digest=digest,
            )
            return self.get(cur.lastrowid)

    def get(self, approval_id: int) -> dict:
        return _decode(self.store.get("approvals", approval_id))

    def pending(self) -> list[dict]:
        return [_decode(r) for r in self.store.rows("SELECT * FROM approvals WHERE status = 'pending' ORDER BY id")]

    def recent(self, limit: int = 10) -> list[dict]:
        return [
            _decode(r)
            for r in self.store.rows(
                "SELECT * FROM approvals WHERE status != 'pending' ORDER BY id DESC LIMIT ?", limit
            )
        ]

    def decide(self, approval_id: int, approve: bool, digest: str, via: str) -> dict:
        """Record one explicit decision for one specific action."""
        if via not in ("tap", "typed"):
            raise ApprovalError("Approvals need a tap or a typed command.")
        with self.store.transaction() as db:
            item = self.get(approval_id)
            if item["status"] != "pending":
                raise ApprovalError("That request has already been decided.")
            actual = digest_of(item["kind"], item["summary"], item["payload"])
            if actual != item["digest"] or digest != actual:
                self.store.log("approval", event="mismatch", id=approval_id, via=via)
                mismatch = True
            else:
                mismatch = False
                status = "approved" if approve else "declined"
                db.execute(
                    "UPDATE approvals SET status = ?, decided_at = ? WHERE id = ?",
                    (status, self.store.now(), approval_id),
                )
                self.store.log(
                    "approval", event=status, id=approval_id, via=via,
                    summary=item["summary"], digest=actual,
                )
                if not approve:
                    db.execute("UPDATE approvals SET outcome = ? WHERE id = ?", ("Declined.", approval_id))
                elif item["kind"] in ("plan_change", "session_change"):
                    try:
                        outcome = self._handlers[item["kind"]](item["payload"])
                    except ApprovalError as exc:
                        outcome = str(exc)
                    self._outcome(approval_id, outcome)
        if mismatch:
            raise ApprovalError("That request does not match what you were shown, so I have left it alone.")
        if approve and item["kind"] not in ("plan_change", "session_change"):
            handler = self._handlers.get(item["kind"])
            if handler is None:
                outcome = NOT_CONNECTED[item["kind"]]
            else:
                try:
                    outcome = handler(item["payload"])
                except Exception as exc:  # noqa: BLE001
                    outcome = f"Approved, but the action failed ({type(exc).__name__})."
            self._outcome(approval_id, outcome)
        return self.get(approval_id)

    def _outcome(self, approval_id: int, outcome: str) -> None:
        with self.store.transaction() as db:
            db.execute("UPDATE approvals SET outcome = ? WHERE id = ?", (outcome, approval_id))
            self.store.log("approval", event="outcome", id=approval_id, outcome=outcome)

    # Plans

    def change_plan(self, goal_id: int, plan: str) -> tuple[str, dict]:
        """Change an unsigned plan directly. Queue a change to a signed-off plan."""
        with self.store.transaction():
            goal = self.store.get("goals", goal_id)
            if not goal["signed_off"]:
                return "changed", self.store._write_plan(goal_id, plan)
            approval = self.request(
                "plan_change",
                f"Change the signed-off plan for “{goal['title']}”",
                {"goal_id": goal_id, "before": goal["plan"], "after": plan},
            )
            return "queued", approval

    def change_coach_plan(self, goal_id: int, plan: str) -> tuple[str, dict]:
        """Change an unsigned coach plan directly. Queue a change to a signed-off plan."""
        with self.store.transaction():
            goal = self.store.get("coach_goals", goal_id)
            if not goal["signed_off"]:
                return "changed", self.store._write_coach_plan(goal_id, plan)
            approval = self.request(
                "plan_change",
                f"Change the signed-off coach plan for “{goal['title']}”",
                {"coach_goal_id": goal_id, "before": goal["plan"], "after": plan},
            )
            return "queued", approval

    def pending_coach_change(self, goal_id: int) -> dict | None:
        for item in self.pending():
            if item["kind"] == "plan_change" and item["payload"].get("coach_goal_id") == goal_id:
                return item
        return None

    def _apply_plan_change(self, payload: dict) -> str:
        if "coach_goal_id" in payload:
            goal = self.store.get("coach_goals", payload["coach_goal_id"])
            if goal["plan"] != payload["before"]:
                raise ApprovalError("The plan has changed since this was proposed, so I have not applied it.")
            self.store._write_coach_plan(goal["id"], payload["after"])
            return "Approved. The coach plan has been updated."
        goal = self.store.get("goals", payload["goal_id"])
        if goal["plan"] != payload["before"]:
            raise ApprovalError("The plan has changed since this was proposed, so I have not applied it.")
        self.store._write_plan(goal["id"], payload["after"])
        return "Approved. The plan has been updated."

    def _apply_session_change(self, payload: dict) -> str:
        if self.coach is None:
            raise ApprovalError("Coaching is not available.")
        return self.coach.apply_session(int(payload["session_id"]))
