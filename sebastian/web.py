"""The phone web page, served on localhost only for Tailscale Serve."""

from __future__ import annotations

import json
import re
import select
import socket
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from .app import STATIC, Sebastian
from .butler import clean, number
from .listen import ListenError
from .notify import alerts
from .store import NotFound
from .voice import VoiceError, parts

HOST = "127.0.0.1"
MAX_BODY = 32 * 1024
MAX_AUDIO = 2 * 1024 * 1024

ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
}

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' data:; media-src 'self' blob:; "
        "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
}

HOST_PATTERN = re.compile(r"^(localhost|127\.0\.0\.1|[a-z0-9-]+(\.[a-z0-9-]+)*\.ts\.net)(:\d{1,5})?$")


def host_allowed(host: str) -> bool:
    return bool(HOST_PATTERN.match(host.lower()))


class Handler(BaseHTTPRequestHandler):
    server_version = "Sebastian"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    timeout = 60

    @property
    def app(self) -> Sebastian:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, format, *args):  # noqa: A002
        pass  # Keep request details out of the system journal.

    def _send(self, status: int, body: bytes, content_type: str, extra: dict[str, str] | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload, status: int = 200) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _error(self, status: int, message: str) -> None:
        self.close_connection = True
        self._json({"error": message}, status)

    def _allowed(self) -> bool:
        if not host_allowed(self.headers.get("Host", "")):
            self._error(HTTPStatus.FORBIDDEN, "This address is not allowed.")
            return False
        if self.headers.get("Tailscale-Funnel-Request"):
            self._error(HTTPStatus.FORBIDDEN, "Sebastian is private. Please turn off Tailscale Funnel.")
            return False
        expected = self.app.config.tailscale_user
        if expected:
            login = self.headers.get("Tailscale-User-Login", "")
            if login.lower() != expected.lower():
                self._error(HTTPStatus.FORBIDDEN, "Please open Sebastian through Tailscale.")
                return False
        return True

    def do_GET(self) -> None:  # noqa: N802
        if not self._allowed():
            return
        path = urlsplit(self.path).path
        if path in ASSETS:
            name, content_type = ASSETS[path]
            self._send(200, (STATIC / name).read_bytes(), content_type)
        elif path == "/api/state":
            self._json(self.app.state())
        elif path == "/api/alerts":
            self._json({"alerts": alerts(self.app)})
        elif path == "/api/log":
            self._json({"entries": self.app.store.log_entries(limit=60)})
        else:
            self._error(HTTPStatus.NOT_FOUND, "Not found.")

    def do_POST(self) -> None:  # noqa: N802
        if not self._allowed():
            return
        origin = self.headers.get("Origin")
        if origin and urlsplit(origin).netloc.lower() != self.headers.get("Host", "").lower():
            self._error(HTTPStatus.FORBIDDEN, "Cross-site requests are not allowed.")
            return
        if self.headers.get("X-Sebastian") != "1":
            self._error(HTTPStatus.FORBIDDEN, "Requests must come from Sebastian's page.")
            return
        path = urlsplit(self.path).path
        content_type = self.headers.get("Content-Type", "")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = -1
        if path == "/api/listen":
            if not content_type.startswith("audio/wav"):
                self._error(HTTPStatus.FORBIDDEN, "Requests must come from Sebastian's page.")
                return
            if not 0 < length <= MAX_AUDIO:
                self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "That request is empty or too large.")
                return
            self._listen(self.rfile.read(length))
            return
        if not content_type.startswith("application/json"):
            self._error(HTTPStatus.FORBIDDEN, "Requests must come from Sebastian's page.")
            return
        if not 0 < length <= MAX_BODY:
            self._error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "That request is empty or too large.")
            return
        try:
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            self._error(HTTPStatus.BAD_REQUEST, "I could not read that request.")
            return

        try:
            if path == "/api/speak":
                if self.app.voice is None:
                    self._error(HTTPStatus.NOT_FOUND, "Voice is not switched on.")
                    return
                self._speak(body)
                return
            if path == "/api/chat":
                message = self.app.butler.converse(body.get("text"))
            elif path == "/api/action":
                message = self._action(body)
            else:
                self._error(HTTPStatus.NOT_FOUND, "Not found.")
                return
        except NotFound:
            self._error(HTTPStatus.NOT_FOUND, "I'm afraid I can't find that item.")
            return
        except VoiceError as exc:
            self._error(HTTPStatus.SERVICE_UNAVAILABLE, str(exc))
            return
        except ListenError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        except ValueError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        self._json({"message": message, "state": self.app.state()})

    def _action(self, body: dict) -> str:
        app, s = self.app, self.app.store
        action = body.get("action")
        if action in ("add_task", "complete_task", "add_handoff", "finish_handoff", "remember",
                      "add_attention", "add_goal", "change_plan", "propose_action",
                      "add_coach_goal", "log_coach", "change_coach_plan", "sign_off_coach_plan",
                      "save_coach_profile", "set_coach_phase", "log_macros", "log_measurement",
                      "log_set", "propose_lighter", "log_checkin"):
            return app.butler.act(action, body)
        if action == "brief":
            app.briefer.prepare()
            return "Your brief is up to date."
        item_id = number(body.get("id"))
        if action == "hand_off_task":
            return f"I have taken on “{s.hand_off_task(item_id)['title']}”."
        if action == "clear_attention":
            s.clear_attention(item_id)
            return "Cleared."
        if action == "forget":
            s.forget(item_id)
            return "Removed from memory. The original entry remains in the local log."
        if action in ("signoff", "return"):
            item = s.decide_signoff(item_id, action == "signoff")
            return f"“{item['title']}” is {'signed off' if action == 'signoff' else 'back in my care'}."
        if action == "sign_off_plan":
            goal = s.sign_off_plan(item_id)
            return f"The plan for “{goal['title']}” is signed off."
        if action in ("approve", "decline"):
            decided = app.gate.decide(item_id, action == "approve", str(body.get("digest") or ""), via="tap")
            return decided["outcome"]
        raise ValueError("I don't recognise that action.")

    def _speak(self, body: dict) -> None:
        voice, log = self.app.voice, self.app.store.log
        text = clean(body.get("text"), 8000)
        pieces = parts(text)
        part = body.get("part")
        if part is not None and (type(part) is not int or not 0 <= part < len(pieces)):
            raise ValueError("That part of the passage does not exist.")
        with self.server.speaking:  # type: ignore[attr-defined]
            if self._gone():
                self.close_connection = True
                return
            try:
                if part:
                    audio = getattr(voice, "carry_on", voice.speak)(pieces[part])
                else:
                    audio = voice.speak(text if part is None else pieces[0])
            except VoiceError:
                log("voice", event="failed", part=part or 0)
                raise
        if not part:
            log("voice", event="spoken", characters=len(text), voice=getattr(voice, "last_used", voice.name))
        try:
            self._send(200, audio, voice.content_type, {"X-Speech-Parts": str(len(pieces))})
        except ConnectionError:
            self.close_connection = True
            log("voice", event="not delivered", part=part or 0)

    def _gone(self) -> bool:
        """Whether the page gave up while this request waited its turn."""
        try:
            return bool(select.select([self.connection], [], [], 0)[0]) and not self.connection.recv(1, socket.MSG_PEEK)
        except OSError:
            return True

    def _listen(self, wav: bytes) -> None:
        if self.app.listener is None:
            self._error(HTTPStatus.NOT_FOUND, "Speech recognition is not switched on.")
            return
        try:
            transcript = self.app.listener.transcribe(wav)
            self.app.store.log("voice", event="heard", characters=len(transcript))
            message = self.app.butler.converse(transcript, via="speech")
        except ListenError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        except NotFound:
            self._error(HTTPStatus.NOT_FOUND, "I'm afraid I can't find that item.")
            return
        except ValueError as exc:
            self._error(HTTPStatus.BAD_REQUEST, str(exc))
            return
        self._json({"transcript": transcript, "message": message, "state": self.app.state()})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, app: Sebastian, port: int):
        self.app = app
        self.speaking = threading.Lock()
        super().__init__((HOST, port), Handler)


def make_server(app: Sebastian, port: int | None = None) -> Server:
    return Server(app, app.config.port if port is None else port)
