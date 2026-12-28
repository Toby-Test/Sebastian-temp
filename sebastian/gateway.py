"""The model gateway: verification, the monthly spend cap and a swappable backend."""

from __future__ import annotations

import asyncio
import json
import threading
from dataclasses import dataclass, field
from typing import Protocol
from urllib import request as http
from urllib.parse import quote
from zoneinfo import ZoneInfo

from .config import MONTHLY_CAP_USD, NANO
from .store import Store

NEAR_BASE_URL = "https://cloud-api.near.ai/v1"
PINNED_MODEL = "deepseek-ai/DeepSeek-V4.1-Flash-1214"
MAX_OUTPUT_TOKENS = 1500
MAX_PROMPT_BYTES = 40_000
REQUEST_TIMEOUT = 120


class ModelUnavailable(RuntimeError):
    """The model could not be used. The message is safe to show."""


class VerificationFailed(ModelUnavailable):
    pass


class BudgetExceeded(ModelUnavailable):
    pass


@dataclass(frozen=True)
class Price:
    input_nano: int  # nano-USD per input token
    output_nano: int  # nano-USD per output token

    def cost(self, input_tokens: int, output_tokens: int) -> int:
        return input_tokens * self.input_nano + output_tokens * self.output_nano


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: dict


@dataclass(frozen=True)
class Completion:
    id: str
    text: str
    input_tokens: int | None
    output_tokens: int | None
    tool_calls: list[ToolCall] = field(default_factory=list)


class Backend(Protocol):
    """Swap this for a local model later. The gateway stays the same."""

    model: str

    def price(self) -> Price: ...

    def verify(self) -> None: ...

    def complete(self, messages: list[dict], tools: list[dict], max_tokens: int) -> Completion: ...

    def verify_response(self, completion_id: str) -> None: ...

    def close(self) -> None: ...


def prompt_size(messages: list[dict], tools: list[dict]) -> int:
    return len(json.dumps({"messages": messages, "tools": tools}, ensure_ascii=False).encode())


def input_token_bound(messages: list[dict], tools: list[dict]) -> int:
    """A generous upper bound on input tokens.

    Byte-level tokenisers produce at most one token per byte, so the byte
    count plus an allowance for the chat template is a safe ceiling.
    """
    return prompt_size(messages, tools) + 64 * (len(messages) + len(tools)) + 1024


def format_usd(nano: int) -> str:
    return f"US${nano / NANO:.2f}"


class Gateway:
    def __init__(
        self,
        store: Store,
        backend: Backend | None,
        cap_nano: int,
        zone: ZoneInfo,
        unavailable_reason: str = "",
    ):
        self.store = store
        self.backend = backend
        self.cap_nano = max(0, min(cap_nano, int(MONTHLY_CAP_USD * NANO)))
        self.zone = zone
        self.unavailable_reason = unavailable_reason or (
            "My reasoning model is not connected. Please add the NEAR AI key on the ProDesk."
        )
        self._lock = threading.Lock()

    def month(self) -> str:
        return self.store.clock().astimezone(self.zone).strftime("%Y-%m")

    def spent(self) -> int:
        row = self.store.row(
            "SELECT COALESCE(SUM(nano_usd), 0) AS total FROM spend WHERE month = ?", self.month()
        )
        return int(row["total"])

    def status(self) -> dict:
        return {
            "connected": self.backend is not None,
            "model": self.backend.model if self.backend else PINNED_MODEL,
            "reason": "" if self.backend else self.unavailable_reason,
            "spent": self.spent() / NANO,
            "cap": self.cap_nano / NANO,
            "month": self.month(),
        }

    def _reserve(self, amount: int) -> int:
        reservation = None
        with self.store.transaction() as db:
            spent = self.spent()
            if spent + amount > self.cap_nano:
                self.store.log("model", event="budget_blocked", spent_nano=spent, needed_nano=amount)
            else:
                cur = db.execute(
                    "INSERT INTO spend (month, model, nano_usd, created_at) VALUES (?, ?, ?, ?)",
                    (self.month(), self.backend.model, amount, self.store.now()),
                )
                reservation = cur.lastrowid
        if reservation is None:
            raise BudgetExceeded(
                f"I have reached my {format_usd(self.cap_nano)} monthly limit for reasoning, "
                "so I will not send any more prompts this month."
            )
        return reservation

    def _settle(self, reservation: int, completion: Completion, price: Price) -> None:
        tokens_in, tokens_out = completion.input_tokens, completion.output_tokens
        with self.store.transaction() as db:
            if not all(isinstance(n, int) and n >= 0 for n in (tokens_in, tokens_out)):
                db.execute("UPDATE spend SET status = 'estimated' WHERE id = ?", (reservation,))
                self.store.log("model", event="usage_missing", reservation=reservation)
                return
            cost = price.cost(tokens_in, tokens_out)
            db.execute(
                "UPDATE spend SET nano_usd = ?, input_tokens = ?, output_tokens = ?, status = 'settled' "
                "WHERE id = ?",
                (cost, tokens_in, tokens_out, reservation),
            )
            self.store.log(
                "model", event="call", model=self.backend.model, completion=completion.id,
                input_tokens=tokens_in, output_tokens=tokens_out, nano_usd=cost,
            )

    def ask(self, messages: list[dict], tools: list[dict] | None = None) -> Completion:
        tools = tools or []
        if self.backend is None:
            raise ModelUnavailable(self.unavailable_reason)
        if prompt_size(messages, tools) > MAX_PROMPT_BYTES:
            raise ModelUnavailable("That message is too long for me to send to my reasoning model.")
        with self._lock:
            try:
                price = self.backend.price()
            except ModelUnavailable as exc:
                self.store.log("model", event="model_rejected", error=type(exc).__name__)
                raise
            except Exception as exc:  # noqa: BLE001
                self.store.log("model", event="price_failed", error=type(exc).__name__)
                raise ModelUnavailable(
                    "I could not check the model's price, so I have sent nothing."
                ) from None

            worst_case = price.cost(input_token_bound(messages, tools), MAX_OUTPUT_TOKENS)
            reservation = self._reserve(worst_case)
            try:
                self.backend.verify()
            except Exception as exc:  # noqa: BLE001
                with self.store.transaction() as db:
                    db.execute(
                        "UPDATE spend SET nano_usd = 0, status = 'released' WHERE id = ?", (reservation,)
                    )
                    self.store.log("model", event="verification_failed", error=type(exc).__name__)
                raise VerificationFailed(
                    "I could not verify the confidential model, so I have sent nothing."
                ) from None

            try:
                completion = self.backend.complete(messages, tools, MAX_OUTPUT_TOKENS)
            except Exception as exc:  # noqa: BLE001
                # The call may have been billed, so the reservation stands.
                with self.store.transaction() as db:
                    db.execute("UPDATE spend SET status = 'unconfirmed' WHERE id = ?", (reservation,))
                    self.store.log("model", event="call_failed", error=type(exc).__name__)
                raise ModelUnavailable(
                    "My reasoning model did not answer. Please try again shortly."
                ) from None

            self._settle(reservation, completion, price)
            try:
                self.backend.verify_response(completion.id)
            except Exception as exc:  # noqa: BLE001
                self.store.log("model", event="response_rejected", error=type(exc).__name__)
                raise VerificationFailed(
                    "The reply's signature did not check out, so I have discarded it."
                ) from None
            return completion

    def close(self) -> None:
        if self.backend is not None:
            self.backend.close()


def _nano_per_token(entry: dict) -> int:
    amount, scale = entry.get("amount"), entry.get("scale")
    if (
        entry.get("currency") != "USD"
        or not isinstance(amount, int)
        or not isinstance(scale, int)
        or amount < 0
        or not 0 <= scale <= 18
    ):
        raise ModelUnavailable("The model's price is not in a form I recognise, so I have sent nothing.")
    if scale <= 9:
        return amount * 10 ** (9 - scale)
    return -(-amount // 10 ** (scale - 9))


def parse_model_details(details: dict) -> Price:
    """Accept only the pinned Confidential TEE model and read its live price."""
    meta = details.get("metadata") or {}
    if (
        details.get("modelId") != PINNED_MODEL
        or meta.get("verifiable") is not True
        or meta.get("attestationSupported") is not True
        or meta.get("providerType") != "vllm"
        or meta.get("ownedBy") != "nearai"
    ):
        raise VerificationFailed(
            "The pinned model is no longer offered as a Confidential TEE model, so I have sent nothing."
        )
    price = Price(
        _nano_per_token(details.get("inputCostPerToken") or {}),
        _nano_per_token(details.get("outputCostPerToken") or {}),
    )
    if price.input_nano <= 0 or price.output_nano <= 0:
        raise ModelUnavailable("The model's price looks wrong, so I have sent nothing.")
    return price


def fetch_model_details() -> dict:
    url = f"{NEAR_BASE_URL}/model/{quote(PINNED_MODEL, safe='')}"
    req = http.Request(url, headers={"Accept": "application/json", "User-Agent": "sebastian"})
    with http.urlopen(req, timeout=20) as response:  # noqa: S310 - fixed HTTPS address
        return json.loads(response.read(1_000_000))


def _sdk_client(api_key: str):
    from nearai_inference_sdk import InferenceClient

    return InferenceClient(
        api_key,
        base_url=NEAR_BASE_URL,
        headers={"x-no-aliasing": "true"},
        e2ee=True,
        e2ee_version=4,
        signing_algo="ed25519",
        max_retries=0,
    )


class NearBackend:
    """NEAR AI Cloud through its official SDK, which verifies attestation."""

    model = PINNED_MODEL

    def __init__(self, api_key: str | None, client_factory=_sdk_client, details_fetcher=fetch_model_details):
        self._api_key = api_key
        self._factory = client_factory
        self._details = details_fetcher
        self._client = None
        self._verified = False
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="near-ai", daemon=True)
        self._thread.start()

    def __repr__(self) -> str:
        return f"NearBackend(model={self.model!r})"

    def _run(self, coro):
        future = asyncio.run_coroutine_threadsafe(asyncio.wait_for(coro, REQUEST_TIMEOUT), self._loop)
        return future.result(REQUEST_TIMEOUT + 5)

    def _get_client(self):
        if self._client is None:
            self._client = self._factory(self._api_key)
        return self._client

    def price(self) -> Price:
        return parse_model_details(self._details())

    def verify(self) -> None:
        self._verified = False

        async def check():
            result = await self._get_client().verify(PINNED_MODEL)
            if result.gateway is None or not result.models:
                raise VerificationFailed("No model attestation was returned.")

        self._run(check())
        self._verified = True

    def complete(self, messages: list[dict], tools: list[dict], max_tokens: int) -> Completion:
        if not self._api_key:
            raise ModelUnavailable("NEAR_AI_API_KEY is not set.")
        if not self._verified:
            raise VerificationFailed("The model has not been verified.")
        self._verified = False

        async def send():
            kwargs = {"model": PINNED_MODEL, "messages": messages, "max_completion_tokens": max_tokens}
            if tools:
                kwargs["tools"] = tools
            return await self._get_client().chat.completions.create(**kwargs)

        response = self._run(send())
        message = response.choices[0].message
        calls = []
        for call in getattr(message, "tool_calls", None) or []:
            function = getattr(call, "function", None)
            if function is None:
                continue
            try:
                arguments = json.loads(function.arguments or "{}")
            except ValueError:
                continue
            if isinstance(arguments, dict):
                calls.append(ToolCall(function.name, arguments))
        usage = getattr(response, "usage", None)
        return Completion(
            id=response.id,
            text=(message.content or "").strip(),
            input_tokens=getattr(usage, "prompt_tokens", None),
            output_tokens=getattr(usage, "completion_tokens", None),
            tool_calls=calls,
        )

    def verify_response(self, completion_id: str) -> None:
        async def check():
            client = self._get_client()
            try:
                receipt = await client.verify_response(completion_id)
                if receipt.signature_kind != "provider_tee":
                    raise VerificationFailed("The reply was not signed by the model enclave.")
            finally:
                client.clear_response_cache()

        self._run(check())

    def close(self) -> None:
        if self._client is not None:
            try:
                self._run(self._client.aclose())
            except Exception:  # noqa: BLE001
                pass
            self._client = None
        if self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)
        if not self._thread.is_alive():
            self._loop.close()


class MockBackend:
    """An offline stand-in for testing. It never touches the network."""

    model = "mock/offline"

    def __init__(self, replies: list[Completion] | None = None):
        self.replies = list(replies or [])
        self.calls: list[list[dict]] = []

    def price(self) -> Price:
        return Price(300, 1200)

    def verify(self) -> None:
        pass

    def complete(self, messages: list[dict], tools: list[dict], max_tokens: int) -> Completion:
        self.calls.append(messages)
        if self.replies:
            return self.replies.pop(0)
        return Completion(
            id=f"mock-{len(self.calls)}",
            text="Certainly. This is my offline test mode, so I have not consulted the real model.",
            input_tokens=400,
            output_tokens=40,
        )

    def verify_response(self, completion_id: str) -> None:
        pass

    def close(self) -> None:
        pass


def build_gateway(config, store: Store) -> Gateway:
    backend: Backend | None
    if config.model_backend == "mock":
        backend = MockBackend()
    elif config.api_key:
        backend = NearBackend(config.api_key)
    else:
        backend = None
    return Gateway(store, backend, config.cap_nano, config.timezone)
