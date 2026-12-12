"""#1177 (ADR-261; NFR-PERF-9, FR-MULTI-11, FR-VERIFY-13, FR-IMG-6): the streamed first render
with render-level fields, and the whole render's check after a streamed lead.

A render that declares salience (ADR-233: per-beat ``salient`` spans and the render-level
``characters``) or carries illustration hints (the render-level ``illustrate``) streams under
``early_delivery = stream`` like any other: the render-level fields come after the beats, and
only the render's end reads them. A delivered beat takes them there (``stream_reconciled``):
neither is stored on a beat's event, so the delivered lead's stage is what ``lead`` would store,
and the settlement's salience and the turn's illustration points read the beats as ``lead``
would. The whole render's check takes the delivered lead's verification as its early check made
it (``TurnCheck.adopted``) and verifies only the rest, after the lead committed. The stub plays
every turn, its render scripted as #1174's three chunks (the first beat complete two chunks
before the end).

- ``test_m12_1177_declared_salience``: under ``declared`` salience, a render whose first beat is
  the whole render (``whole``) and one with a tail (``tail``) each stream their lead (``mode``
  ``stream``, ``stream`` ``used``, delivered, committed before the render ended); the turn's
  committed beats (their events' payloads) and ``commit.salience`` are ``lead``'s.
- ``test_m12_1177_illustrated``: under ``illustration_mode = auto`` a render marking its first
  beat (the delivered lead) and its last streams its lead and queues the same two points, at
  the same beats with the same reasons, as under ``lead``.
- ``test_m12_1177_tail_contradicts_lead``: the complement of verifying the lead once: Bobby's
  delivered lead pockets the brass key (committed as the first speaker stage while the render
  streams); his tail's sincere "Jenni has the brass key" is still caught (``contradicted``,
  ``functional_key``) and regenerated, the second speaker stage, as under ``lead``.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.epistemic import modeling as char_modeling
from tests import auto_illustration_support as ai
from tests import multi_support as ms
from tests import story_image_generation_support as sg
from tests.auth_support import auth_settings
from tests.fixtures.key_room import key_room
from tests.idempotency_support import KEY
from tests.integration import test_m12_1164_lead as lead_suite
from tests.integration import test_m12_1174_stream as stream_suite
from tests.model_support import config_key
from tests.progressive_support import lead_codes
from tests.respond_support import body, respond, respond_client
from tests.story_support import WRITE, override
from tests.structured_turn_support import beat, claim, turn_report

pytestmark = pytest.mark.integration

STREAM = stream_suite.STREAM
LEAD = stream_suite.LEAD
KNOCKS = "Someone knocks at the door."
WAITS = "A stranger waits outside, Wren."
STREAMED = {"delivered": True, "beats": 1, "stop": "none", "mode": "stream", "stream": "used"}
"""``multi.lead`` (``lead_codes``) of a turn whose one-beat lead streamed and was delivered."""


def _salient(kind: str, text: str, span: str, **fields: Any) -> dict[str, Any]:
    sketch = {"subject": "someone", "relation": "arrives"}
    return {
        "kind": kind,
        "text": text,
        **fields,
        "salient": [{"span": span, "proposition_sketch": sketch}],
    }


RENDERS = {
    "whole": [_salient("say", WAITS, "A stranger waits", intent="sincere")],
    "tail": [
        _salient("do", KNOCKS, "Someone knocks"),
        _salient("say", WAITS, "A stranger waits", intent="sincere"),
    ],
}
"""The renders' beats: the first beat is the whole render, or a tail follows it."""


DECLARED = {
    "commitment": {"salience": "declared"},
    "character_knowledge": {"partitions": True},
    "perception": {"level": "co_location"},
}
"""Declared salience, and per-character partitions (the turn's modeling reads the render's
``characters``: ``core.epistemic.modeling.candidates``)."""


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@pytest.fixture
def image_settings(pg_url: str, tmp_path: Path) -> Settings:
    return auth_settings(
        pg_url, model_adapter="stub", config_key=config_key(), media_root=tmp_path / "media"
    )


def _masked(text: str, ids: dict[str, str]) -> str:
    """``text`` with the story's character ids as their names (two stories, one comparison)."""
    for name, id_ in ids.items():
        text = text.replace(id_, f"<{name}>")
    return text


def _unsampled(salience: dict[str, Any]) -> dict[str, Any]:
    """``commit.salience`` but for a shadow sample's keys (a share of turns, drawn from the
    operation id: ``spans``, ``shadow``)."""
    return {k: v for k, v in salience.items() if k not in ("spans", "shadow")}


@pytest.mark.parametrize("shape", list(RENDERS))
async def test_m12_1177_declared_salience(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
) -> None:
    """NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    reply = json.dumps({"beats": RENDERS[shape], "characters": ["the stranger"]})
    salient: list[list[str]] = []
    real = char_modeling.candidates

    def spy(*args: Any, **kwargs: Any) -> Any:
        salient.append(list(kwargs.get("salient", ())))
        return real(*args, **kwargs)

    monkeypatch.setattr(char_modeling, "candidates", spy)
    played: dict[str, dict[str, Any]] = {}
    for values in (STREAM, LEAD):
        salient.clear()
        async with respond_client(stub_settings, engine) as (client, epistrel):
            stub = epistrel.models.stub
            story, ids = await lead_suite._story(client, engine, **values)
            await override(client, story, DECLARED)
            stub.reset()
            stub.script_stream("generation", stream_suite._chunks(reply))
            with stream_suite._render_end(monkeypatch, stub) as seen:
                answer = await respond(client, story, body(ids["Wren"], "Who is it?"))
            assert answer.status_code == 200, answer.text
            report = await turn_report(engine, story)
            op = await lead_suite._turn_op(engine, story)
            events = await lead_suite._events(engine, op.operation_id)
            played[values["early_delivery"]] = {
                "seen": dict(seen),
                "lead": report["multi"]["lead"],
                "events": [(n, t, _masked(p, ids)) for n, t, p in events],
                "salience": _unsampled(report["commit"]["salience"]),
                "salient": list(salient),
            }
    streamed, lead = played["stream"], played["lead"]
    assert lead_codes(streamed["lead"]) == STREAMED
    assert streamed["seen"]["at_lead"] is False  # committed before the render-level fields came
    assert streamed["events"] == lead["events"]
    assert len(streamed["events"]) == len(RENDERS[shape])
    assert streamed["salience"] == lead["salience"]
    assert streamed["salience"]["declared"]["declared"] == len(RENDERS[shape])
    # The render-level ``characters`` reach the turn's modeling as under ``lead``.
    assert streamed["salient"] == lead["salient"] == [["the stranger"]]


async def test_m12_1177_illustrated(
    image_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
) -> None:
    """FR-IMG-6, NFR-PERF-9: see the module docstring."""
    marks = [
        {"beat_index": 1, "reason": "turning_point"},
        {"beat_index": 0, "reason": "first_appearance"},
    ]
    reply = ai.marked_render([beat("do", KNOCKS), beat("say", WAITS, intent="sincere")], marks)
    found: dict[str, Any] = {}
    for values in (STREAM, LEAD):
        async with sg.generation_app(image_settings, engine) as app:
            story, ids = await lead_suite._story(app.client, engine, **values)
            await app.configure()
            await ai.set_auto(app.client, story, cap=2)
            app.stub.reset()
            app.stub.script_stream("generation", stream_suite._chunks(reply))
            answer = await respond(app.client, story, body(ids["Wren"], "Who is it?"))
            assert answer.status_code == 200, answer.text
            report = await turn_report(engine, story)
            jobs = await ai.auto_jobs(engine, story)
            found[values["early_delivery"]] = {
                "lead": report["multi"]["lead"],
                "positions": [p["position"]["beat"] for p in answer.json()["pending_images"]],
                "reasons": [j["origin"]["auto"]["reason"] for j in jobs],
            }
    assert lead_codes(found["stream"]["lead"]) == STREAMED
    assert found["stream"]["positions"] == found["lead"]["positions"] == [2, 3]
    assert found["stream"]["reasons"] == found["lead"]["reasons"]
    assert sorted(found["stream"]["reasons"]) == ["first_appearance", "turning_point"]


POCKETS = "Bobby slips the brass key into his pocket."
GLANCES = "Bobby glances at the desk drawer."
DENIES = "Jenni has the brass key, Cal."
SHRUGS = "I have no idea where it went, Cal."


async def test_m12_1177_tail_contradicts_lead(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-VERIFY-13, FR-REPAIR-5, FR-MULTI-11: see the module docstring."""
    reply = ms.render(
        beat("do", POCKETS, propositions=[claim("Bobby", "holds", "the brass key")]),
        beat("do", GLANCES),
        beat(
            "say", DENIES, intent="sincere", propositions=[claim("Jenni", "holds", "the brass key")]
        ),
    )
    played: dict[str, dict[str, Any]] = {}
    for values in (STREAM, LEAD):
        async with respond_client(stub_settings, engine) as (client, epistrel):
            stub = epistrel.models.stub
            room = await key_room(client, engine)
            await lead_suite._patch_ok(client, room.story_id, values)
            stub.reset()
            stub.script_stream("generation", stream_suite._chunks(reply))
            stub.script("regeneration", [json.dumps({"text": SHRUGS, "propositions": []})])
            with stream_suite._render_end(monkeypatch, stub) as seen:
                answer = await client.post(
                    f"/stories/{room.story_id}/respond",
                    json=body(room.cal, "Where is the key?", render_character_ids=[room.bobby]),
                    headers={**WRITE, KEY: "k-1"},
                )
            assert answer.status_code == 200, answer.text
            op = await lead_suite._turn_op(engine, room.story_id)
            history = await lead_suite._history(client, room.story_id, op.narrative_turn)
            report = await turn_report(engine, room.story_id)
            played[values["early_delivery"]] = {
                "seen": dict(seen),
                "lead": report["multi"]["lead"],
                "stages": [s.get("continues") for s in lead_suite._speakers(op)],
                "texts": lead_suite._texts(history),
                "verdicts": [(v["kind"], v["rule"]) for v in report["verify"]["verdicts"]],
            }
    streamed, lead = played["stream"], played["lead"]
    assert lead_codes(streamed["lead"]) == STREAMED
    assert streamed["seen"]["at_lead"] is False  # the key was Bobby's before the tail was read
    assert streamed["stages"] == [None, True]
    assert ("contradicted", "functional_key") in streamed["verdicts"]
    assert streamed["verdicts"] == lead["verdicts"]
    for texts in (streamed["texts"], lead["texts"]):
        assert POCKETS in texts
        assert SHRUGS in texts
        assert DENIES not in texts
