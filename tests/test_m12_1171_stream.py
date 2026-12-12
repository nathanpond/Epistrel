"""#1171 (#1158 S1; NFR-PERF-9, FR-MODEL-6, FR-MODEL-11, FR-MODEL-12): streamed model calls,
without a database.

- The stub scripts a reply as chunks with per-chunk delays (``script_stream``) and streams any
  other answer in ``stream_chunk_chars`` pieces; ``complete`` answers the same text whole.
- ``ModelAccessLayer.send_stream`` yields chunks that join to the result ``send`` returns for
  the same answer, debits once and records once; an endpoint that refuses ``stream`` (a 400
  naming it) is sent the call whole, recorded as a probe plus one call, and remembered
  (``StreamMemo``); an adapter that cannot stream is sent it whole (``unsupported``).
- A consumer that stops early (``aclose``) or is cancelled leaves one ``cancelled`` record
  carrying the usage the stream reported, and one debit (complement: no double debit, no
  refund). The call's timeout and the turn's deadline cut a slow stream between chunks.
- A held play keeps a streamed answer and replays it as chunks with no model call.
- ``structured_stream`` settles the same answers as ``structured_messages`` (identical results,
  retries announced by ``Restart``; a parse-validate-retry reply streams too, and a
  fenced one settles whole as before; ``unsupported`` only for an adapter that cannot stream).
- ``OpenAICompatibleAdapter.complete_stream`` over a mock SSE endpoint: ``stream: true`` and
  ``stream_options.include_usage`` on the wire, the deltas in order, the usage chunk's counts,
  the eval trace's assembled reply, a 400 naming ``stream`` not taken for a ``max_tokens`` one,
  and an early close that closes the HTTP stream.
- Invariant 3: no chunk text in logs or metrics.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Sequence
from contextlib import aclosing, contextmanager
from typing import Any

import httpx2
import openai
import pytest
from prometheus_client import REGISTRY, generate_latest
from pydantic import BaseModel

from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.models import access as access_module
from epistrel.orchestrator.models.access import REPLAY_CHUNK_CHARS, ModelAccessLayer, StreamMemo
from epistrel.orchestrator.models.adapter import (
    Message,
    ModelParams,
    ModelResult,
    ProbeResult,
    StreamedCall,
    StreamingAdapter,
    StreamUsage,
)
from epistrel.orchestrator.models.call_trace import CALL_TRACE, Exchange
from epistrel.orchestrator.models.errors import (
    ModelUnavailable,
    ResponseFormatRejected,
    TurnDeadlineExceeded,
)
from epistrel.orchestrator.models.held import HeldCalls, holding
from epistrel.orchestrator.models.metrics import ModelCall, recording, sample
from epistrel.orchestrator.models.openai_compatible import (
    STREAM_OPTIONS,
    OpenAICompatibleAdapter,
    rejects_stream,
)
from epistrel.orchestrator.models.registry import GuardrailVerdict
from epistrel.orchestrator.models.structured import (
    SCHEMA_INSTRUCTION,
    Restart,
    Streamed,
    Uncertain,
    structured_messages,
    structured_stream,
)
from epistrel.orchestrator.models.stub import StubAdapter
from tests.auth_support import auth_settings
from tests.conftest import DUMMY_DSN
from tests.test_model_adapters import HELLO, configured, fixed
from tests.test_structured_output import models

LINE = "The lantern hums beside the quiet canal while the ferry waits."
CANARY = "VELVET-ORCHARD-1171"
"""A marker that must never reach a log line or a metric (invariant 3)."""
CHECK_MESSAGES = (
    Message(role="system", content="Judge the text."),
    Message(role="user", content="A synthetic text to judge."),
)
VALID = json.dumps({"violation": True, "confidence": 0.9})
INVALID = json.dumps({"violation": "maybe", "confidence": 0.9})
CALLS = "epistrel_model_calls_total"


async def drain(
    stream: AsyncGenerator[str | StreamedCall],
) -> tuple[list[str], StreamedCall]:
    chunks: list[str] = []
    end: StreamedCall | None = None
    async with aclosing(stream):
        async for item in stream:
            if isinstance(item, StreamedCall):
                end = item
            else:
                chunks.append(item)
    assert end is not None
    return chunks, end


async def drain_structured[T: BaseModel](
    stream: AsyncGenerator[str | Restart | Streamed[T]],
) -> tuple[list[str | Restart], Streamed[T]]:
    items: list[str | Restart] = []
    end: Streamed[T] | None = None
    async with aclosing(stream):
        async for item in stream:
            if isinstance(item, Streamed):
                end = item
            else:
                items.append(item)
    assert end is not None
    return items, end


async def collect(stream: AsyncGenerator[str | StreamedCall], seen: list[str]) -> None:
    """Take ``stream``'s chunks into ``seen`` until it ends or fails."""
    async with aclosing(stream):
        async for item in stream:
            assert isinstance(item, str)
            seen.append(item)


def generation(mal: ModelAccessLayer, budget: TurnBudget | None = None, **options: Any) -> Any:
    return mal.send_stream("generation", HELLO, ModelParams(), None, budget=budget, **options)


# -- the stub's chunks ----------------------------------------------------------------------------


async def test_m12_1171_stub_scripts_chunks_with_delays() -> None:
    """FR-MODEL-11, NFR-PERF-9: a scripted stream comes in its chunks, each after its own delay;
    ``complete`` answers the same text whole, and an unscripted answer streams in
    ``stream_chunk_chars`` pieces that join to ``complete``'s text."""
    stub = StubAdapter()
    stub.script_stream("generation", ["The lantern ", ("hums ", 0.05), "on."], delay_s=0.02)
    items: list[object] = []
    stamps: list[float] = []
    started = time.monotonic()
    async with aclosing(stub.complete_stream("generation", HELLO, ModelParams())) as stream:
        async for item in stream:
            items.append(item)
            stamps.append(time.monotonic() - started)
    usage, *chunks, result = items
    assert isinstance(usage, StreamUsage)
    assert usage.tokens_in is not None
    assert chunks == ["The lantern ", "hums ", "on."]
    assert isinstance(result, ModelResult)
    assert result.text == "The lantern hums on."
    assert stamps[1] >= 0.02
    assert stamps[2] - stamps[1] >= 0.05
    assert stamps[3] - stamps[2] >= 0.02
    assert stub.calls[-1].streamed

    stub.script_stream("generation", ["The lantern ", "hums on."])
    whole = await stub.complete("generation", HELLO, ModelParams())
    assert whole.text == "The lantern hums on."
    assert not stub.calls[-1].streamed

    expected = await stub.complete("generation", HELLO, ModelParams())
    stub.stream_chunk_chars = 7
    streamed = [
        item
        async for item in stub.complete_stream("generation", HELLO, ModelParams())
        if isinstance(item, str)
    ]
    assert "".join(streamed) == expected.text
    assert all(len(c) <= 7 for c in streamed)
    assert len(streamed) > 1
    with pytest.raises(ValueError, match="at least one chunk"):
        stub.script_stream("generation", [])


# -- send_stream ----------------------------------------------------------------------------------


async def test_m12_1171_chunks_assemble_as_send() -> None:
    """NFR-PERF-9, FR-MODEL-12: the chunks join to the result ``send`` returns for the same
    answer, field for field; each call debits once and is recorded once, as ``send`` records."""
    mal = models()
    mal.stub.script_stream("generation", ["The lantern ", "hums ", "beside the canal."])
    mal.stub.script("generation", ["The lantern hums beside the canal."])
    streamed_budget, whole_budget = TurnBudget(), TurnBudget()
    with recording() as streamed_log:
        chunks, end = await drain(generation(mal, streamed_budget))
    with recording() as whole_log:
        whole = await mal.send("generation", HELLO, ModelParams(), None, budget=whole_budget)
    assert chunks == ["The lantern ", "hums ", "beside the canal."]
    assert "".join(chunks) == end.result.text
    assert end.stream == "used"
    assert end.result == whole
    assert streamed_budget.used == whole_budget.used == 1
    (streamed_call,) = streamed_log.calls
    (whole_call,) = whole_log.calls
    assert streamed_call.model_dump(exclude={"latency_ms"}) == whole_call.model_dump(
        exclude={"latency_ms"}
    )
    assert streamed_call.outcome == "ok"
    assert streamed_call.tokens_out == len(whole.text) // 4


async def test_m12_1171_usage_recorded_once() -> None:
    """FR-MODEL-12: a streamed call adds one ``ok`` call and its tokens to the metrics once,
    whatever the number of chunks (the stub reports usage before the first chunk and again at
    the end)."""
    mal = models()
    mal.stub.stream_chunk_chars = 3
    before = sample(CALLS, purpose="generation", model="stub", outcome="ok")
    tokens = sample("epistrel_model_tokens_total", purpose="generation", kind="output")
    with recording() as log:
        chunks, end = await drain(generation(mal))
    assert len(chunks) > 3
    assert sample(CALLS, purpose="generation", model="stub", outcome="ok") == before + 1
    after = sample("epistrel_model_tokens_total", purpose="generation", kind="output")
    assert after == tokens + (end.result.tokens_out or 0)
    assert [c.outcome for c in log.calls] == ["ok"]


async def test_m12_1171_nul_removed_from_chunks() -> None:
    """NFR-PERF-9, FR-MODEL-11 (#275 under streaming): the NULs ``send`` removes from the
    text are removed from each chunk too, so the chunks still join to the result's text."""
    mal = models()
    mal.stub.script_stream("generation", ["The lan\x00tern ", "\x00", "hums."])
    chunks, end = await drain(generation(mal))
    assert chunks == ["The lantern ", "hums."]
    assert end.result.text == "The lantern hums."


async def test_m12_1171_stream_refusal_falls_back_and_is_remembered() -> None:
    """FR-MODEL-6, NFR-PERF-9: an endpoint answering ``stream`` with a 400 naming it is sent the
    call whole: one chunk, ``fallback``, the refusal recorded as a probe and the call once, one
    debit. The next call goes whole at once (``StreamMemo``); a moved ``config_revision``
    forgets it."""
    mal = models()
    mal.stub.refuse_streaming("generation")
    mal.stub.script("generation", [LINE, LINE])
    budget = TurnBudget()
    with recording() as log:
        chunks, end = await drain(generation(mal, budget))
    assert (chunks, end.stream, end.result.text) == ([LINE], "fallback", LINE)
    assert [(c.streamed) for c in mal.stub.calls] == [True, False]
    assert [(c.outcome, c.probe) for c in log.calls] == [("http_error", True), ("ok", False)]
    assert budget.used == 1  # the probe decided nothing: the same debit paid for the call
    assert await mal.stream_mode("generation") == "fallback"

    with recording() as log:
        chunks, end = await drain(generation(mal, budget))
    assert (chunks, end.stream) == ([LINE], "fallback")
    assert [c.streamed for c in mal.stub.calls] == [True, False, False]  # not asked again
    assert [c.outcome for c in log.calls] == ["ok"]

    memo = StreamMemo()
    memo.reject(("http://x/v1", "m"), revision=3)
    assert not memo.supported(("http://x/v1", "m"), 3)
    assert memo.supported(("http://x/v1", "m"), 4)  # a configuration write forgets it
    assert memo.supported(("http://x/v1", "m"), 3)
    mal.bind(None)
    assert await mal.stream_mode("generation") == "used"


def _bad_request(message: str) -> openai.BadRequestError:
    request = httpx2.Request("POST", "http://stub.invalid/v1/chat/completions")
    return openai.BadRequestError(
        message,
        response=httpx2.Response(400, request=request),
        body={"error": {"message": message}},
    )


@pytest.mark.parametrize(
    ("message", "refused"),
    [
        ("stream is not supported", True),
        ("Streaming is unavailable for this model", True),
        ("Unknown parameter: stream_options", True),
        ("upstream provider error", False),
        ("max_tokens is too large", False),
    ],
)
def test_m12_1171_rejects_stream_names_the_word(message: str, refused: bool) -> None:
    """FR-MODEL-6: only a 400 naming ``stream`` as a word is a refusal of streaming."""
    assert rejects_stream(_bad_request(message)) is refused


async def test_m12_1171_other_400_is_not_a_stream_fallback() -> None:
    """FR-MODEL-6 (complement): a 400 about ``response_format`` in a streamed call is
    ``send``'s ``ResponseFormatRejected``, recorded as the probe it is; nothing is remembered
    about streaming."""
    mal = models()
    mal.stub.fault("guardrail_check", "response_format_400")
    with recording() as log, pytest.raises(ResponseFormatRejected):
        await drain(
            mal.send_stream(
                "guardrail_check", CHECK_MESSAGES, None, GuardrailVerdict, format_probe=True
            )
        )
    assert [(c.outcome, c.probe) for c in log.calls] == [("http_error", True)]
    assert await mal.stream_mode("guardrail_check") == "used"


class _WholeOnly:
    """An adapter with no ``complete_stream`` (the eval harness's routed adapter is one)."""

    name = "whole"

    def __init__(self) -> None:
        self.stub = StubAdapter()

    async def complete(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[BaseModel] | None = None,
    ) -> ModelResult:
        return await self.stub.complete(purpose, messages, params, response_schema)

    async def probe(self, purpose: str) -> ProbeResult:
        return await self.stub.probe(purpose)

    async def aclose(self) -> None:
        return None


async def test_m12_1171_an_adapter_that_cannot_stream() -> None:
    """FR-MODEL-11: the protocol tells a streaming adapter from one that is not; the call is
    sent whole (``unsupported``), its text one chunk."""
    adapter = _WholeOnly()
    mal = ModelAccessLayer(auth_settings(DUMMY_DSN, model_adapter="stub"), adapter=adapter)
    assert isinstance(StubAdapter(), StreamingAdapter)
    assert not isinstance(adapter, StreamingAdapter)
    assert await mal.stream_mode("generation") == "unsupported"
    adapter.stub.script("generation", [LINE])
    chunks, end = await drain(generation(mal))
    assert (chunks, end.stream, end.result.text) == ([LINE], "unsupported", LINE)


# -- cancellation and the deadline ----------------------------------------------------------------


async def test_m12_1171_a_consumer_that_stops_early_is_recorded_once() -> None:
    """FR-MODEL-12, NFR-REL-3: closing the stream after two chunks ends the stub's stream, and
    the call is recorded once as ``cancelled`` with the usage it reported. Complement: one
    debit, no refund, nothing kept by a recording hold, and no second record when the stream
    is closed again."""
    mal = models()
    mal.stub.script_stream("generation", ["one ", "two ", "three ", "four"], delay_s=0.01)
    budget = TurnBudget()
    held = HeldCalls()
    before = sample(CALLS, purpose="generation", model="stub", outcome="cancelled")
    seen: list[str] = []
    with recording() as log, holding(held):
        stream = generation(mal, budget)
        async with aclosing(stream):
            async for item in stream:
                assert isinstance(item, str)
                seen.append(item)
                if len(seen) == 2:
                    break
        await stream.aclose()
    assert seen == ["one ", "two "]
    (call,) = log.calls
    assert call.outcome == "cancelled"
    assert call.tokens_in == sum(len(m.content) for m in HELLO) // 4
    assert budget.used == 1
    assert held.document() == []
    assert sample(CALLS, purpose="generation", model="stub", outcome="cancelled") == before + 1


async def test_m12_1171_a_cancelled_task_is_recorded_once() -> None:
    """NFR-REL-3: a task cancelled between chunks records its call once, as ``cancelled``."""
    mal = models()
    mal.stub.script_stream("generation", ["one ", ("two", 5.0)])
    budget = TurnBudget()
    first = asyncio.Event()

    async def consume() -> None:
        async with aclosing(generation(mal, budget)) as stream:
            async for _ in stream:
                first.set()

    with recording() as log:
        task = asyncio.create_task(consume())
        await asyncio.wait_for(first.wait(), 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert [c.outcome for c in log.calls] == ["cancelled"]
    assert budget.used == 1


async def test_m12_1171_the_deadline_cuts_a_slow_stream() -> None:
    """FR-MODEL-6, NFR-PERF-9: the turn's deadline bounds the whole stream, so a chunk that
    comes too late ends it with ``TurnDeadlineExceeded`` after the chunks before it; the call's
    own timeout does the same as ``timeout``. Each is recorded once and debited once."""
    mal = models()
    mal.stub.script_stream("generation", ["one ", "two ", "three ", "four"], delay_s=0.15)
    budget = TurnBudget(deadline_s=0.35)
    seen: list[str] = []
    started = time.monotonic()
    with recording() as log, pytest.raises(TurnDeadlineExceeded):
        await collect(generation(mal, budget), seen)
    assert seen == ["one ", "two "]
    assert time.monotonic() - started < 0.6
    assert [c.outcome for c in log.calls] == ["timeout"]
    assert budget.used == 1

    mal.stub.script_stream("generation", ["one ", ("two", 2.0)])
    with recording() as log, pytest.raises(ModelUnavailable) as caught:
        await drain(mal.send_stream("generation", HELLO, ModelParams(timeout=0.2), None))
    assert caught.value.details["reason"] == "timeout"
    assert not isinstance(caught.value, TurnDeadlineExceeded)
    assert [c.outcome for c in log.calls] == ["timeout"]

    # #1229 item 3: under a turn budget whose deadline is far off, the call's own timeout is
    # still 503 ``timeout``, not the deadline's 504.
    mal.stub.script_stream("generation", ["one ", ("two", 2.0)])
    far = TurnBudget(deadline_s=30.0)
    stream = mal.send_stream("generation", HELLO, ModelParams(timeout=0.2), None, budget=far)
    with recording() as log, pytest.raises(ModelUnavailable) as caught:
        await drain(stream)
    assert caught.value.details["reason"] == "timeout"
    assert not isinstance(caught.value, TurnDeadlineExceeded)
    assert [c.outcome for c in log.calls] == ["timeout"]


async def test_m12_1171_a_cut_stream_is_a_connection_failure() -> None:
    """FR-MODEL-6: a stream that breaks after some chunks raises ``connection`` after them, one
    record; ``complete`` fails the same fault at once."""
    mal = models()
    mal.stub.stream_chunk_chars = 4
    mal.stub.script("generation", [LINE])
    mal.stub.fault("generation", "stream_cut")
    seen: list[str] = []
    with recording() as log, pytest.raises(ModelUnavailable) as caught:
        await collect(generation(mal), seen)
    assert caught.value.details["reason"] == "connection"
    assert seen
    assert "".join(seen) == LINE[: len(seen) * 4]
    assert [c.outcome for c in log.calls] == ["http_error"]


# -- held calls -----------------------------------------------------------------------------------


async def test_m12_1171_a_held_answer_is_replayed_as_chunks() -> None:
    """FR-MODEL-11 (#718 under streaming): a held play keeps a streamed answer; replaying it
    yields the kept text in ``REPLAY_CHUNK_CHARS`` chunks with no model call, recorded once."""
    mal = models()
    long = " ".join([LINE] * 3)
    mal.stub.script_stream("generation", [long[:50], long[50:]])
    recorded = HeldCalls()
    with holding(recorded):
        _, kept = await drain(generation(mal))
    document = recorded.document()
    assert len(document) == 1
    calls = len(mal.stub.calls)
    replay = HeldCalls(document)
    with recording() as log, holding(replay):
        chunks, end = await drain(generation(mal))
    assert len(mal.stub.calls) == calls  # nothing sent
    assert replay.replayed == 1
    assert replay.live == 0
    assert chunks == [
        long[i : i + REPLAY_CHUNK_CHARS] for i in range(0, len(long), REPLAY_CHUNK_CHARS)
    ]
    assert end.result == kept.result
    assert end.stream == "used"
    assert [c.outcome for c in log.calls] == ["ok"]


# -- structured_stream ----------------------------------------------------------------------------


async def _structured(mal: ModelAccessLayer, budget: TurnBudget) -> GuardrailVerdict | Uncertain:
    return await structured_messages(
        mal, "guardrail_check", GuardrailVerdict, CHECK_MESSAGES, budget=budget
    )


def _stream(
    mal: ModelAccessLayer, budget: TurnBudget
) -> AsyncGenerator[str | Restart | Streamed[GuardrailVerdict]]:
    return structured_stream(
        mal, "guardrail_check", GuardrailVerdict, CHECK_MESSAGES, budget=budget
    )


async def test_m12_1171_structured_stream_matches_structured_messages() -> None:
    """NFR-PERF-9, FR-MODEL-7: a streamed json_schema reply's chunks join to its text, and its
    result is the one ``structured_messages`` returns for the same text, with one call."""
    mal = models()
    mal.stub.script_stream("guardrail_check", [VALID[:9], VALID[9:20], VALID[20:]])
    mal.stub.script("guardrail_check", [VALID])
    streamed_budget, whole_budget = TurnBudget(), TurnBudget()
    items, end = await drain_structured(_stream(mal, streamed_budget))
    expected = await _structured(mal, whole_budget)
    assert items == [VALID[:9], VALID[9:20], VALID[20:]]
    assert end.result == expected == GuardrailVerdict(violation=True, confidence=0.9)
    assert (end.stream, end.attempts) == ("used", 1)
    assert streamed_budget.used == whole_budget.used == 1
    first, second = mal.stub.calls
    assert first.streamed
    assert first.response_schema == "GuardrailVerdict"
    assert first.messages == second.messages
    assert first.params == second.params


async def test_m12_1171_a_retry_is_announced() -> None:
    """FR-MODEL-7: a schema-invalid streamed reply is followed by ``Restart`` and the retry's
    chunks; the result equals ``structured_messages``' for the same two answers. Stopping at the
    ``Restart`` sends no retry (complement: one call, one debit)."""
    mal = models()
    mal.stub.script_stream("guardrail_check", [INVALID[:10], INVALID[10:]])
    mal.stub.script_stream("guardrail_check", [VALID])
    mal.stub.script("guardrail_check", [INVALID, VALID])
    items, end = await drain_structured(_stream(mal, TurnBudget()))
    expected = await _structured(mal, TurnBudget())
    assert items == [INVALID[:10], INVALID[10:], Restart(1, "schema_error"), VALID]
    assert end.result == expected
    assert (end.stream, end.attempts) == ("used", 2)
    assert [c.streamed for c in mal.stub.calls] == [True, True, False, False]

    mal.stub.reset()
    mal.stub.script_stream("guardrail_check", [INVALID])
    budget = TurnBudget()
    async with aclosing(_stream(mal, budget)) as stream:
        async for item in stream:
            if isinstance(item, Restart):
                break
    assert len(mal.stub.calls) == 1
    assert budget.used == 1


def _pvr(mal: ModelAccessLayer) -> None:
    """Put the stub endpoint in parse-validate-retry mode for ``guardrail_check``."""
    mal.response_format.reject((mal.adapter.name, mal.adapter.name), 0)


async def test_m12_1171_parse_validate_retry_streams() -> None:
    """NFR-PERF-9, FR-MODEL-7: a parse-validate-retry call streams too (the render on
    api.anthropic.com is one): no ``response_format``, the schema in the prompt, the reply in
    chunks, ``used``, and the result ``structured_messages`` gives for the same text."""
    mal = models()
    _pvr(mal)
    mal.stub.script_stream("guardrail_check", [VALID[:9], VALID[9:20], VALID[20:]])
    mal.stub.script("guardrail_check", [VALID])
    items, end = await drain_structured(_stream(mal, TurnBudget()))
    expected = await _structured(mal, TurnBudget())
    assert items == [VALID[:9], VALID[9:20], VALID[20:]]
    assert end.result == expected == GuardrailVerdict(violation=True, confidence=0.9)
    assert (end.stream, end.attempts) == ("used", 1)
    streamed, whole = mal.stub.calls
    assert streamed.streamed
    assert streamed.response_schema is None
    assert streamed.messages == whole.messages
    assert any(SCHEMA_INSTRUCTION in m.content for m in streamed.messages)


async def test_m12_1171_a_fenced_reply_settles_whole() -> None:
    """FR-MODEL-7, NFR-PERF-9: a fenced parse-validate-retry reply streams as it comes (the
    fence in the chunks) and settles exactly as ``structured_messages`` settles it."""
    fenced = f"```json\n{VALID}\n```"
    mal = models()
    _pvr(mal)
    mal.stub.script_stream("guardrail_check", [fenced[:5], fenced[5:30], fenced[30:]])
    mal.stub.script("guardrail_check", [fenced])
    items, end = await drain_structured(_stream(mal, TurnBudget()))
    expected = await _structured(mal, TurnBudget())
    assert "".join(i for i in items if isinstance(i, str)) == fenced
    assert not any(isinstance(i, Restart) for i in items)
    assert end.result == expected == GuardrailVerdict(violation=True, confidence=0.9)
    assert (end.stream, end.attempts) == ("used", 1)


async def test_m12_1171_parse_validate_retry_on_an_adapter_that_cannot_stream() -> None:
    """FR-MODEL-11 (complement): parse-validate-retry on an adapter with no
    ``complete_stream`` is sent whole and reported ``unsupported``, its text one chunk; that
    code means the adapter and nothing else."""
    adapter = _WholeOnly()
    mal = ModelAccessLayer(auth_settings(DUMMY_DSN, model_adapter="stub"), adapter=adapter)
    mal.response_format.reject((adapter.name, adapter.name), 0)
    adapter.stub.script("guardrail_check", [VALID])
    items, end = await drain_structured(_stream(mal, TurnBudget()))
    assert items == [VALID]
    assert end.result == GuardrailVerdict(violation=True, confidence=0.9)
    assert end.stream == "unsupported"
    assert adapter.stub.calls[0].response_schema is None


async def test_m12_1171_a_response_format_400_falls_back_and_streams() -> None:
    """FR-MODEL-7: a ``response_format`` 400 on the first streamed attempt falls back to
    parse-validate-retry as ``structured_messages`` does (one debit, the probe refunded), and
    the fallback streams too."""
    mal = models()
    mal.stub.fault("guardrail_check", "response_format_400")
    mal.stub.script("guardrail_check", [VALID])
    budget = TurnBudget()
    with recording() as log:
        _, end = await drain_structured(_stream(mal, budget))
    assert end.result == GuardrailVerdict(violation=True, confidence=0.9)
    assert (end.stream, end.attempts) == ("used", 1)
    assert [(c.streamed, c.response_schema) for c in mal.stub.calls] == [
        (True, "GuardrailVerdict"),
        (True, None),
    ]
    assert [(c.outcome, c.probe) for c in log.calls] == [("http_error", True), ("ok", False)]
    assert budget.used == 1


async def test_m12_1171_structured_stream_falls_back_when_refused() -> None:
    """NFR-PERF-9: a refused stream still gives the structured result, ``fallback``, the text
    as one chunk."""
    mal = models()
    mal.stub.refuse_streaming()
    mal.stub.script("guardrail_check", [VALID])
    items, end = await drain_structured(_stream(mal, TurnBudget()))
    assert items == [VALID]
    assert end.result == GuardrailVerdict(violation=True, confidence=0.9)
    assert end.stream == "fallback"


# -- the OpenAI-compatible adapter over SSE -------------------------------------------------------


def _event(payload: dict[str, Any]) -> bytes:
    return f"data: {json.dumps(payload)}\n\n".encode()


def _chunk(model: str, content: str | None, finish: str | None = None) -> bytes:
    delta: dict[str, Any] = {} if content is None else {"content": content}
    return _event(
        {
            "id": "chatcmpl-stream",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
    )


class _Feed(httpx2.AsyncByteStream):
    """A response body sent event by event; ``closed`` counts its ``aclose``."""

    def __init__(self, server: _SSE, events: list[bytes]) -> None:
        self.server = server
        self.events = events

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for event in self.events:
            if self.server.delay:
                await asyncio.sleep(self.server.delay)
            yield event

    async def aclose(self) -> None:
        self.server.closed += 1


class _SSE:
    """A mock OpenAI-compatible endpoint: a chat completion whole, or as SSE chunks."""

    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.pieces = ["The lantern ", "hums ", "on."]
        self.reject: str | None = None
        self.delay = 0.0
        self.closed = 0

    async def __call__(self, request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content or b"{}")
        self.bodies.append(body)
        if self.reject is not None and body.get("stream"):
            error = {"type": "invalid_request_error", "message": self.reject}
            return httpx2.Response(400, json={"error": error})
        usage = {"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16}
        model = body["model"]
        if not body.get("stream"):
            message = {"role": "assistant", "content": "".join(self.pieces)}
            return httpx2.Response(
                200,
                json={
                    "id": "chatcmpl-stream",
                    "object": "chat.completion",
                    "created": 0,
                    "model": model,
                    "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                    "usage": usage,
                },
            )
        events = [_chunk(model, piece) for piece in self.pieces]
        events.append(_chunk(model, None, "stop"))
        events.append(
            _event(
                {
                    "id": "chatcmpl-stream",
                    "object": "chat.completion.chunk",
                    "created": 0,
                    "model": model,
                    "choices": [],
                    "usage": usage,
                }
            )
        )
        events.append(b"data: [DONE]\n\n")
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, stream=_Feed(self, events)
        )


@pytest.fixture
def sse(monkeypatch: pytest.MonkeyPatch) -> _SSE:
    found = _SSE()
    real = openai.AsyncOpenAI

    def client(**kwargs: Any) -> openai.AsyncOpenAI:
        transport = httpx2.MockTransport(found)
        return real(**kwargs, http_client=httpx2.AsyncClient(transport=transport))

    monkeypatch.setattr(openai, "AsyncOpenAI", client)
    return found


def _openai_layer() -> tuple[ModelAccessLayer, OpenAICompatibleAdapter]:
    adapter = fixed(configured("http://endpoint.invalid/v1", "some-model", "sk-test"))
    mal = ModelAccessLayer(auth_settings(DUMMY_DSN, model_adapter="stub"), adapter=adapter)
    return mal, adapter


async def test_m12_1171_openai_adapter_streams(sse: _SSE) -> None:
    """NFR-PERF-9, FR-MODEL-12: the request carries ``stream: true`` and
    ``stream_options.include_usage`` and is otherwise the whole call's body; the deltas come in
    order, and the assembled result has the whole call's text, usage and finish reason."""
    mal, adapter = _openai_layer()
    try:
        with recording() as log:
            chunks, end = await drain(generation(mal))
        whole = await mal.send("generation", HELLO, ModelParams(), None)
    finally:
        await mal.aclose()
    assert chunks == sse.pieces
    streamed_body, whole_body = sse.bodies
    assert streamed_body["stream"] is True
    assert streamed_body["stream_options"] == STREAM_OPTIONS == {"include_usage": True}
    assert {k: v for k, v in streamed_body.items() if k not in ("stream", "stream_options")} == {
        k: v for k, v in whole_body.items() if k != "stream"
    }
    assert whole_body["stream"] is False
    assert end.stream == "used"
    fields = ("text", "finish_reason", "tokens_in", "tokens_out", "request_id", "model")
    assert {f: getattr(end.result, f) for f in fields} == {f: getattr(whole, f) for f in fields}
    assert (end.result.tokens_in, end.result.tokens_out) == (11, 5)
    assert [(c.outcome, c.tokens_out) for c in log.calls] == [("ok", 5)]
    assert sse.closed >= 1
    assert adapter.closed_clients == 0


async def test_m12_1171_openai_refusal_is_not_a_max_tokens_retry(sse: _SSE) -> None:
    """FR-MODEL-6: a 400 naming ``stream`` on a call with ``max_tokens`` is not taken for the
    legacy ``max_tokens`` 400: the call is sent whole once (``fallback``), and the next one goes
    whole at once."""
    sse.reject = "stream: streaming is not supported"
    mal, adapter = _openai_layer()
    try:
        with recording() as log:
            chunks, end = await drain(generation(mal))
            again, later = await drain(generation(mal))
    finally:
        await mal.aclose()
    assert (end.stream, later.stream) == ("fallback", "fallback")
    assert chunks == again == ["".join(sse.pieces)]
    assert [b.get("stream") for b in sse.bodies] == [True, False, False]
    assert all("max_completion_tokens" in b for b in sse.bodies)
    assert not adapter._legacy_max_tokens
    assert [(c.outcome, c.probe) for c in log.calls] == [
        ("http_error", True),
        ("ok", False),
        ("ok", False),
    ]


async def test_m12_1171_openai_early_close_closes_the_stream(sse: _SSE) -> None:
    """NFR-REL-3: a consumer that stops after the first chunk closes the HTTP stream before the
    rest arrives; the call is recorded once, ``cancelled``."""
    sse.delay = 0.2
    mal, _ = _openai_layer()
    started = time.monotonic()
    try:
        with recording() as log:
            async with aclosing(generation(mal)) as stream:
                async for item in stream:
                    assert item == sse.pieces[0]
                    break
    finally:
        await mal.aclose()
    assert sse.closed == 1
    assert time.monotonic() - started < 0.2 * (len(sse.pieces) + 2)
    assert [c.outcome for c in log.calls] == ["cancelled"]


class _Sink:
    def __init__(self) -> None:
        self.calls: list[tuple[dict[str, Any], list[Exchange]]] = []

    def record(self, call: dict[str, Any], exchanges: list[Exchange]) -> None:
        self.calls.append((call, exchanges))


@contextmanager
def _traced(sink: _Sink) -> Iterator[None]:
    token = CALL_TRACE.set(sink)
    try:
        yield
    finally:
        CALL_TRACE.reset(token)


async def test_m12_1171_the_trace_holds_the_assembled_reply(sse: _SSE) -> None:
    """NFR-PERF-9, FR-MODEL-12 (#737 under streaming): an eval trace gets one call with the
    streamed request and the assembled reply."""
    mal, _ = _openai_layer()
    sink = _Sink()
    try:
        with _traced(sink):
            _, end = await drain(generation(mal))
    finally:
        await mal.aclose()
    ((call, exchanges),) = sink.calls
    assert call["purpose"] == "generation"
    assert "raised" not in call
    (exchange,) = exchanges
    assert exchange.body["stream"] is True
    assert exchange.response is not None
    assert exchange.response["text"] == end.result.text
    assert exchange.response["streamed"] is True
    assert exchange.response["tokens_out"] == 5
    assert exchange.response["chunks"] == len(sse.pieces) + 2


# -- invariant 3 ----------------------------------------------------------------------------------


async def test_m12_1171_no_chunk_text_in_logs_or_metrics(
    sse: _SSE, caplog: pytest.LogCaptureFixture
) -> None:
    """NFR-SEC-4, NFR-PERF-9 (invariant 3): a streamed call, a refused one, a cancelled one
    and the adapter's own stream log and count no chunk text."""
    caplog.set_level(logging.DEBUG)
    mal = models()
    mal.stub.script_stream("generation", [f"{CANARY} one ", f"{CANARY} two"])
    await drain(generation(mal))
    mal.stub.script_stream("generation", [f"{CANARY} three ", f"{CANARY} four"])
    async with aclosing(generation(mal)) as stream:
        async for _ in stream:
            break
    mal.stub.refuse_streaming()
    mal.stub.script("generation", [f"{CANARY} five"])
    await drain(generation(mal))
    mal.stub.script_stream("guardrail_check", [INVALID.replace("maybe", CANARY)])
    mal.stub.script("guardrail_check", [VALID])
    mal.stub._stream_refused.clear()
    await drain_structured(_stream(mal, TurnBudget()))

    sse.pieces = [f"{CANARY} ", "six"]
    layer, _ = _openai_layer()
    try:
        await drain(generation(layer))
    finally:
        await layer.aclose()
    assert caplog.records, "the calls logged something"
    assert CANARY not in caplog.text
    assert all(CANARY not in str(r.args) for r in caplog.records)
    assert CANARY not in generate_latest(REGISTRY).decode()
    assert any("streamed=true" in r.getMessage() for r in caplog.records)


def test_m12_1171_model_call_shape_is_unchanged() -> None:
    """FR-MODEL-12: a streamed call's record is a ``ModelCall`` like any other (no new field),
    so ``model_calls`` and the turn report keep their shape."""
    assert set(ModelCall.model_fields) == {
        "purpose",
        "model",
        "attempt",
        "outcome",
        "latency_ms",
        "tokens_in",
        "tokens_out",
        "cost",
        "request_id",
        "finish_reason",
        "stage",
        "probe",
    }
    assert access_module.REPLAY_CHUNK_CHARS == REPLAY_CHUNK_CHARS
