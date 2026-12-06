"""#1115 (ADR-236, ADR-242; FR-RESP-1,12,13, FR-EXT-16, FR-CONC-5, NFR-PERF-9): the delivery
API of a progressive turn.

- ``test_m12_1115_stream``: ``POST …/respond`` with ``Prefer: respond-async`` on a progressive
  story answers 202 ``{operation_id}`` at once; ``GET /operations/{id}/stream`` (an httpx
  streaming client) sends three ``speaker_delivered`` events, one per primary in order, each
  with its beats, its ``message_part`` and its stage's revision, then one ``turn_settled`` with
  the turn report's ``degradation``, ``model_calls``, ``budget`` and ``elapsed_ms``. The
  turn report, the histogram ``epistrel_turn_first_delivery_seconds`` and the turn's span carry
  ``time_to_first_delivery_ms`` (NFR-PERF-9). Complement: ``respond`` without the header
  answers 200 with the finished turn as before, and its stream (a ``whole``-shaped read of a
  progressive turn opened after it ended) replays every part and closes; a ``whole`` turn's
  stream sends only ``turn_settled`` and its report carries its time to first delivery too.
- ``test_m12_1115_reconnect``: while the turn is held after its first stage, the stream has
  already delivered the first speaker (live, before the turn ends); a reconnect with
  ``Last-Event-ID: 1`` sends the later stages and the ending only; a stream opened after the
  turn ended replays everything and closes; ``Last-Event-ID`` at the ending sends nothing.
- ``test_m12_1115_long_poll``: ``GET /operations/{id}`` of a progressive turn carries
  ``delivered[]``; with ``?wait=`` it answers once the next part commits; on a finished turn
  it answers at once; ``wait`` outside 1..30 is 422.
- ``test_m12_1115_whisper_hidden`` (FR-RESP-13, complement): Jenni whispers to Dot. The stream
  for the turn's own viewpoint (Cal) carries the whisper as its envelope and never its words;
  Dot's and an omniscient stream carry the words; the long poll for Cal carries no words.
- ``test_m12_1153_omniscient_needs_asking`` (#1153, ADR-244; FR-RESP-12: omniscient output
  is never a default): Bobby thinks before he acts in an omniscient progressive turn. Its
  stream read with no viewpoint (live, while the turn plays) sends only the ending, id 5, and
  no ``think`` text; ``GET /operations/{id}`` and its long poll with no viewpoint carry
  ``delivered: []``. Complement: with ``?viewpoint=omniscient`` the stream sends ids 1, 2, 3
  and 5 with the thought, a reconnect holding id 1 sends 2, 3 and 5, and the long poll carries
  the thought. A character turn read with no viewpoint is unchanged: every part, for the
  turn's own viewpoint, without the thought.
- ``test_m12_1115_refusals``: an unknown operation is 404, a viewpoint outside the cast 422, a
  malformed ``Last-Event-ID`` 422, and the stream without the service credential 401.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import REGISTRY
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core import delivery
from epistrel.core.events.operation import Operation
from epistrel.observability import tracing
from tests import multi_support as ms
from tests import perception_support as ps
from tests.auth_support import auth_settings
from tests.event_support import rows
from tests.idempotency_support import KEY
from tests.respond_support import body, respond, respond_client
from tests.story_support import READ, WRITE
from tests.structured_turn_support import beat, structured_story, turn_report

pytestmark = pytest.mark.integration

BOBBY = "Bobby taps the brass key against the desk."
JENNI = "Jenni says the lamp has been on all night."
DOT = "Dot says hello to everyone."
WORDS = "Meet me at the pier at dawn."
THOUGHT = "Bobby wonders whether the key still fits the cellar door."
SPEAKER = "speaker"
ASYNC = {"Prefer": "respond-async"}
SETTLED = {"degradation", "model_calls", "budget", "elapsed_ms", "time_to_first_delivery_ms"}
FIRST_DELIVERY = "epistrel_turn_first_delivery_seconds_count"


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    previous = tracing.install(tracing.provider_for(exporter, processor=SimpleSpanProcessor))
    try:
        yield exporter
    finally:
        tracing.install(previous)


async def _room(
    client: Any, engine: AsyncEngine, *, perception: str | None = None, **story: Any
) -> tuple[str, dict[str, str]]:
    """Cal (the player), Bobby, Jenni and Dot in the study, per-character renders, with the
    story settings ``story`` (``delivery`` progressive unless given)."""
    story_id, ids = await structured_story(client, "Cal", "Bobby", "Jenni", "Dot")
    await ms.per_character(engine, story_id)
    if perception is not None:
        await ps.perceive(engine, story_id, perception)
    study = await ps.place_entity(engine, story_id, "study")
    for name in ("Cal", "Bobby", "Jenni", "Dot"):
        await ps.put(engine, story_id, ids[name], study)
    patched = await client.patch(
        f"/stories/{story_id}/settings",
        json={"delivery": "progressive", **story},
        headers=WRITE,
    )
    assert patched.status_code == 200, patched.text
    return story_id, ids


def _script(stub: Any, ids: dict[str, str], *, whisper: bool = False, think: bool = False) -> None:
    stub.reset()
    bobby = [beat("think", THOUGHT)] if think else []
    ms.renders_for(stub, "Bobby", ms.render(*bobby, beat("do", BOBBY)))
    jenni = (
        beat("say", WORDS, intent="sincere", whisper_to=[ids["Dot"]])
        if whisper
        else beat("say", JENNI, intent="sincere")
    )
    ms.renders_for(stub, "Jenni", ms.render(jenni))
    ms.renders_for(stub, "Dot", ms.render(beat("say", DOT, intent="sincere")))


def _three(ids: dict[str, str], say: str = "Who is here?") -> dict[str, Any]:
    return body(ids["Cal"], say, render_character_ids=[ids["Bobby"], ids["Jenni"], ids["Dot"]])


def _parsed(text: str) -> list[dict[str, Any]]:
    """The events of a ``text/event-stream`` body: ``{id, event, data}`` each (comments
    dropped)."""
    found: list[dict[str, Any]] = []
    for block in text.split("\n\n"):
        fields: dict[str, Any] = {}
        for line in block.splitlines():
            if not line or line.startswith(":"):
                continue
            name, _, value = line.partition(": ")
            fields[name] = value
        if fields:
            found.append(
                {
                    "id": int(fields["id"]),
                    "event": fields["event"],
                    "data": json.loads(fields["data"]),
                }
            )
    return found


async def _stream(
    client: Any, operation_id: str, *, headers: dict[str, str] | None = None, **params: Any
) -> list[dict[str, Any]]:
    """The stream's events, read with httpx's streaming client to its end."""
    lines: list[str] = []
    async with client.stream(
        "GET",
        f"/operations/{operation_id}/stream",
        params=params,
        headers={**READ, **(headers or {})},
    ) as response:
        assert response.status_code == 200, await response.aread()
        assert response.headers["content-type"].startswith("text/event-stream")
        async for line in response.aiter_lines():
            lines.append(line)
    return _parsed("\n".join(lines) + "\n\n")


def _speakers(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e["event"] == delivery.SPEAKER_DELIVERED]


def _texts(event: dict[str, Any]) -> list[str]:
    return [b["text"] for b in event["data"]["beats"]]


def _parts(op: Operation) -> list[int]:
    return [int(e["part"]) for e in op._stages if e.get("stage") == SPEAKER]


@contextmanager
def _after_stage(
    monkeypatch: pytest.MonkeyPatch, part: int
) -> Iterator[tuple[asyncio.Event, asyncio.Event]]:
    """Once speaker stage ``part`` (0-based) of a progressive turn has committed, ``reached``
    is set and the turn waits for ``release`` before its next stage; once only."""
    reached, release = asyncio.Event(), asyncio.Event()
    original = Operation.commit

    async def commit(self: Operation, decide: Any = None) -> None:
        await original(self, decide)
        if not reached.is_set() and part in _parts(self):
            reached.set()
            await release.wait()

    monkeypatch.setattr(Operation, "commit", commit)
    yield reached, release


async def _turn_op(engine: AsyncEngine, story: str) -> Any:
    found = await rows(
        engine,
        "SELECT operation_id, stage_log FROM operations WHERE story_id = :s AND kind = 'turn' "
        "AND status <> 'queued' ORDER BY narrative_turn DESC, turn_variant DESC LIMIT 1",
        s=story,
    )
    return found[0]


def _first_deliveries() -> float:
    return REGISTRY.get_sample_value(FIRST_DELIVERY) or 0.0


# -- the stream -----------------------------------------------------------------------------------


async def test_m12_1115_stream(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    spans: InMemorySpanExporter,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script(stub, ids)
        observed = _first_deliveries()
        accepted = await respond(client, story, _three(ids), {**ASYNC, KEY: "s-1"})
        assert accepted.status_code == 202, accepted.text
        operation_id = accepted.json()["operation_id"]
        assert accepted.headers["location"] == f"/operations/{operation_id}"
        events = await _stream(client, operation_id)
        speakers = _speakers(events)
        assert [e["data"]["character_id"] for e in speakers] == [
            ids["Bobby"],
            ids["Jenni"],
            ids["Dot"],
        ]
        assert [_texts(e) for e in speakers] == [[BOBBY], [JENNI], [DOT]]
        assert all(e["data"]["message_part"] for e in speakers)
        revisions = [e["data"]["timeline_revision"] for e in speakers]
        assert revisions == sorted(revisions)
        assert len(set(revisions)) == 3
        assert [e["id"] for e in events] == [1, 2, 3, 5]
        (settled,) = [e for e in events if e["event"] == delivery.TURN_SETTLED]
        assert events[-1] is settled
        assert set(settled["data"]) == SETTLED
        report = await turn_report(engine, story)
        assert settled["data"]["degradation"] == report["degradation"]
        assert settled["data"]["model_calls"] == report["model_calls"]
        assert settled["data"]["budget"] == report["budget"]
        assert settled["data"]["elapsed_ms"] == report["elapsed_ms"]
        # NFR-PERF-9: the report, the histogram and the turn's span.
        first = report["time_to_first_delivery_ms"]
        assert isinstance(first, int)
        assert first >= 0
        assert settled["data"]["time_to_first_delivery_ms"] == first
        assert _first_deliveries() == observed + 1
        await asyncio.wait_for(epistrel.drainer.idle(), 60)  # the queued turn's span ends
        attributed = [
            dict(s.attributes or {})
            for s in spans.get_finished_spans()
            if "epistrel.time_to_first_delivery_ms" in (s.attributes or {})
            and (s.attributes or {}).get("epistrel.operation_id") == operation_id
        ]
        assert [a["epistrel.time_to_first_delivery_ms"] for a in attributed] == [first]

        # Complement: respond without the header answers the finished turn, as before.
        _script(stub, ids)
        answer = await respond(client, story, _three(ids, "Again?"), {KEY: "s-2"})
        assert answer.status_code == 200, answer.text
        finished = answer.json()
        assert "operation_id" not in finished
        assert BOBBY in finished["message"]["text"]
        assert DOT in finished["message"]["text"]
        second = (await _turn_op(engine, story)).operation_id
        replayed = await _stream(client, second)
        assert [e["id"] for e in replayed] == [1, 2, 3, 5]
        assert [_texts(e) for e in _speakers(replayed)] == [[BOBBY], [JENNI], [DOT]]

        # A whole turn's stream: its ending only; its report carries its first delivery.
        whole, whole_ids = await _room(client, engine, delivery="whole")
        _script(stub, whole_ids)
        played = await respond(client, whole, _three(whole_ids), {KEY: "s-3"})
        assert played.status_code == 200, played.text
        whole_op = (await _turn_op(engine, whole)).operation_id
        ended = await _stream(client, whole_op)
        assert [e["event"] for e in ended] == [delivery.TURN_SETTLED]
        assert isinstance((await turn_report(engine, whole))["time_to_first_delivery_ms"], int)
        assert _first_deliveries() == observed + 3


# -- reconnecting -----------------------------------------------------------------------------


async def test_m12_1115_reconnect(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script(stub, ids)
        with _after_stage(monkeypatch, 0) as (reached, release):
            playing = asyncio.create_task(respond(client, story, _three(ids), {KEY: "r-1"}))
            await asyncio.wait_for(reached.wait(), 60)
            operation_id = (await _turn_op(engine, story)).operation_id
            # Live: the first speaker is delivered while the turn still runs.
            live = delivery.stream(engine, operation_id, None)
            first = await asyncio.wait_for(anext(live), 30)
            assert (first.id, first.event) == (1, delivery.SPEAKER_DELIVERED)
            assert isinstance(first.data, delivery.Part)
            assert first.data.character_id == ids["Bobby"]
            await live.aclose()
            # A reconnect holding event 1 gets the rest once they commit.
            resumed = asyncio.create_task(
                _stream(client, operation_id, headers={"Last-Event-ID": "1"})
            )
            await asyncio.sleep(0.3)
            assert not resumed.done()
            release.set()
            answer = await asyncio.wait_for(playing, 60)
            assert answer.status_code == 200, answer.text
            events = await asyncio.wait_for(resumed, 60)
        assert [e["id"] for e in events] == [2, 3, 5]
        assert [_texts(e) for e in _speakers(events)] == [[JENNI], [DOT]]
        assert events[-1]["event"] == delivery.TURN_SETTLED
        # Opened after the turn ended: everything, then it closes.
        everything = await _stream(client, operation_id)
        assert [e["id"] for e in everything] == [1, 2, 3, 5]
        assert await _stream(client, operation_id, headers={"Last-Event-ID": "5"}) == []


# -- the long poll ----------------------------------------------------------------------------


async def test_m12_1115_long_poll(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script(stub, ids)
        with _after_stage(monkeypatch, 0) as (reached, release):
            playing = asyncio.create_task(respond(client, story, _three(ids), {KEY: "l-1"}))
            await asyncio.wait_for(reached.wait(), 60)
            operation_id = (await _turn_op(engine, story)).operation_id
            now = await client.get(f"/operations/{operation_id}", headers=READ)
            assert now.status_code == 200, now.text
            assert [p["character_id"] for p in now.json()["delivered"]] == [ids["Bobby"]]
            polled = asyncio.create_task(
                client.get(f"/operations/{operation_id}", params={"wait": 20}, headers=READ)
            )
            await asyncio.sleep(0.3)
            assert not polled.done()
            release.set()
            answered = await asyncio.wait_for(polled, 30)
            assert (await asyncio.wait_for(playing, 60)).status_code == 200
        assert answered.status_code == 200, answered.text
        delivered = answered.json()["delivered"]
        assert len(delivered) >= 2
        assert [p["character_id"] for p in delivered[:2]] == [ids["Bobby"], ids["Jenni"]]
        assert [b["text"] for b in delivered[1]["beats"]] == [JENNI]
        # A finished turn answers at once, with every part.
        done = await client.get(
            f"/operations/{operation_id}",
            params={"wait": 30, "viewpoint": f"character:{ids['Cal']}"},
            headers=READ,
        )
        assert done.status_code == 200, done.text
        assert [p["character_id"] for p in done.json()["delivered"]] == [
            ids["Bobby"],
            ids["Jenni"],
            ids["Dot"],
        ]
        for wait in (0, 31):
            refused = await client.get(
                f"/operations/{operation_id}", params={"wait": wait}, headers=READ
            )
            assert refused.status_code == 422, refused.text


# -- the viewpoint filter (complement) ------------------------------------------------------------


async def test_m12_1115_whisper_hidden(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine, perception="full")
        _script(stub, ids, whisper=True)
        accepted = await respond(client, story, _three(ids), {**ASYNC, KEY: "w-1"})
        assert accepted.status_code == 202, accepted.text
        operation_id = accepted.json()["operation_id"]

        async def stream_text(**params: Any) -> tuple[list[dict[str, Any]], str]:
            events = await _stream(client, operation_id, **params)
            return events, json.dumps(events)

        cal, cal_text = await stream_text()
        assert WORDS not in cal_text
        jenni = [e for e in _speakers(cal) if e["data"]["character_id"] == ids["Jenni"]]
        assert [_texts(e) for e in jenni] == [["Jenni whispers something to Dot"]]
        assert [b["fidelity"] for b in jenni[0]["data"]["beats"]] == ["envelope"]
        assert WORDS not in jenni[0]["data"]["message_part"]
        assert cal[-1]["event"] == delivery.TURN_SETTLED
        # Complement: the addressee and an omniscient stream carry the words.
        _, dot_text = await stream_text(viewpoint=f"character:{ids['Dot']}")
        assert WORDS in dot_text
        _, omniscient_text = await stream_text(viewpoint="omniscient")
        assert WORDS in omniscient_text
        # The long poll filters the same way.
        polled = await client.get(
            f"/operations/{operation_id}",
            params={"wait": 1, "viewpoint": f"character:{ids['Cal']}"},
            headers=READ,
        )
        assert polled.status_code == 200, polled.text
        assert WORDS not in json.dumps(polled.json()["delivered"])
        assert "Jenni whispers something to Dot" in json.dumps(polled.json()["delivered"])


async def test_m12_1115_history_mid_turn(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-RESP-13 between stages: while a progressive turn holds after Jenni's stage, a history
    read for Cal shows the whisper's envelope and never its words; Dot's read shows the words
    (complement), and so does Cal's never once the turn settles."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine, perception="full")
        _script(stub, ids, whisper=True)

        async def history(name: str) -> str:
            found = await client.get(
                f"/stories/{story}/history",
                params={"viewpoint": f"character:{ids[name]}"},
                headers=READ,
            )
            assert found.status_code == 200, found.text
            return found.text

        with _after_stage(monkeypatch, 1) as (reached, release):
            playing = asyncio.create_task(respond(client, story, _three(ids), {KEY: "h-1"}))
            await asyncio.wait_for(reached.wait(), 60)
            cal, dot = await history("Cal"), await history("Dot")
            release.set()
            assert (await asyncio.wait_for(playing, 60)).status_code == 200
        assert WORDS not in cal
        assert "Jenni whispers something to Dot" in cal
        assert WORDS in dot
        assert WORDS not in await history("Cal")


# -- an omniscient turn's default (#1153) -------------------------------------------------------


async def test_m12_1153_omniscient_needs_asking(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script(stub, ids, think=True)
        omniscient = {**_three(ids), "output_viewpoint": "omniscient"}
        accepted = await respond(client, story, omniscient, {**ASYNC, KEY: "o-1"})
        assert accepted.status_code == 202, accepted.text
        operation_id = accepted.json()["operation_id"]
        operation = f"/operations/{operation_id}"

        # A read naming no viewpoint: the ending only, live and after the turn ended.
        unnamed = await _stream(client, operation_id)
        assert [(e["id"], e["event"]) for e in unnamed] == [(5, delivery.TURN_SETTLED)]
        assert THOUGHT not in json.dumps(unnamed)
        assert await _stream(client, operation_id, headers={"Last-Event-ID": "1"}) == unnamed
        for params in ({}, {"wait": 1}):
            read = await client.get(operation, params=params, headers=READ)
            assert read.status_code == 200, read.text
            assert read.json()["viewpoint"] == "omniscient"
            assert read.json()["delivered"] == []
            assert THOUGHT not in read.text

        # Complement: a read naming omniscient gets every part, the thought included.
        named = await _stream(client, operation_id, viewpoint="omniscient")
        assert [e["id"] for e in named] == [1, 2, 3, 5]
        assert THOUGHT in _texts(_speakers(named)[0])
        resumed = await _stream(
            client, operation_id, viewpoint="omniscient", headers={"Last-Event-ID": "1"}
        )
        assert [e["id"] for e in resumed] == [2, 3, 5]
        assert resumed == named[1:]
        polled = await client.get(
            operation, params={"wait": 1, "viewpoint": "omniscient"}, headers=READ
        )
        assert polled.status_code == 200, polled.text
        assert [p["character_id"] for p in polled.json()["delivered"]] == [
            ids["Bobby"],
            ids["Jenni"],
            ids["Dot"],
        ]
        assert THOUGHT in json.dumps(polled.json()["delivered"])

        # A character turn read naming no viewpoint: its own viewpoint's parts, as before.
        _script(stub, ids, think=True)
        played = await respond(client, story, _three(ids), {KEY: "o-2"})
        assert played.status_code == 200, played.text
        character_op = (await _turn_op(engine, story)).operation_id
        own = await _stream(client, character_op)
        assert [e["id"] for e in own] == [1, 2, 3, 5]
        assert [_texts(e) for e in _speakers(own)] == [[BOBBY], [JENNI], [DOT]]
        assert own == await _stream(client, character_op, viewpoint=f"character:{ids['Cal']}")
        assert THOUGHT not in json.dumps(own)
        read = await client.get(f"/operations/{character_op}", params={"wait": 1}, headers=READ)
        assert read.status_code == 200, read.text
        assert len(read.json()["delivered"]) == 3


# -- refusals ---------------------------------------------------------------------------------


async def test_m12_1115_refusals(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script(stub, ids)
        played = await respond(client, story, _three(ids), {KEY: "x-1"})
        assert played.status_code == 200, played.text
        operation_id = (await _turn_op(engine, story)).operation_id
        path = f"/operations/{operation_id}/stream"
        unknown = await client.get("/operations/01J9Z8Q4N5V6W7X8Y9Z0A1B2C3/stream", headers=READ)
        assert unknown.status_code == 404, unknown.text
        stranger = await client.get(path, params={"viewpoint": "character:nobody"}, headers=READ)
        assert stranger.status_code == 422, stranger.text
        assert stranger.json()["error"]["code"] == "viewpoint_unresolved"
        malformed = await client.get(path, headers={**READ, "Last-Event-ID": "two"})
        assert malformed.status_code == 422, malformed.text
        # Invariant 4: the stream needs the service credential.
        anonymous = await client.get(path)
        assert anonymous.status_code == 401, anonymous.text
        assert (await client.get(path, headers=READ)).status_code == 200
