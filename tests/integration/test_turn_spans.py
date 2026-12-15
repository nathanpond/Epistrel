"""A structured turn's trace (#1102, FR-OBS-1): a ``turn.stage.<stage>`` span per timed
``StageClock`` stage and a ``turn.primary`` span per primary, ``model_call`` spans nested under
the ones in effect; ids, enums and numbers only (invariant 3)."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.ids import ULID_PATTERN
from epistrel.observability import content, tracing
from epistrel.orchestrator.structured.eval_hooks import STAGES, StageClock
from tests import multi_support as ms
from tests import perception_support as ps
from tests import testimony_support as ts
from tests.auth_support import auth_settings
from tests.respond_support import body, respond, respond_client
from tests.structured_turn_support import beat, structured_story

BEAT_TEXTS = {
    "Bobby": "The lantern hums softly beside the desk drawer.",
    "Jenni": "Somebody left the window open again tonight.",
    "Dana": "I counted the stairs twice on my way up here.",
}
INPUT_TEXT = "What did everyone hear in the study last night?"
SPAN_STRING_FIELDS: dict[str, Callable[[str], bool]] = {
    "stage": STAGES.__contains__,
    "character_id": lambda v: re.fullmatch(ULID_PATTERN, v) is not None,
}
"""#1236 item 5: the span attribute leaves outside ``content.KNOWN_FIELDS`` that a turn sets as
strings, vetted here, each with the shape its values must have (a stage enum, a ULID); the
filter would cut them to ``MAX_UNKNOWN_CHARS``, which no such value reaches."""


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    previous = tracing.install(tracing.provider_for(exporter, processor=SimpleSpanProcessor))
    try:
        yield exporter
    finally:
        tracing.install(previous)


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def _ancestors(span: ReadableSpan, by_id: dict[int, ReadableSpan]) -> list[ReadableSpan]:
    found: list[ReadableSpan] = []
    parent = span.parent
    while parent is not None and parent.span_id in by_id:
        found.append(by_id[parent.span_id])
        parent = found[-1].parent
    return found


def _attrs(span: ReadableSpan) -> dict[str, Any]:
    return dict(span.attributes or {})


def _parent_id(span: ReadableSpan) -> int | None:
    return None if span.parent is None else span.parent.span_id


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list | tuple):
        for item in value:
            yield from _strings(item)


async def _play_three(
    stub_settings: Settings, engine: AsyncEngine, spans: InMemorySpanExporter
) -> tuple[list[str], list[ReadableSpan]]:
    """A stub three-primary turn (Bobby, Jenni, Dana answer Cal in the study): the primaries'
    order and every span it exported."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await structured_story(client, "Cal", "Bobby", "Jenni", "Dana")
        await ts.enable_testimony(engine, story, "defaulted", level="co_location")
        await ms.per_character(engine, story)
        study = await ps.place_entity(engine, story, "study")
        for name in ("Cal", "Bobby", "Jenni", "Dana"):
            await ps.put(engine, story, ids[name], study)
        stub.reset()
        for name, said in BEAT_TEXTS.items():
            ms.renders_for(stub, name, ms.render(beat("say", said, intent="sincere")))
        spans.clear()
        order = [ids["Bobby"], ids["Jenni"], ids["Dana"]]
        played = await respond(
            client, story, body(ids["Cal"], INPUT_TEXT, render_character_ids=order)
        )
        assert played.status_code == 200, played.text
        assert played.json()["order"] == order
    tracing.flush()
    return order, list(spans.get_finished_spans())


@pytest.mark.integration
async def test_three_primaries_trace(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    spans: InMemorySpanExporter,
) -> None:
    """A stub three-primary turn exports three ``turn.primary`` spans (indexes 0..2, each
    primary's id), each the parent of a ``turn.stage.render`` span and an ancestor of
    ``model_call`` spans; every stage span carries ``epistrel.stage`` naming a ``StageClock``
    stage. Complement (invariant 3): no beat text and not the player's input reaches any exported
    span's name or attributes."""
    order, exported = await _play_three(stub_settings, engine, spans)
    by_id = {s.context.span_id: s for s in exported}
    primaries = sorted(
        (s for s in exported if s.name == tracing.TURN_PRIMARY),
        key=lambda s: int(_attrs(s)["epistrel.primary_index"]),
    )
    assert [
        (_attrs(s)["epistrel.primary_index"], _attrs(s)["epistrel.character_id"]) for s in primaries
    ] == [(0, order[0]), (1, order[1]), (2, order[2])]
    assert len({s.context.trace_id for s in primaries}) == 1
    for primary in primaries:
        under = [s for s in exported if primary in _ancestors(s, by_id)]
        renders = [
            s
            for s in under
            if s.name == "turn.stage.render" and _parent_id(s) == primary.context.span_id
        ]
        assert renders, primary.attributes
        calls = [s for s in under if s.name == "model_call"]
        assert any(_attrs(s)["epistrel.purpose"] == "generation" for s in calls)
        # The render's generation call nests under the render stage, inside the primary.
        assert any(
            renders[0] in _ancestors(s, by_id)
            for s in calls
            if _attrs(s)["epistrel.purpose"] == "generation"
        )
    stage_spans = [s for s in exported if s.name.startswith(tracing.TURN_STAGE)]
    assert {s.name.removeprefix(tracing.TURN_STAGE) for s in stage_spans} >= {
        "plan",
        "render",
        "detection",
        "verify",
        "commit",
    }
    for s in stage_spans:
        assert s.attributes == {"epistrel.stage": s.name.removeprefix(tracing.TURN_STAGE)}
        assert s.attributes["epistrel.stage"] in STAGES
    # Invariant 3: no story text in any exported span.
    texts = [*BEAT_TEXTS.values(), INPUT_TEXT]
    dumped = json.dumps([json.loads(s.to_json()) for s in exported])
    for text in texts:
        assert text not in dumped
        for s in exported:
            values = [v for a in (s.attributes or {}).values() for v in _strings(a)]
            assert not any(text in v for v in values), s.name


@pytest.mark.integration
async def test_every_string_span_attribute_is_vetted(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    spans: InMemorySpanExporter,
) -> None:
    """#1236 item 5: the content filter cuts an unvetted string to ``MAX_UNKNOWN_CHARS``
    rather than dropping it (``test_stage_span_drops_planted_beat_text``), so a string attribute
    the engine sets outside ``KNOWN_FIELDS`` could still carry a fragment of story text. Every
    string attribute a played turn exports is named here: its leaf is in ``KNOWN_FIELDS`` or in
    ``SPAN_STRING_FIELDS`` (ids and enums this test vets, each within the cut, so the cut never
    hides part of one). A new string attribute fails here until it is vetted. Complement: the
    turn did export attributes of both kinds."""
    _, exported = await _play_three(stub_settings, engine, spans)
    found: dict[str, set[str]] = {}
    for s in exported:
        for name, value in (s.attributes or {}).items():
            if any(True for _ in _strings(value)):
                found.setdefault(name, set()).add(s.name)
    leaves = {name.rsplit(".", 1)[-1] for name in found}
    unvetted = {
        name: sorted(where)
        for name, where in found.items()
        if name.rsplit(".", 1)[-1] not in content.KNOWN_FIELDS | SPAN_STRING_FIELDS.keys()
    }
    assert unvetted == {}, "string span attributes outside KNOWN_FIELDS and SPAN_STRING_FIELDS"
    assert leaves & content.KNOWN_FIELDS
    assert leaves >= SPAN_STRING_FIELDS.keys()
    for s in exported:
        for name, value in (s.attributes or {}).items():
            shaped = SPAN_STRING_FIELDS.get(name.rsplit(".", 1)[-1])
            if shaped is None:
                continue
            for v in _strings(value):
                assert shaped(v), (s.name, name, v)
                assert len(v) < content.MAX_UNKNOWN_CHARS, (s.name, name, v)


def test_stage_span_drops_planted_beat_text(spans: InMemorySpanExporter) -> None:
    """A beat's text set on a stage span (as content fields and as an unvetted string) never
    leaves whole: the content filter drops the content fields and cuts the rest; the stage
    attribute stays (complement)."""
    planted = BEAT_TEXTS["Bobby"] + " " + BEAT_TEXTS["Jenni"]
    clock = StageClock()
    clock.begin("render")
    current = trace.get_current_span()
    current.set_attribute("epistrel.text", planted)
    current.set_attribute("epistrel.say", planted)
    current.set_attribute("epistrel.beat_text", planted)
    current.set_attribute("epistrel.note", planted)
    clock.add("render", 0.01)
    (exported,) = spans.get_finished_spans()
    assert exported.name == "turn.stage.render"
    assert dict(exported.attributes or {}) == {
        "epistrel.stage": "render",
        "epistrel.note": planted[:64],
    }
    assert planted not in exported.to_json()
    assert clock.ms()["render"] == 10


def test_stage_spans_nest_and_close(spans: InMemorySpanExporter) -> None:
    """Spans follow the clock: a stage begun inside another nests under it; booking the outer
    stage closes an inner one left open; a reset ends a span an aborted attempt left open,
    with status ``ERROR``, and restores nothing (the exception unwound the context)."""
    clock = StageClock()
    with tracing.span("turn") as turn:
        clock.begin("repair")
        clock.begin("detection")
        clock.add("repair", 0.0)
        assert not clock.open
        assert trace.get_current_span() is turn
        clock.begin("commit")
    clock.reset()
    assert not clock.open
    finished = {s.name: s for s in spans.get_finished_spans()}
    assert _parent_id(finished["turn.stage.detection"]) == (
        finished["turn.stage.repair"].context.span_id
    )
    assert _parent_id(finished["turn.stage.repair"]) == finished["turn"].context.span_id
    assert finished["turn.stage.commit"].status.status_code.name == "ERROR"
    with clock.timing("plan"):
        pass
    assert "turn.stage.plan" in {s.name for s in spans.get_finished_spans()}


def test_tracing_off_opens_nothing() -> None:
    """With tracing off a stage opens no span and leaves the context alone: the spans come from
    the no-op path (complement of the on case)."""
    previous = tracing.install(None)
    try:
        before = trace.get_current_span()
        clock = StageClock()
        clock.begin("render")
        assert trace.get_current_span() is before
        ((_, handle),) = clock.open
        assert handle.current is None
        clock.add("render", 0.002)
        assert not clock.open
        assert clock.ms()["render"] == 2
        assert tracing.turn_stage("verify").current is None
    finally:
        tracing.install(previous)
