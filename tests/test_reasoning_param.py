"""#1120 (FR-MODEL-1, FR-MODEL-12, NFR-PORT-1; ADR-223): the per-model ``reasoning`` param.

- ``ModelParams.reasoning`` takes ``off``, ``low``, ``medium``, ``high`` or ``null``; anything
  else is refused (the admin API's 422 is in ``tests/integration/test_model_config_api.py``).
- The adapter maps it per endpoint (``reasoning_extras``). ``null`` sends every endpoint exactly
  the body it got before the param existed (the complement of every mapping).
- An endpoint with no mapping is sent nothing, and the configuration warns with the purpose and
  host only.
- ``usage.completion_tokens_details.reasoning_tokens`` reaches ``ModelResult`` and the
  ``model_call`` span as a number; nothing when the provider sends none.
- The call's ``timeout`` is a total deadline: the SDK's own ``timeout`` is httpx's per-read one,
  which a server that trickles bytes never trips (the owner's benchmark hung for 36 minutes).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Iterator, Sequence
from datetime import datetime
from typing import Any

import httpx2 as httpx
import openai
import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import BaseModel, ValidationError

from epistrel.core.errors import InvalidRequest
from epistrel.observability import tracing
from epistrel.orchestrator.models import config as model_config
from epistrel.orchestrator.models import openai_compatible
from epistrel.orchestrator.models.access import ModelAccessLayer
from epistrel.orchestrator.models.adapter import (
    REASONING_LEVELS,
    Message,
    ModelParams,
    ModelResult,
    ProbeResult,
)
from epistrel.orchestrator.models.config import (
    ConfigReplacement,
    ConfigRow,
    EffectiveConfig,
    KeyBox,
    check_port_params,
    unmapped_reasoning,
    warn_unmapped_reasoning,
)
from epistrel.orchestrator.models.errors import ModelUnavailable
from epistrel.orchestrator.models.metrics import ModelCall, record
from epistrel.orchestrator.models.openai_compatible import (
    THINKING_DISABLED,
    OpenAICompatibleAdapter,
    reasoning_extras,
    reasoning_tokens,
    request_body,
    sdk_args,
)
from epistrel.orchestrator.models.provider_schema import (
    is_anthropic,
    reasoning_endpoint,
    reasoning_unmapped,
)
from epistrel.orchestrator.models.registry import GuardrailVerdict
from tests.auth_support import auth_settings
from tests.conftest import DUMMY_DSN
from tests.model_support import config_key

ANTHROPIC = "https://api.anthropic.com/v1"
OPENROUTER = "https://openrouter.ai/api/v1"
DEEPSEEK = "https://api.deepseek.com/v1"
LOCAL = "http://localhost:1234/v1"
OPENAI = "https://api.openai.com/v1"
LOOKALIKE = "https://openrouter.ai.example.com/v1"
ENDPOINTS = (ANTHROPIC, OPENROUTER, DEEPSEEK, LOCAL, OPENAI, LOOKALIKE)
VALUES: tuple[Any, ...] = (None, *REASONING_LEVELS)
HELLO = (Message(role="user", content="Say hello"),)
SECRET = "the-lighthouse-keeper-hid-the-map"
"""Story-like text that must never reach a log line or a span."""

EXPECTED: dict[tuple[str, Any], dict[str, Any]] = {
    (ANTHROPIC, None): {"thinking": {"type": "disabled"}},
    (ANTHROPIC, "off"): {"thinking": {"type": "disabled"}},
    (ANTHROPIC, "low"): {},
    (ANTHROPIC, "medium"): {},
    (ANTHROPIC, "high"): {},
    (OPENROUTER, None): {},
    (OPENROUTER, "off"): {"reasoning": {"enabled": False}},
    (OPENROUTER, "low"): {"reasoning": {"effort": "low"}},
    (OPENROUTER, "medium"): {"reasoning": {"effort": "medium"}},
    (OPENROUTER, "high"): {"reasoning": {"effort": "high"}},
    (DEEPSEEK, None): {},
    (DEEPSEEK, "off"): {"thinking": {"type": "disabled"}},
    (DEEPSEEK, "low"): {},
    (DEEPSEEK, "medium"): {},
    (DEEPSEEK, "high"): {},
    **{(base, value): {} for base in (LOCAL, OPENAI, LOOKALIKE) for value in VALUES},
}
"""The issue's table, per endpoint and value (``reasoning_extras``' docstring)."""


# -- the param --------------------------------------------------------------------------------


@pytest.mark.parametrize("value", VALUES)
def test_every_level_and_null_are_accepted(value: Any) -> None:
    params = ModelParams.model_validate({"reasoning": value})
    assert params.reasoning == value
    assert ("reasoning" in params.wire()) is (value is not None)


@pytest.mark.parametrize("value", ["max", "OFF", "", "none", 1, True, {"effort": "low"}])
def test_an_unknown_value_is_refused(value: Any) -> None:
    """Negative: anything outside the four levels and ``null`` is a validation error."""
    with pytest.raises(ValidationError):
        ModelParams.model_validate({"reasoning": value})


def test_the_admin_body_checks_reasoning_and_names_the_field() -> None:
    """``PUT /admin/model-config/{purpose}``'s params are checked as ``ModelParams``: a level is
    taken, an unknown value is a 422 naming ``body.params.reasoning``."""
    taken = ConfigReplacement.model_validate({"params": {"reasoning": "off"}})
    assert taken.params_for("generation") == ModelParams(reasoning="off")
    refused = ConfigReplacement.model_validate({"params": {"reasoning": "max"}})
    with pytest.raises(InvalidRequest) as caught:
        refused.params_for("generation")
    assert caught.value.details["field"] == "body.params.reasoning"


def test_a_port_takes_no_reasoning() -> None:
    """The ``embedding`` port's row takes only ``timeout`` (#138): reasoning is refused there."""
    with pytest.raises(InvalidRequest) as caught:
        check_port_params("embedding", ModelParams(reasoning="off"))
    assert caught.value.details["field"] == "body.params.reasoning"


def test_a_call_param_overrides_the_row_and_null_inherits() -> None:
    row = ModelParams(reasoning="off")
    assert row.merged(ModelParams(reasoning="high")).reasoning == "high"
    assert row.merged(ModelParams(temperature=0.2)).reasoning == "off"


# -- the wire mapping -------------------------------------------------------------------------


def test_endpoint_families_are_matched_by_exact_host() -> None:
    assert [reasoning_endpoint(base) for base in ENDPOINTS] == [
        "anthropic",
        "openrouter",
        "deepseek",
        None,
        None,
        None,
    ]


@pytest.mark.parametrize(("base", "value"), sorted(EXPECTED, key=str))
def test_reasoning_extras_per_endpoint_and_value(base: str, value: Any) -> None:
    assert reasoning_extras(base, value) == EXPECTED[base, value]


def _body(base: str, params: ModelParams, schema: type[BaseModel] | None) -> dict[str, Any]:
    return request_body(
        "m",
        HELLO,
        params,
        schema,
        strict=is_anthropic(base),
        extras=reasoning_extras(base, params.reasoning),
    )


@pytest.mark.parametrize("schema", [None, GuardrailVerdict])
@pytest.mark.parametrize("base", ENDPOINTS)
def test_null_builds_todays_exact_body_on_every_endpoint(
    base: str, schema: type[BaseModel] | None
) -> None:
    """Complement of every mapping: with ``reasoning`` unset, the body (its keys, values and
    their order on the wire) is the one the #735 builder made, ``thinking`` on
    api.anthropic.com alone."""
    params = ModelParams(temperature=0.5, max_tokens=50, seed=3)
    before = request_body(
        "m", HELLO, params, schema, strict=is_anthropic(base), thinking=is_anthropic(base)
    )
    now = _body(base, params, schema)
    assert json.dumps(now) == json.dumps(before)
    assert json.dumps(sdk_args(now), default=str) == json.dumps(sdk_args(before), default=str)


@pytest.mark.parametrize(("base", "value"), sorted(EXPECTED, key=str))
def test_the_body_carries_the_extras_and_the_sdk_sends_them_as_extra_body(
    base: str, value: Any
) -> None:
    body = _body(base, ModelParams(max_tokens=50, reasoning=value), None)
    expected = EXPECTED[base, value]
    assert {k: body[k] for k in ("thinking", "reasoning") if k in body} == expected
    assert "reasoning" not in json.dumps(body["messages"])
    args = sdk_args(body)
    assert "thinking" not in args
    assert "reasoning" not in args
    assert args.get("extra_body", {}) == expected


def test_thinking_disabled_is_not_shared_between_bodies() -> None:
    body = _body(DEEPSEEK, ModelParams(reasoning="off"), None)
    body["thinking"]["type"] = "changed"
    assert THINKING_DISABLED == {"type": "disabled"}
    assert reasoning_extras(DEEPSEEK, "off") == {"thinking": {"type": "disabled"}}


# -- over HTTP --------------------------------------------------------------------------------


class _Server:
    """An httpx transport standing in for an endpoint: records each body, answers with
    ``details`` as ``completion_tokens_details``, and refuses with a 400 naming ``reject`` a
    body carrying that key while it is set."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.reject: str | None = None
        self.reject_all: str | None = None
        self.details: dict[str, Any] | None = None

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.bodies.append(body)
        message = self.reject_all
        if message is None and self.reject is not None and self.reject in body:
            message = f"{self.reject}: unrecognized parameter"
        if message is not None:
            error = {"type": "invalid_request_error", "message": message}
            return httpx.Response(400, json={"error": error})
        usage: dict[str, Any] = {"prompt_tokens": 3, "completion_tokens": 9, "total_tokens": 12}
        if self.details is not None:
            usage["completion_tokens_details"] = self.details
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-mock",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": "hello"},
                    }
                ],
                "usage": usage,
            },
        )


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _Server:
    found = _Server()
    real = openai.AsyncOpenAI

    def client(**kwargs: Any) -> openai.AsyncOpenAI:
        transport = httpx.MockTransport(found)
        return real(**kwargs, http_client=httpx.AsyncClient(transport=transport))

    monkeypatch.setattr(openai, "AsyncOpenAI", client)
    return found


def _adapter(base_url: str, params: ModelParams) -> OpenAICompatibleAdapter:
    keybox = KeyBox(config_key())
    config = EffectiveConfig(
        purpose="generation",
        base_url=base_url,
        model="some-model",
        api_key_ciphertext=keybox.encrypt("sk-test"),
        params=params,
        revision=1,
    )

    async def resolver(_: str) -> EffectiveConfig:
        return config

    return OpenAICompatibleAdapter(resolver, keybox)


async def _complete(base: str, row: ModelParams, call: ModelParams | None = None) -> ModelResult:
    adapter = _adapter(base, row)
    try:
        return await adapter.complete("generation", HELLO, call or ModelParams(max_tokens=20))
    finally:
        await adapter.aclose()


@pytest.mark.parametrize(("base", "value"), sorted(EXPECTED, key=str))
async def test_the_row_param_reaches_the_wire(server: _Server, base: str, value: Any) -> None:
    """The model row's ``reasoning`` is what the endpoint receives (``EXPECTED``)."""
    await _complete(base, ModelParams(timeout=5, reasoning=value))
    (body,) = server.bodies
    assert {k: body[k] for k in ("thinking", "reasoning") if k in body} == EXPECTED[base, value]


@pytest.mark.parametrize("base", ENDPOINTS)
async def test_null_sends_the_same_wire_body_as_a_row_without_the_param(
    server: _Server, base: str
) -> None:
    """Complement over HTTP: a row with ``reasoning: null`` and a row without it send the same
    bytes, on every endpoint."""
    await _complete(base, ModelParams(timeout=5))
    await _complete(base, ModelParams(timeout=5, reasoning=None))
    first, second = server.bodies
    assert json.dumps(first) == json.dumps(second)
    assert ("thinking" in first) is (base == ANTHROPIC)
    assert "reasoning" not in first


async def test_the_call_param_wins_over_the_row(server: _Server) -> None:
    await _complete(
        OPENROUTER, ModelParams(timeout=5, reasoning="off"), ModelParams(reasoning="high")
    )
    assert server.bodies[0]["reasoning"] == {"effort": "high"}


async def test_a_400_naming_reasoning_is_retried_without_it_and_remembered(
    server: _Server, caplog: pytest.LogCaptureFixture
) -> None:
    """OpenRouter answering the ``reasoning`` extra with a 400 takes #735's fallback: sent again
    without it, and later calls skip it until the revision moves. The log names the purpose and
    model only."""
    server.reject = "reasoning"
    adapter = _adapter(OPENROUTER, ModelParams(timeout=5, reasoning="off"))
    try:
        with caplog.at_level("INFO", logger=openai_compatible.__name__):
            first = await adapter.complete("generation", HELLO, ModelParams(max_tokens=20))
        again = await adapter.complete("generation", HELLO, ModelParams(max_tokens=20))
    finally:
        await adapter.aclose()
    assert first.text == again.text == "hello"
    assert ["reasoning" in b for b in server.bodies] == [True, False, False]
    logged = [r.getMessage() for r in caplog.records if "thinking_fallback" in r.getMessage()]
    assert logged == ["model_call_thinking_fallback purpose=generation model=some-model"]


async def test_deepseek_thinking_400_takes_the_same_fallback(server: _Server) -> None:
    server.reject = "thinking"
    result = await _complete(DEEPSEEK, ModelParams(timeout=5, reasoning="off"))
    assert result.text == "hello"
    assert ["thinking" in b for b in server.bodies] == [True, False]


async def test_a_400_about_something_else_is_not_swallowed(server: _Server) -> None:
    """Complement: a 400 that names neither extra is not retried by the reasoning path."""
    server.reject_all = "response_format: unsupported"
    adapter = _adapter(OPENROUTER, ModelParams(timeout=5, reasoning="off"))
    try:
        with pytest.raises(openai.BadRequestError, match="response_format"):
            await adapter.complete("generation", HELLO, ModelParams(), GuardrailVerdict)
    finally:
        await adapter.aclose()
    assert len(server.bodies) == 1


async def test_no_extra_sent_means_no_reasoning_fallback(server: _Server) -> None:
    """Complement: with nothing sent for reasoning (a local endpoint), a 400 that happens to name
    ``reasoning`` is not retried by this path."""
    server.reject_all = "reasoning models are not served here"
    adapter = _adapter(LOCAL, ModelParams(timeout=5, reasoning="off"))
    try:
        with pytest.raises(openai.BadRequestError):
            await adapter.complete("generation", HELLO, ModelParams())
    finally:
        await adapter.aclose()
    assert len(server.bodies) == 1


# -- reasoning tokens -------------------------------------------------------------------------


async def test_reasoning_tokens_are_kept_when_reported(server: _Server) -> None:
    server.details = {"reasoning_tokens": 7, "audio_tokens": 0}
    reported = await _complete(OPENROUTER, ModelParams(timeout=5))
    server.details = None
    silent = await _complete(OPENROUTER, ModelParams(timeout=5))
    assert (reported.reasoning_tokens, reported.tokens_out) == (7, 9)
    assert silent.reasoning_tokens is None


@pytest.mark.parametrize("value", [None, -1, "7", True, 1.5])
def test_a_missing_or_odd_count_is_not_a_count(value: Any) -> None:
    class Details:
        reasoning_tokens = value

    class Usage:
        completion_tokens_details = Details()

    assert reasoning_tokens(Usage()) is None
    assert reasoning_tokens(None) is None


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    previous = tracing.install(tracing.provider_for(exporter, processor=SimpleSpanProcessor))
    try:
        yield exporter
    finally:
        tracing.install(previous)


def _call() -> ModelCall:
    return ModelCall(
        purpose="generation",
        model="m",
        attempt=1,
        outcome="ok",
        latency_ms=5,
        tokens_in=3,
        tokens_out=9,
    )


def test_the_span_carries_reasoning_tokens_as_a_number(spans: InMemorySpanExporter) -> None:
    record(_call(), reasoning_tokens=7)
    record(_call())
    with_count, without = [s for s in spans.get_finished_spans() if s.name == "model_call"]
    assert with_count.attributes is not None
    assert without.attributes is not None
    assert with_count.attributes["epistrel.reasoning_tokens"] == 7
    assert isinstance(with_count.attributes["epistrel.reasoning_tokens"], int)
    assert "epistrel.reasoning_tokens" not in without.attributes
    for span in (with_count, without):
        assert all(
            isinstance(v, int) or k in {"epistrel.purpose", "epistrel.model", "epistrel.outcome"}
            for k, v in (span.attributes or {}).items()
        )


class _Reported:
    """An adapter whose answer reports ``count`` reasoning tokens."""

    name = "reported"

    def __init__(self, count: int | None) -> None:
        self.count = count

    async def complete(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[BaseModel] | None = None,
    ) -> ModelResult:
        return ModelResult(
            text=SECRET,
            finish_reason="stop",
            model="m",
            latency_ms=1,
            tokens_in=3,
            tokens_out=9,
            reasoning_tokens=self.count,
        )

    async def probe(self, purpose: str) -> ProbeResult:
        raise NotImplementedError

    async def aclose(self) -> None:
        return None


@pytest.mark.parametrize("count", [41, None])
async def test_a_model_call_through_the_access_layer_records_the_count(
    spans: InMemorySpanExporter, count: int | None
) -> None:
    mal = ModelAccessLayer(auth_settings(DUMMY_DSN, model_adapter="stub"), adapter=_Reported(count))
    await mal.send("generation", [Message(role="user", content=SECRET)], None, None)
    (span,) = [s for s in spans.get_finished_spans() if s.name == "model_call"]
    assert span.attributes is not None
    assert span.attributes.get("epistrel.reasoning_tokens") == count
    assert SECRET not in json.dumps(dict(span.attributes))


# -- the configuration warning ----------------------------------------------------------------


def _row(purpose: str, base_url: str | None = None, **params: Any) -> ConfigRow:
    return ConfigRow(
        purpose=purpose,
        base_url=base_url,
        model="m" if purpose == "default" else None,
        api_key_ciphertext=None,
        params=params,
        updated_at=datetime.min,
    )


def test_unmapped_reasoning_names_each_purpose_with_its_host() -> None:
    rows = {
        "default": _row("default", LOCAL),
        "generation": _row("generation", reasoning="off"),
        "guardrail_check": _row("guardrail_check", OPENROUTER, reasoning="off"),
    }
    found = unmapped_reasoning(rows)
    assert ("generation", "localhost") in found
    assert all(host == "localhost" for _, host in found)
    assert "guardrail_check" not in {purpose for purpose, _ in found}


def test_a_default_level_reaches_every_inheriting_purpose() -> None:
    rows = {"default": _row("default", OPENAI, reasoning="low")}
    found = unmapped_reasoning(rows)
    assert ("default", "api.openai.com") in found
    assert ("generation", "api.openai.com") in found
    assert not any(purpose in ("embedding", "image_generation") for purpose, _ in found)


@pytest.mark.parametrize(
    "rows",
    [
        {"default": _row("default", LOCAL)},  # nothing set
        {"default": _row("default", OPENROUTER, reasoning="off")},  # a mapped endpoint
        {"default": _row("default", ANTHROPIC, reasoning="high")},
        {"default": _row("default", DEEPSEEK, reasoning="off")},
        {"default": _row("default", None, reasoning="off")},  # no endpoint yet
        {},  # no default row
    ],
)
def test_no_warning_without_an_unmapped_setting(
    rows: dict[str, ConfigRow], caplog: pytest.LogCaptureFixture
) -> None:
    """Complement: unset, mapped or endpoint-less settings are not warned about."""
    with caplog.at_level(logging.WARNING, logger=model_config.__name__):
        assert warn_unmapped_reasoning(rows) == []
    assert not [r for r in caplog.records if "reasoning" in r.getMessage()]


def test_the_warning_names_purpose_and_host_only(caplog: pytest.LogCaptureFixture) -> None:
    rows = {
        "default": _row("default", f"http://{SECRET}.local:1234/v1", reasoning="off"),
    }
    with caplog.at_level(logging.WARNING, logger=model_config.__name__):
        found = warn_unmapped_reasoning(rows)
    assert ("generation", f"{SECRET}.local") in found
    lines = [r.getMessage() for r in caplog.records if "reasoning_unmapped" in r.getMessage()]
    assert lines
    assert all(line.startswith("model_config_reasoning_unmapped purpose=") for line in lines)
    # The host is the operator's configuration, not story content; the reasoning value, prompts
    # and keys never appear.
    assert not any("off" in line.split(";")[0] for line in lines)


def test_reasoning_unmapped() -> None:
    assert reasoning_unmapped(LOCAL, "off")
    assert not reasoning_unmapped(LOCAL, None)
    assert not reasoning_unmapped(None, "off")
    assert not any(reasoning_unmapped(b, "off") for b in (ANTHROPIC, OPENROUTER, DEEPSEEK))


# -- the timeout is a total deadline ----------------------------------------------------------


TRICKLE_S = 0.05
"""How often the trickling server sends one more byte: far inside any per-read timeout."""


@pytest.fixture
async def trickle() -> AsyncIterator[str]:
    """A local HTTP server that answers every request with a 200 whose headers promise a long
    body, then sends one space every ``TRICKLE_S`` (OpenRouter's keep-alive padding) for up to
    30 s. Its ``base_url``."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            length = 0
            for line in head.decode("latin-1").split("\r\n"):
                if line.lower().startswith("content-length:"):
                    length = int(line.split(":", 1)[1])
            await reader.readexactly(length)
            writer.write(
                b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n"
                b"content-length: 100000\r\n\r\n"
            )
            for _ in range(int(30 / TRICKLE_S)):
                writer.write(b" ")
                await writer.drain()
                await asyncio.sleep(TRICKLE_S)
        except ConnectionError, asyncio.IncompleteReadError, asyncio.CancelledError:
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}/v1"
    finally:
        server.close()
        await asyncio.wait_for(server.wait_closed(), 5)


async def test_the_sdks_own_timeout_is_per_read(trickle: str) -> None:
    """The finding behind the fix: the ``openai`` SDK's ``timeout=0.3`` does not end a call
    whose server keeps sending a byte every 50 ms; it is still running after 1.5 s."""
    client = openai.AsyncOpenAI(base_url=trickle, api_key="sk-test", max_retries=0)
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(
                client.chat.completions.create(
                    model="m", messages=[{"role": "user", "content": "hi"}], timeout=0.3
                ),
                1.5,
            )
    finally:
        await client.close()


async def test_the_adapter_timeout_is_a_total_deadline(trickle: str) -> None:
    """The adapter ends the same call at its ``timeout`` with the SDK's ``APITimeoutError``,
    which the Model Access Layer maps to ``ModelUnavailable(timeout)``."""
    adapter = _adapter(trickle, ModelParams(timeout=0.3))
    started = time.perf_counter()
    try:
        with pytest.raises(openai.APITimeoutError):
            await adapter.complete("generation", HELLO, ModelParams())
    finally:
        await adapter.aclose()
    assert time.perf_counter() - started < 1.5


async def test_the_access_layer_reports_the_trickle_as_a_timeout(trickle: str) -> None:
    adapter = _adapter(trickle, ModelParams())
    mal = ModelAccessLayer(auth_settings(DUMMY_DSN, model_adapter="stub"), adapter=adapter)
    started = time.perf_counter()
    try:
        with pytest.raises(ModelUnavailable) as caught:
            await mal.send("generation", HELLO, ModelParams(timeout=0.3), None)
    finally:
        await adapter.aclose()
    assert caught.value.details["reason"] == "timeout"
    assert time.perf_counter() - started < 1.5


async def test_a_prompt_answer_is_not_cut_by_the_deadline(server: _Server) -> None:
    """Complement: a call that answers inside its timeout returns normally."""
    result = await _complete(LOCAL, ModelParams(timeout=5))
    assert result.text == "hello"
