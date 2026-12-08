"""#1171 (#1158 S1; NFR-PERF-9, FR-MODEL-1, FR-MODEL-11, FR-MODEL-12): streamed calls through
an Engine's Model Access Layer bound to a database, on the stub.

- ``test_m12_1171_refusal_is_remembered_per_endpoint_and_model``: a purpose whose configured
  model refuses ``stream`` is sent whole (``fallback``) and remembered for that model only;
  another purpose on another model still streams, and a configuration write (the
  ``config_revision`` moves) forgets the refusal. Each call is recorded under the configured
  model.
- ``test_m12_1171_render_streams_as_it_settles``: a render under its real response schema
  (``render_schema``) streams in chunks of any size whose result is the one
  ``structured_messages`` gives for the same reply, with one call and one debit each.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

from contextlib import aclosing

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.engine import Engine
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.models import config as model_config
from epistrel.orchestrator.models.adapter import Message, ModelParams, StreamedCall
from epistrel.orchestrator.models.metrics import recording
from epistrel.orchestrator.models.structured import (
    Restart,
    Streamed,
    structured_messages,
    structured_stream,
)
from epistrel.orchestrator.structured.render import RenderedBeats, render_schema
from tests.auth_support import auth_settings
from tests.model_support import config_key, restored_model_config

pytestmark = pytest.mark.integration

HELLO = (
    Message(role="system", content="Speak as the ferryman."),
    Message(role="user", content="Is the ferry late tonight?"),
)
CAST = {"c1": "Jasper Vale", "c2": "Flynn Ross"}


async def _drain(engine: Engine, purpose: str) -> StreamedCall:
    end: StreamedCall | None = None
    chunks: list[str] = []
    stream = engine.models.send_stream(purpose, HELLO, ModelParams(), None)
    async with aclosing(stream):
        async for item in stream:
            if isinstance(item, StreamedCall):
                end = item
            else:
                chunks.append(item)
    assert end is not None
    assert "".join(chunks) == end.result.text
    return end


async def test_m12_1171_refusal_is_remembered_per_endpoint_and_model(
    pg_url: str, engine: AsyncEngine
) -> None:
    """FR-MODEL-1, NFR-PERF-9: see the module docstring."""
    settings = auth_settings(pg_url, model_adapter="stub", config_key=config_key())
    epistrel = Engine(settings, db=engine)
    models = epistrel.models
    stub = models.stub
    async with restored_model_config(engine):
        for purpose, model in (("generation", "stub-a"), ("lite_summary", "stub-b")):
            await model_config.write_config(
                engine, purpose, keybox=models.keybox, principal="p-operator", model=model
            )
        stub.reset()
        stub.refuse_streaming("generation")
        with recording() as log:
            first = await _drain(epistrel, "generation")
            second = await _drain(epistrel, "generation")
            other = await _drain(epistrel, "lite_summary")
        assert (first.stream, second.stream, other.stream) == ("fallback", "fallback", "used")
        assert [(c.purpose, c.streamed) for c in stub.calls] == [
            ("generation", True),
            ("generation", False),
            ("generation", False),
            ("lite_summary", True),
        ]
        assert [(c.model, c.outcome, c.probe) for c in log.calls] == [
            ("stub-a", "http_error", True),
            ("stub-a", "ok", False),
            ("stub-a", "ok", False),
            ("stub-b", "ok", False),
        ]
        assert await models.stream_mode("generation") == "fallback"

        # A configuration write moves the revision: the refusal is asked again.
        _, _, revision = await models.endpoint("generation")
        await model_config.write_config(
            engine,
            "generation",
            keybox=models.keybox,
            principal="p-operator",
            params=ModelParams(temperature=0.5),
        )
        assert (await models.endpoint("generation"))[1:] == ("stub-a", revision + 1)
        assert await models.stream_mode("generation") == "used"
        stub.reset()
        assert (await _drain(epistrel, "generation")).stream == "used"
        assert [c.streamed for c in stub.calls] == [True]


@pytest.mark.parametrize("size", [1, 5, 64, 10_000])
async def test_m12_1171_render_streams_as_it_settles(
    pg_url: str, engine: AsyncEngine, size: int
) -> None:
    """NFR-PERF-9, FR-MODEL-7, FR-MODEL-12: see the module docstring."""
    settings = auth_settings(pg_url, model_adapter="stub", config_key=config_key())
    epistrel = Engine(settings, db=engine)
    models = epistrel.models
    stub = models.stub
    schema = render_schema(
        actor_id="c1", player_id=None, cast_ids=list(CAST), cast_names=CAST, max_beats=6
    )
    stub.reset()
    stub.stream_chunk_chars = size
    streamed_budget, whole_budget = TurnBudget(), TurnBudget()
    chunks: list[str] = []
    end: Streamed[RenderedBeats] | None = None
    stream = structured_stream(models, "generation", schema, HELLO, budget=streamed_budget)
    async with aclosing(stream):
        async for item in stream:
            assert not isinstance(item, Restart)
            if isinstance(item, Streamed):
                end = item
            else:
                chunks.append(item)
    expected = await structured_messages(models, "generation", schema, HELLO, budget=whole_budget)
    assert end is not None
    assert isinstance(end.result, RenderedBeats)
    assert end.result == expected
    assert (end.stream, end.attempts) == ("used", 1)
    assert len(chunks) == -(-len("".join(chunks)) // size)
    streamed_call, whole_call = stub.calls
    assert streamed_call.streamed
    assert not whole_call.streamed
    assert streamed_call.messages == whole_call.messages
    assert streamed_call.response_schema == whole_call.response_schema
    assert streamed_budget.used == whole_budget.used == 1
