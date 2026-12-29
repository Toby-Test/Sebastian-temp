"""Wires Sebastian's parts together."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .approvals import ApprovalGate
from .brief import Briefer
from .butler import Butler
from .coach import Coach
from .config import Config
from .gateway import Gateway, build_gateway
from .listen import Listener, build_listener
from .notify import alerts
from .store import Store
from .voice import FallbackVoice, VoiceEngine, build_voice

STATIC = Path(__file__).parent / "static"


def page_version() -> str:
    """Identify the phone page's files, so an open page can tell that an update replaced them."""
    digest = hashlib.sha256()
    for path in sorted(STATIC.iterdir()):
        digest.update(path.name.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:16]


class Sebastian:
    def __init__(self, config: Config, store: Store | None = None, gateway: Gateway | None = None,
                 voice: VoiceEngine | None = None, listener: Listener | None = None):
        self.config = config
        self.page = page_version()
        self.store = store or Store(config.store)
        self.gateway = gateway or build_gateway(config, self.store)
        self.gate = ApprovalGate(self.store)
        self.briefer = Briefer(self.store, self.gate, self.gateway, config.timezone, config.brief_time)
        self.coach = Coach(self.store, self.gate, config.timezone)
        self.gate.coach = self.coach
        self.briefer.coach = self.coach
        self.butler = Butler(self.store, self.gate, self.gateway, self.briefer, self.coach)
        self.voice = voice or build_voice(config)
        self.listener = listener if listener is not None else build_listener(config)
        if isinstance(self.voice, FallbackVoice):
            self.voice.on_fallback = lambda reason: self.store.log(
                "voice", event="fallback", reason=reason, to=self.voice.backup.name)

    def state(self) -> dict:
        s = self.store
        self.coach.review()
        return {
            "page": self.page,
            "brief": self.briefer.today(),
            "brief_time": self.config.brief_time.strftime("%H:%M"),
            "timezone": self.config.timezone.key,
            "messages": s.messages(40),
            "tasks": s.tasks(),
            "handoffs": s.handoffs(),
            "signoffs": s.signoffs(),
            "attention": s.attention(),
            "approvals": self.gate.pending(),
            "decided": self.gate.recent(5),
            "goals": s.goals(),
            "memories": s.memories(50),
            "coach": self.coach.snapshot(),
            "alerts": alerts(self),
            "model": self.gateway.status(),
            "voice": self.voice is not None,
            "listen": self.listener is not None,
        }

    def close(self) -> None:
        self.gateway.close()
        self.store.close()
