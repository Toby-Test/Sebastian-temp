import contextlib
import hashlib
import http.client
import io
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from sebastian.app import Sebastian, page_version
from sebastian.approvals import ApprovalError
from sebastian.config import NANO, Config, ConfigError, cap_from
from sebastian.gateway import (
    MAX_OUTPUT_TOKENS, PINNED_MODEL, BudgetExceeded, Completion, Gateway, MockBackend,
    ModelUnavailable, NearBackend, ToolCall, VerificationFailed, parse_model_details,
)
from sebastian.store import Store
from sebastian.listen import ListenError, MockListener, pcm16_mono_16k
from sebastian.voice import (
    ENGINES, PART_CHARS, FallbackVoice, PhononVoice, VoiceError, VoiceTooSlow, ZonosVoice, build_voice, chunks,
    load_clone, to_wav, wav_seconds,
)
from sebastian.voice_setup import Asset, fetch
from sebastian.web import make_server

MELBOURNE = ZoneInfo("Australia/Melbourne")


class Clock:
    def __init__(self, moment):
        self.moment = moment

    def __call__(self):
        return self.moment


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "store"
        self.clock = Clock(datetime(2026, 12, 28, 8, 0, tzinfo=MELBOURNE))
        self.config = Config(store=self.dir, model_backend="mock")
        self.store = Store(self.dir, clock=self.clock)
        self.backend = MockBackend()
        self.gateway = Gateway(self.store, self.backend, 5 * NANO, MELBOURNE)
        self.app = Sebastian(self.config, store=self.store, gateway=self.gateway)
        self.say = self.app.butler.converse

    def tearDown(self):
        self.app.close()
        self.tmp.cleanup()


class ConfigTests(unittest.TestCase):
    def test_cap_cannot_be_raised(self):
        self.assertEqual(cap_from(""), 5 * NANO)
        self.assertEqual(cap_from("50"), 5 * NANO)
        self.assertEqual(cap_from("2.5"), int(2.5 * NANO))
        for bad in ("-1", "nan", "inf", "lots"):
            with self.assertRaises(ConfigError):
                cap_from(bad)

    def test_key_is_read_and_hidden(self):
        config = Config.from_env({"NEAR_AI_API_KEY": "test-key-value", "SEBASTIAN_STORE": "/tmp/x"})
        self.assertEqual(config.api_key, "test-key-value")
        self.assertNotIn("test-key-value", repr(config))

    def test_store_outside_checkout(self):
        root = Path(__file__).resolve().parent.parent
        if (root / ".git").exists():
            with self.assertRaises(ConfigError):
                Config.from_env({"SEBASTIAN_STORE": str(root / "data")})


class StoreTests(Base):
    def test_records_persist(self):
        self.store.add_task("Water the plants")
        self.store.remember("Prefers tea")
        again = Store(self.dir)
        self.assertEqual(again.tasks()[0]["title"], "Water the plants")
        self.assertEqual(again.memories()[0]["text"], "Prefers tea")
        again.close()
        self.assertEqual(self.store.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.dir.stat().st_mode & 0o777, 0o700)

    def test_log_is_append_only(self):
        self.store.log("action", action="x")
        db = sqlite3.connect(self.store.path)
        for sql in ("UPDATE log SET kind = 'y'", "DELETE FROM log"):
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute(sql)
        db.close()

    def test_handoff_and_signoff_flow(self):
        self.say("handoff Draft a packing list")
        self.say("finish 1 Passport, charger")
        self.assertEqual(self.store.signoffs()[0]["detail"], "Passport, charger")
        self.say("return 1")
        self.assertEqual(len(self.store.handoffs()), 1)
        self.say("finish 1 Passport, charger, adaptor")
        self.assertIn("signed off", self.say("signoff 2"))
        self.assertEqual(self.store.signoffs(), [])

    def test_conversation_is_logged(self):
        self.say("task Buy milk")
        roles = [e["detail"]["role"] for e in self.store.log_entries("conversation")]
        self.assertEqual(roles, ["assistant", "user"])


class ApprovalTests(Base):
    def test_action_waits_for_approval(self):
        sent = []
        self.app.gate.connect("send", lambda payload: sent.append(payload) or "Sent.")
        item = self.app.gate.request("send", "Email the plumber", {"to": "plumber"})
        self.assertEqual(sent, [])
        self.app.gate.decide(item["id"], True, item["digest"], via="tap")
        self.assertEqual(sent, [{"to": "plumber"}])
        with self.assertRaises(ApprovalError):
            self.app.gate.decide(item["id"], True, item["digest"], via="tap")
        self.assertEqual(len(sent), 1)

    def test_decline_and_mismatch(self):
        item = self.app.gate.request("spend", "Buy a kettle")
        with self.assertRaises(ApprovalError):
            self.app.gate.decide(item["id"], True, "wrong", via="tap")
        with self.assertRaises(ApprovalError):
            self.app.gate.decide(item["id"], True, item["digest"], via="voice")
        self.assertEqual(self.app.gate.get(item["id"])["status"], "pending")
        self.app.gate.decide(item["id"], False, item["digest"], via="typed")
        self.assertEqual(self.app.gate.get(item["id"])["status"], "declined")

    def test_unconnected_send_is_only_recorded(self):
        self.say("request send Email the plumber")
        self.assertIn("nothing was sent", self.say("approve 1"))
        events = [e["detail"]["event"] for e in self.store.log_entries("approval")]
        self.assertEqual(events, ["outcome", "approved", "requested"])

    def test_signed_off_plan_needs_approval(self):
        self.say("goal Run 5 km")
        self.say("plan 1 Twice a week")
        self.assertEqual(self.store.get("goals", 1)["plan"], "Twice a week")
        self.say("approve plan 1")
        self.assertIn("awaits your approval", self.say("plan 1 Daily"))
        self.assertEqual(self.store.get("goals", 1)["plan"], "Twice a week")
        self.say("approve 1")
        self.assertEqual(self.store.get("goals", 1)["plan"], "Daily")

    def test_stale_plan_change_is_not_applied(self):
        goal = self.store.add_goal("Read more", "One book")
        self.store.sign_off_plan(goal["id"])
        _, first = self.app.gate.change_plan(goal["id"], "Two books")
        _, second = self.app.gate.change_plan(goal["id"], "Three books")
        self.app.gate.decide(first["id"], True, first["digest"], via="tap")
        result = self.app.gate.decide(second["id"], True, second["digest"], via="tap")
        self.assertIn("not applied", result["outcome"])
        self.assertEqual(self.store.get("goals", goal["id"])["plan"], "Two books")

    def test_model_cannot_approve(self):
        self.app.gate.request("outbound", "Post a message")
        self.backend.replies.append(Completion("c1", "", 10, 10, [
            ToolCall("approve", {"id": 1}),
            ToolCall("propose_action", {"kind": "spend", "summary": "Order groceries"}),
        ]))
        reply = self.say("Please sort out the groceries")
        self.assertIn("not permitted", reply)
        self.assertEqual([a["status"] for a in self.app.gate.pending()], ["pending", "pending"])


class GatewayTests(Base):
    def test_no_key_fails_closed(self):
        config = Config(store=self.dir)
        app = Sebastian(config, store=Store(self.dir))
        self.assertIn("not connected", app.butler.converse("How are you?"))
        app.close()

    def test_verification_happens_before_sending(self):
        order = []
        self.backend.verify = lambda: order.append("verify")
        original = self.backend.complete
        self.backend.complete = lambda *a: order.append("send") or original(*a)
        self.backend.verify_response = lambda _: order.append("check")
        self.gateway.ask([{"role": "user", "content": "hi"}])
        self.assertEqual(order, ["verify", "send", "check"])

    def test_failed_verification_sends_nothing(self):
        def fail():
            raise RuntimeError("bad quote")
        self.backend.verify = fail
        with self.assertRaises(VerificationFailed):
            self.gateway.ask([{"role": "user", "content": "hi"}])
        self.assertEqual(self.backend.calls, [])
        self.assertEqual(self.gateway.spent(), 0)

    def test_bad_signature_discards_reply_but_counts_spend(self):
        def fail(_):
            raise RuntimeError("bad signature")
        self.backend.verify_response = fail
        reply = self.say("Tell me something")
        self.assertIn("discarded", reply)
        self.assertGreater(self.gateway.spent(), 0)

    def test_spend_is_settled_from_usage(self):
        self.gateway.ask([{"role": "user", "content": "hi"}])
        self.assertEqual(self.gateway.spent(), 400 * 300 + 40 * 1200)

    def test_cap_blocks_calls(self):
        with self.store.transaction() as db:
            db.execute("INSERT INTO spend (month, model, nano_usd, created_at) VALUES (?, 'x', ?, '')",
                       ("2026-12", 5 * NANO - 1000))
        with self.assertRaises(BudgetExceeded):
            self.gateway.ask([{"role": "user", "content": "hi"}])
        self.assertEqual(self.backend.calls, [])
        self.clock.moment = datetime(2027, 1, 1, 0, 30, tzinfo=MELBOURNE)
        self.gateway.ask([{"role": "user", "content": "hi"}])
        self.assertEqual(len(self.backend.calls), 1)

    def test_gateway_clamps_cap(self):
        self.assertEqual(Gateway(self.store, self.backend, 100 * NANO, MELBOURNE).cap_nano, 5 * NANO)

    def test_failed_call_keeps_reservation(self):
        def fail(*_):
            raise TimeoutError
        self.backend.complete = fail
        with self.assertRaises(ModelUnavailable):
            self.gateway.ask([{"role": "user", "content": "hi"}])
        self.assertGreaterEqual(self.gateway.spent(), MAX_OUTPUT_TOKENS * 1200)

    def test_missing_usage_keeps_reservation(self):
        self.backend.replies.append(Completion("c", "ok", None, None))
        self.gateway.ask([{"role": "user", "content": "hi"}])
        self.assertGreaterEqual(self.gateway.spent(), MAX_OUTPUT_TOKENS * 1200)

    def test_month_uses_melbourne_time(self):
        self.clock.moment = datetime(2026, 12, 31, 14, 0, tzinfo=timezone.utc)
        self.assertEqual(self.gateway.month(), "2027-01")


def details(**meta):
    base = {"verifiable": True, "attestationSupported": True, "providerType": "vllm", "ownedBy": "nearai"}
    base.update(meta)
    return {
        "modelId": PINNED_MODEL,
        "inputCostPerToken": {"amount": 300, "scale": 9, "currency": "USD"},
        "outputCostPerToken": {"amount": 1200, "scale": 9, "currency": "USD"},
        "metadata": base,
    }


class FakeClient:
    def __init__(self, key):
        self.key = key
        self.models = [object()]
        self.kind = "provider_tee"
        self.sent = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def verify(self, model):
        assert model == PINNED_MODEL
        return SimpleNamespace(gateway=object(), models=self.models)

    async def create(self, **kwargs):
        self.sent.append(kwargs)
        call = SimpleNamespace(function=SimpleNamespace(name="add_task", arguments='{"title": "x"}'))
        message = SimpleNamespace(content="Very good.", tool_calls=[call])
        return SimpleNamespace(id="chat-1", choices=[SimpleNamespace(message=message)],
                               usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20))

    async def verify_response(self, _):
        return SimpleNamespace(signature_kind=self.kind)

    def clear_response_cache(self):
        pass

    async def aclose(self):
        pass


class NearTests(Base):
    def make(self, info=None):
        holder = {}

        def factory(key):
            holder["client"] = FakeClient(key)
            return holder["client"]

        backend = NearBackend("test-key", client_factory=factory, details_fetcher=lambda: info or details())
        self.addCleanup(backend.close)
        return backend, Gateway(self.store, backend, 5 * NANO, MELBOURNE), holder

    def test_pinned_model_and_limits(self):
        backend, gateway, holder = self.make()
        result = gateway.ask([{"role": "user", "content": "hi"}])
        sent = holder["client"].sent[0]
        self.assertEqual(sent["model"], "deepseek-ai/DeepSeek-V4.1-Flash-1214")
        self.assertEqual(sent["max_completion_tokens"], MAX_OUTPUT_TOKENS)
        self.assertEqual(result.tool_calls[0].name, "add_task")
        self.assertNotIn("test-key", repr(backend))

    def test_cannot_send_without_verifying(self):
        backend, _, _ = self.make()
        with self.assertRaises(VerificationFailed):
            backend.complete([], [], 10)

    def test_gateway_only_attestation_is_refused(self):
        backend, gateway, holder = self.make()
        backend.verify()
        holder["client"].models = []
        with self.assertRaises(VerificationFailed):
            gateway.ask([{"role": "user", "content": "hi"}])
        self.assertEqual(holder["client"].sent, [])

    def test_gateway_signature_is_refused(self):
        backend, gateway, holder = self.make()
        backend.verify()
        holder["client"].kind = "gateway"
        with self.assertRaises(VerificationFailed):
            gateway.ask([{"role": "user", "content": "hi"}])

    def test_non_tee_model_is_refused(self):
        for meta in ({"verifiable": False}, {"providerType": "external"}, {"attestationSupported": False}):
            with self.assertRaises(VerificationFailed):
                parse_model_details(details(**meta))
        other = details()
        other["modelId"] = "deepseek-flash-latest"
        with self.assertRaises(VerificationFailed):
            parse_model_details(other)


class BriefTests(Base):
    def test_brief_contents(self):
        self.store.add_task("Call the bank")
        self.store.add_task("Sort receipts", can_hand_off=True)
        self.store.add_handoff("Plan the week")
        done = self.store.add_handoff("Tidy notes")
        self.store.finish_handoff(done["id"], "Notes tidied")
        self.store.add_attention("Passport renewal")
        self.app.gate.request("spend", "Renew a subscription")
        self.store.add_goal("Quiet long-range aim", long_range=True)
        text = self.app.briefer.prepare()["text"]
        for expected in ("Good morning", "Monday 28 December 2026", "Call the bank", "Sort receipts",
                         "Plan the week", "Tidy notes", "Passport renewal", "Renew a subscription",
                         "Today's training", "Week 2 ramp-up", "Upper body"):
            self.assertIn(expected, text)
        self.assertNotIn("Quiet long-range aim", text)
        self.assertEqual(len(self.store.log_entries("brief")), 1)

    def test_schedule(self):
        self.clock.moment = datetime(2026, 12, 28, 6, 59, tzinfo=MELBOURNE)
        self.assertFalse(self.app.briefer.tick())
        self.clock.moment = datetime(2026, 12, 28, 7, 0, tzinfo=MELBOURNE)
        self.assertTrue(self.app.briefer.tick())
        self.assertFalse(self.app.briefer.tick())

    def test_update_replaces_a_brief_stored_earlier_today(self):
        old = {
            "day": "2026-12-28", "date": "Monday 28 December 2026", "greeting": "Good morning.",
            "sections": [{"key": "tasks", "heading": "Your tasks", "items": []}],
            "text": "Good morning.",
        }
        with self.store.transaction() as db:
            db.execute("INSERT INTO briefs (day, body, created_at) VALUES (?, ?, ?)",
                       (old["day"], json.dumps(old), self.store.now()))
        self.assertNotIn("Today's training", self.app.briefer.today()["text"])
        self.assertTrue(self.app.briefer.tick())
        self.assertIn("Today's training", self.app.briefer.today()["text"])
        self.assertFalse(self.app.briefer.tick())

    def test_state_page_changes_when_the_phone_page_changes(self):
        static = Path(self.tmp.name) / "static"
        static.mkdir()
        (static / "app.js").write_text("old")
        with patch("sebastian.app.STATIC", static):
            before = page_version()
            self.assertEqual(before, page_version())
            (static / "app.js").write_text("new")
            self.assertNotEqual(before, page_version())
        self.assertEqual(self.app.state()["page"], page_version())

    def test_empty_brief(self):
        text = self.app.briefer.build()["text"]
        self.assertIn("Today's training", text)
        self.assertIn("Week 2 ramp-up", text)
        self.assertIn("Upper body", text)


class ButlerTests(Base):
    def test_prompt_asks_for_british_english(self):
        self.store.remember("The boiler is serviced in May")
        self.store.add_goal("Secret ambition", long_range=True)
        self.say("When is the boiler serviced?")
        system = self.backend.calls[0][0]["content"]
        self.assertIn("British English", system)
        self.assertIn("boiler is serviced in May", system)
        self.assertNotIn("Secret ambition", system)

    def test_model_can_add_task(self):
        self.backend.replies.append(Completion("c", "Certainly.", 10, 10, [ToolCall("add_task", {"title": "Post letter"})]))
        reply = self.say("Remind me to post the letter")
        self.assertIn("Post letter", reply)
        self.assertEqual(self.store.tasks()[0]["title"], "Post letter")

    def test_unknown_number(self):
        self.assertIn("can't find", self.say("done 99"))

    def test_help(self):
        self.assertIn("handoff", self.say("help"))
        self.assertIn("coach", self.say("help"))
        self.assertEqual(self.backend.calls, [])


class CoachTests(Base):
    def test_manual_entries_stay_in_the_store(self):
        self.say("log learning Read a chapter")
        self.app.butler.act("log_coach", {
            "domain": "macros", "note": "Lunch",
            "metrics": {"kcal": "650", "protein": "40", "carbs": "50", "fat": "20"},
        })
        self.app.butler.act("add_coach_goal", {
            "title": "Run 5 km", "domain": "fitness", "plan": "Two runs a week", "target": 5, "unit": "km",
        })
        again = Store(self.dir)
        self.assertEqual(again.coach_entries()[0]["note"], "Lunch")
        self.assertEqual(again.coach_entries()[0]["metrics"]["protein"], 40.0)
        self.assertEqual(again.coach_goals()[0]["title"], "Run 5 km")
        again.close()

    def test_stall_changes_unsigned_plan_and_brief_attention_only(self):
        self.app.butler.act("add_coach_goal", {
            "title": "Run 5 km", "domain": "fitness", "plan": "Two runs a week", "target": 5, "unit": "km",
        })
        self.clock.moment = datetime(2027, 1, 5, 8, 0, tzinfo=MELBOURNE)
        brief = self.app.briefer.prepare()
        text = brief["text"]
        self.assertIn("has stalled", text)
        self.assertNotIn("Two runs a week", text)
        self.assertNotIn("Your coach", text)
        goal = self.store.coach_goals()[0]
        self.assertTrue(goal["stalled"])
        self.assertIn("smaller daily steps", goal["plan"])
        self.assertEqual(self.app.gate.pending(), [])

    def test_stall_on_signed_off_plan_waits_for_approval(self):
        self.app.butler.act("add_coach_goal", {
            "title": "Run 5 km", "domain": "fitness", "plan": "Two runs a week", "target": 5,
        })
        self.app.butler.act("sign_off_coach_plan", {"id": 1})
        self.clock.moment = datetime(2027, 1, 5, 8, 0, tzinfo=MELBOURNE)
        self.app.coach.review()
        self.assertEqual(self.store.coach_goals()[0]["plan"], "Two runs a week")
        pending = self.app.gate.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["kind"], "plan_change")
        self.app.gate.decide(pending[0]["id"], True, pending[0]["digest"], via="tap")
        self.assertIn("smaller daily steps", self.store.coach_goals()[0]["plan"])

    def test_progress_clears_a_stall(self):
        self.app.butler.act("add_coach_goal", {
            "title": "Run 5 km", "domain": "fitness", "plan": "Two runs a week", "target": 5,
        })
        self.clock.moment = datetime(2027, 1, 5, 8, 0, tzinfo=MELBOURNE)
        self.app.coach.review()
        self.app.butler.act("log_coach", {"domain": "fitness", "note": "Ran 3 km", "goal_id": 1, "value": 3})
        self.assertFalse(self.store.coach_goals()[0]["stalled"])
        self.assertEqual(self.store.attention(), [])

    def _seed_profile(self):
        self.app.coach.save_profile(
            weight_kg=80, height_cm=175, sex="male", phase="mass",
            phase_notes="Build mass this year, then overall strength with hypertrophy.",
            notes="Returning after a break.",
            mobility="Mobility drills after workouts and on off days.",
            kcal=2500, protein=180, carbs=280, fat=70, accepts_more_fat=True,
        )

    def test_profile_macros_measurements_and_sets_stay_local(self):
        self._seed_profile()
        self.say("macros 600 40 70 15 lunch")
        self.say("weigh 80.4")
        self.say("measure waist 82")
        self.say("set squat 5 100 felt steady")
        again = Store(self.dir)
        profile = again.coach_profile()
        self.assertEqual(profile["phase"], "mass")
        self.assertEqual(profile["protein"], 180)
        self.assertEqual(again.coach_entries()[0]["metrics"]["protein"], 40.0)
        kinds = {row["kind"] for row in again.coach_measurements()}
        self.assertEqual(kinds, {"weight", "waist"})
        self.assertEqual(again.coach_sets()[0]["how"], "felt steady")
        self.assertIn("Year 1 mass", self.say("coach"))
        again.close()

    def test_model_sees_profile_and_phase(self):
        self._seed_profile()
        self.say("How should I train today?")
        system = self.backend.calls[0][0]["content"]
        self.assertIn("Coach profile", system)
        self.assertIn("Year 1 mass", system)
        self.assertIn("2500 kcal", system)
        self.assertIn("80 kg", system)

    def test_sore_proposes_lighter_session(self):
        self._seed_profile()
        reply = self.say("I am sore today")
        self.assertIn("lighter session", reply)
        self.assertEqual(self.store.coach_session(self.app.coach.today())["status"], "applied")
        self.assertEqual(self.app.gate.pending(), [])
        self.assertEqual(self.backend.calls, [])

    def test_sore_on_signed_off_plan_waits_for_approval(self):
        self._seed_profile()
        self.app.butler.act("add_coach_goal", {
            "title": "Mass block", "domain": "workout", "plan": "Four hard sessions",
        })
        self.app.butler.act("sign_off_coach_plan", {"id": 1})
        reply = self.say("I am too tired to train")
        self.assertIn("waits for your approval", reply)
        self.assertEqual(self.store.coach_goals()[0]["plan"], "Four hard sessions")
        session = self.store.coach_session(self.app.coach.today())
        self.assertEqual(session["status"], "waiting_approval")
        pending = self.app.gate.pending()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["kind"], "session_change")
        self.app.gate.decide(pending[0]["id"], True, pending[0]["digest"], via="tap")
        self.assertEqual(self.store.coach_session(self.app.coach.today())["status"], "applied")
        self.assertEqual(self.store.coach_goals()[0]["plan"], "Four hard sessions")

    def test_profile_file_must_stay_outside_the_checkout(self):
        inside = Path(__file__).resolve().parent.parent / "coach-profile.json"
        with self.assertRaises(ValueError):
            self.app.coach.load_profile_file(inside)

    def test_today_plan_and_checkin(self):
        state = self.app.state()["coach"]["today_plan"]
        self.assertEqual(state["phase"], "Week 2 ramp-up")
        self.assertEqual(state["session_name"], "Upper body")
        self.assertEqual(state["day_type"], "Training")
        reply = self.say("checkin grip 55 soreness 2 sleep 4 weight 74")
        self.assertIn("Readiness: phase plan", reply)
        self.assertEqual(self.store.fitness_checkin("2026-12-28")["grip_kg"], 55.0)
        self.assertIn("Barbell bench press", self.say("today"))
        self.app.butler.act("log_checkin", {"grip_kg": 54, "soreness": 2, "sleep": 4})
        self.assertEqual(self.store.fitness_checkin("2026-12-28")["grip_kg"], 54.0)


class NotifyAndSpeechTests(Base):
    def test_alerts_are_read_only(self):
        self.store.add_attention("Passport renewal")
        item = self.app.gate.request("spend", "Renew a subscription")
        self.app.briefer.prepare()
        from sebastian.notify import alerts
        found = {alert["kind"] for alert in alerts(self.app)}
        self.assertEqual(found, {"brief", "approval", "attention"})
        self.assertEqual(self.app.gate.get(item["id"])["status"], "pending")
        self.assertEqual(self.store.attention()[0]["title"], "Passport renewal")

    def test_spoken_yes_does_not_approve(self):
        item = self.app.gate.request("send", "Email the plumber")
        reply = self.app.butler.converse("yes", via="speech")
        self.assertIn("cannot approve", reply)
        self.assertEqual(self.app.gate.get(item["id"])["status"], "pending")
        reply = self.app.butler.converse("approve 1", via="speech")
        self.assertIn("cannot approve", reply)
        self.assertEqual(self.app.gate.get(item["id"])["status"], "pending")
        self.assertIn("nothing was sent", self.say("approve 1"))

    def test_wav_must_be_short_pcm(self):
        pcm16_mono_16k(wav_bytes(0.2, 16000))
        with self.assertRaises(ListenError):
            pcm16_mono_16k(b"not a wav")
        with self.assertRaises(ListenError):
            MockListener("").transcribe(wav_bytes(0.2, 16000))


def wav_bytes(seconds=0.1, rate=24000):
    return to_wav(b"\x00\x00" * int(seconds * rate), rate)


class FakeLlama(BaseHTTPRequestHandler):
    received = []
    delay = 0.0
    status = 200

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeLlama.received.append((body, self.headers.get("Authorization")))
        self.send_response(FakeLlama.status)
        self.send_header("Content-Type", "audio/pcm;rate=44100;encoding=signed-int;bits=16")
        self.end_headers()
        try:
            for _ in range(4):
                self.wfile.write(b"\x00\x00" * 4410)
                self.wfile.flush()
                time.sleep(FakeLlama.delay)
        except OSError:
            pass

    def log_message(self, *args):
        pass


class FakeEngine:
    content_type = "audio/wav"

    def __init__(self, name, fail=None, clock=None, cost=0.0, length=1.0):
        self.name, self.fail, self.clock, self.cost, self.length = name, fail, clock, cost, length
        self.calls = 0

    def speak(self, text):
        self.calls += 1
        if self.clock:
            self.clock[0] += self.cost
        if self.fail:
            raise self.fail
        return wav_bytes(self.length)


class VoiceTests(unittest.TestCase):
    def test_default_engines(self):
        env = {"SEBASTIAN_STORE": "/tmp/x", "SEBASTIAN_VOICE": "on"}
        engine = build_voice(Config.from_env(env))
        self.assertIsInstance(engine, FallbackVoice)
        self.assertIsInstance(engine.primary, ZonosVoice)
        self.assertEqual(engine.primary.name, "Rupert")
        self.assertIsInstance(engine.backup, PhononVoice)
        self.assertEqual(engine.backup.name, "Hugh")
        self.assertIsNone(build_voice(Config.from_env({"SEBASTIAN_STORE": "/tmp/x"})))
        self.assertEqual(build_voice(Config.from_env({**env, "SEBASTIAN_VOICE": "phonon"})).name, "Hugh")

    def test_swappable_engine(self):
        env = {"SEBASTIAN_STORE": "/tmp/x", "SEBASTIAN_VOICE": "other"}
        other = FakeEngine("other")
        ENGINES["other"] = lambda config: other
        self.addCleanup(ENGINES.pop, "other")
        self.assertIs(build_voice(Config.from_env(env)), other)
        with self.assertRaises(ValueError):
            build_voice(Config.from_env({**env, "SEBASTIAN_VOICE": "missing"}))

    def test_chunks(self):
        text = " ".join(["This is a fairly ordinary sentence."] * 40)
        pieces = chunks(text)
        self.assertTrue(all(len(p) <= 280 for p in pieces))
        self.assertEqual(" ".join(pieces), text)
        self.assertTrue(all(len(p) <= 280 for p in chunks("word " * 200)))

    def test_zonos_only_local(self):
        with self.assertRaises(ValueError):
            ZonosVoice("http://example.com:8000")
        with self.assertRaises(ValueError):
            ZonosVoice("http://127.0.0.1:8000", "nobody")

    def llama(self):
        FakeLlama.received, FakeLlama.delay, FakeLlama.status = [], 0.0, 200
        server = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlama)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def test_zonos_speaks_in_pieces(self):
        voice = ZonosVoice(self.llama(), key="local-key")
        audio = voice.speak("**Good** morning. " + "Another sentence follows here. " * 15)
        self.assertEqual(len(FakeLlama.received), 2)
        body, auth = FakeLlama.received[0]
        self.assertEqual(body["voice"], "Rupert_en-British_M_1")
        self.assertTrue(body["input"].startswith("Good morning."))
        self.assertEqual(auth, "Bearer local-key")
        self.assertAlmostEqual(wav_seconds(audio), 0.8, places=2)

    def test_zonos_failure_and_stall(self):
        url = self.llama()
        FakeLlama.status = 500
        with self.assertRaises(VoiceError):
            ZonosVoice(url).speak("Hello.")
        FakeLlama.status, FakeLlama.delay = 200, 0.5
        with self.assertRaises(VoiceTooSlow):
            ZonosVoice(url, timeout=0.1).speak("Hello.")

    def test_clone_needs_consent(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "voice.wav"
            clip.write_bytes(wav_bytes())
            with self.assertRaises(ValueError):
                load_clone(clip)
            (Path(tmp) / "voice.wav.consent").write_text("The speaker agreed.")
            voice = ZonosVoice(self.llama(), clone=load_clone(clip))
            voice.speak("Hello.")
            body = FakeLlama.received[0][0]
            self.assertIn("speaker_ref_b64", body)
            self.assertNotIn("voice", body)

    def test_phonon_missing_model(self):
        with self.assertRaises(VoiceError):
            PhononVoice("/nonexistent").speak("Hello.")

    def test_fallback_on_failure_and_cooldown(self):
        now = [100.0]
        reasons = []
        rupert = FakeEngine("Rupert", fail=VoiceError("down"))
        hugh = FakeEngine("Hugh")
        voice = FallbackVoice(rupert, hugh, cooldown=60, clock=lambda: now[0], on_fallback=reasons.append)
        voice.speak("Hello.")
        self.assertEqual((voice.last_used, reasons), ("Hugh", ["failed"]))
        voice.speak("Hello again.")
        self.assertEqual(rupert.calls, 1)
        rupert.fail = None
        now[0] += 61
        voice.speak("Later.")
        self.assertEqual(voice.last_used, "Rupert")

    def test_fallback_when_slow(self):
        now = [0.0]
        reasons = []
        rupert = FakeEngine("Rupert", clock=now, cost=10, length=5)
        voice = FallbackVoice(rupert, FakeEngine("Hugh"), clock=lambda: now[0], on_fallback=reasons.append)
        voice.speak("Hello.")
        self.assertEqual((voice.last_used, reasons), ("Hugh", ["slow"]))
        fast = FallbackVoice(FakeEngine("Rupert", clock=now, cost=4, length=8), FakeEngine("Hugh"),
                             clock=lambda: now[0])
        fast.speak("Hello.")
        self.assertEqual(fast.last_used, "Rupert")

    def test_a_passage_keeps_the_voice_that_began_it(self):
        now = [0.0]
        rupert = FakeEngine("Rupert", clock=now, cost=4, length=8)
        voice = FallbackVoice(rupert, FakeEngine("Hugh"), cooldown=60, clock=lambda: now[0])
        voice.speak("First part.")
        rupert.cost = 20
        voice.carry_on("A slow part.")
        self.assertEqual(voice.last_used, "Rupert")
        voice.speak("A new passage.")
        self.assertEqual(voice.last_used, "Hugh")
        now[0] += 61
        voice.carry_on("The cooldown ended partway through.")
        self.assertEqual(voice.last_used, "Hugh")
        rupert.cost = 4
        voice.speak("Another passage.")
        self.assertEqual(voice.last_used, "Rupert")
        rupert.fail = VoiceError("down")
        voice.carry_on("Rupert stopped working.")
        self.assertEqual(voice.last_used, "Hugh")

    def test_both_engines_fail(self):
        voice = FallbackVoice(FakeEngine("Rupert", fail=VoiceError("a")), FakeEngine("Hugh", fail=VoiceError("b")))
        with self.assertRaises(VoiceError):
            voice.speak("Hello.")

    def test_download_checks_checksum(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.redirect_stdout(io.StringIO()):
            source = Path(tmp) / "source"
            source.write_bytes(b"model")
            root = Path(tmp) / "out"
            good = Asset(source.as_uri(), "m/model.gguf", hashlib.sha256(b"model").hexdigest())
            self.assertEqual(fetch(good, root).read_bytes(), b"model")
            bad = Asset(source.as_uri(), "m/bad.gguf", "0" * 64)
            with self.assertRaises(RuntimeError):
                fetch(bad, root)
            self.assertEqual(sorted(p.name for p in (root / "m").iterdir()), ["model.gguf"])


class WebTests(Base):
    def setUp(self):
        super().setUp()
        self.server = make_server(self.app, 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_port

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        super().tearDown()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        hdrs = {"Content-Type": "application/json", "X-Sebastian": "1"}
        hdrs.update(headers or {})
        conn.request(method, path, None if body is None else json.dumps(body), hdrs)
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response.status, data

    def test_bound_to_localhost(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

    def test_page_and_assets(self):
        for path in ("/", "/app.js", "/sw.js", "/style.css", "/manifest.webmanifest", "/icon.svg"):
            self.assertEqual(self.request("GET", path)[0], 200)
        self.assertIn(b'lang="en-GB"', self.request("GET", "/")[1])

    def test_chat_and_actions(self):
        status, data = self.request("POST", "/api/chat", {"text": "task Feed the cat"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["state"]["tasks"][0]["title"], "Feed the cat")
        status, data = self.request("POST", "/api/action", {"action": "complete_task", "id": 1})
        self.assertEqual(json.loads(data)["state"]["tasks"], [])
        status, _ = self.request("POST", "/api/action", {"action": "complete_task", "id": 42})
        self.assertEqual(status, 404)

    def test_tap_approval_needs_digest(self):
        item = self.app.gate.request("send", "Email")
        self.assertEqual(self.request("POST", "/api/action", {"action": "approve", "id": item["id"]})[0], 400)
        status, _ = self.request("POST", "/api/action", {"action": "approve", "id": item["id"], "digest": item["digest"]})
        self.assertEqual(status, 200)

    def test_access_checks(self):
        self.assertEqual(self.request("GET", "/", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.request("GET", "/", headers={"Host": "box.tail1234.ts.net"})[0], 200)
        self.assertEqual(self.request("GET", "/", headers={"Tailscale-Funnel-Request": "?1"})[0], 403)
        self.assertEqual(self.request("POST", "/api/chat", {"text": "help"}, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.request("POST", "/api/chat", {"text": "help"}, {"X-Sebastian": "0"})[0], 403)

    def test_tailscale_user(self):
        self.app.config = Config(store=self.dir, tailscale_user="owner@example.com")
        self.assertEqual(self.request("GET", "/")[0], 403)
        self.assertEqual(self.request("GET", "/", headers={"Tailscale-User-Login": "owner@example.com"})[0], 200)

    def test_voice_off(self):
        self.assertEqual(self.request("POST", "/api/speak", {"text": "hello"})[0], 404)

    def test_swapped_voice_engine(self):
        self.app.voice = SimpleNamespace(name="other", content_type="audio/mpeg", speak=lambda text: b"audio")
        self.assertEqual(self.request("POST", "/api/speak", {"text": "hello"}), (200, b"audio"))

    def test_long_passage_is_spoken_in_parts(self):
        spoken = []
        self.app.voice = SimpleNamespace(name="other", content_type="audio/wav",
                                         speak=lambda text: spoken.append(text) or b"audio")
        text = " ".join(["This is a fairly ordinary sentence."] * 25)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(conn.close)
        conn.request("POST", "/api/speak", json.dumps({"text": text, "part": 0}),
                     {"Content-Type": "application/json", "X-Sebastian": "1"})
        response = conn.getresponse()
        response.read()
        total = int(response.getheader("X-Speech-Parts"))
        self.assertGreater(total, 1)
        self.assertLessEqual(len(spoken[0]), PART_CHARS)
        for part in range(1, total):
            self.assertEqual(self.request("POST", "/api/speak", {"text": text, "part": part})[0], 200)
        self.assertEqual(" ".join(spoken), text)
        for part in (-1, total, "0", True):
            self.assertEqual(self.request("POST", "/api/speak", {"text": text, "part": part})[0], 400)
        self.assertEqual(len(spoken), total)

    def test_abandoned_reads_do_not_queue(self):
        started, release, spoken = threading.Event(), threading.Event(), []
        self.addCleanup(release.set)

        def speak(text):
            spoken.append(text)
            started.set()
            release.wait(10)
            return wav_bytes()
        self.app.voice = SimpleNamespace(name="other", content_type="audio/wav", speak=speak)
        headers = {"Content-Type": "application/json", "X-Sebastian": "1"}
        conns = [http.client.HTTPConnection("127.0.0.1", self.port, timeout=10) for _ in range(3)]
        conns[0].request("POST", "/api/speak", json.dumps({"text": "First.", "part": 0}), headers)
        self.assertTrue(started.wait(5))
        for conn in conns[1:]:
            conn.request("POST", "/api/speak", json.dumps({"text": "Abandoned.", "part": 0}), headers)
        time.sleep(0.2)
        for conn in conns[1:]:
            conn.close()
        release.set()
        self.assertEqual(conns[0].getresponse().status, 200)
        conns[0].close()
        self.assertEqual(self.request("POST", "/api/speak", {"text": "Next.", "part": 0})[0], 200)
        self.assertEqual(spoken, ["First.", "Next."])

    def test_voice_failure_is_reported_and_logged(self):
        def fail(text):
            raise VoiceError("My voice is unavailable just now.")
        self.app.voice = SimpleNamespace(name="other", content_type="audio/wav", speak=fail)
        status, data = self.request("POST", "/api/speak", {"text": "Hello.", "part": 0})
        self.assertEqual((status, json.loads(data)["error"]), (503, "My voice is unavailable just now."))
        self.assertIn("failed", [e["detail"].get("event") for e in self.app.store.log_entries(limit=5)])

    def test_alerts_endpoint_does_not_decide(self):
        item = self.app.gate.request("outbound", "Post a note")
        status, data = self.request("GET", "/api/alerts")
        self.assertEqual(status, 200)
        kinds = {alert["kind"] for alert in json.loads(data)["alerts"]}
        self.assertIn("approval", kinds)
        self.assertEqual(self.app.gate.get(item["id"])["status"], "pending")

    def test_coach_action(self):
        status, data = self.request("POST", "/api/action", {
            "action": "log_coach", "domain": "workout", "note": "Easy ride",
        })
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["state"]["coach"]["entries"][0]["note"], "Easy ride")

    def test_coach_macro_and_measurement_actions(self):
        status, data = self.request("POST", "/api/action", {
            "action": "save_coach_profile", "weight_kg": 80, "height_cm": 175, "phase": "mass",
            "kcal": 2500, "protein": 180, "carbs": 280, "fat": 70,
        })
        self.assertEqual(status, 200)
        status, data = self.request("POST", "/api/action", {
            "action": "log_macros", "kcal": 500, "protein": 35, "carbs": 40, "fat": 12,
        })
        self.assertEqual(status, 200)
        payload = json.loads(data)["state"]["coach"]
        self.assertEqual(payload["today_macros"]["protein"], 35)
        status, data = self.request("POST", "/api/action", {
            "action": "log_measurement", "kind": "chest", "value": 100,
        })
        self.assertEqual(status, 200)
        status, data = self.request("POST", "/api/action", {
            "action": "log_set", "exercise": "bench", "reps": 8, "load_kg": 60, "how": "smooth",
        })
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data)["state"]["coach"]["today_sets"][0]["how"], "smooth")

    def request_wav(self, wav):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/api/listen", wav, {"Content-Type": "audio/wav", "X-Sebastian": "1"})
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response.status, data

    def test_listen_off(self):
        self.assertEqual(self.request_wav(wav_bytes(0.2, 16000))[0], 404)

    def test_spoken_approve_is_refused(self):
        item = self.app.gate.request("send", "Email")
        self.app.listener = MockListener("approve 1")
        status, data = self.request_wav(wav_bytes(0.2, 16000))
        self.assertEqual(status, 200)
        payload = json.loads(data)
        self.assertEqual(payload["transcript"], "approve 1")
        self.assertIn("cannot approve", payload["message"])
        self.assertEqual(self.app.gate.get(item["id"])["status"], "pending")


if __name__ == "__main__":
    unittest.main()
