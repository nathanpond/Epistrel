"""#1176 (ADR-261 decision 3; NFR-PERF-9, FR-MULTI-11, FR-REPAIR-5, FR-EXT-16, FR-EXT-19): failure
handling after a streamed delivery.

Under ``early_delivery = stream`` the first speaker's lead may be committed and delivered while
its render streams. What then goes wrong with the rest of the render is repaired or dropped,
never the delivered part retracted or edited (ADR-242), and the whole render is never regenerated.
The stub plays every turn, its render scripted as chunks, one per beat (``_beat_chunks``); the
``stream_cut`` fault sends half of them, then fails as a connection error. Each test that
delivers early holds the turn at the lead's commit (#1164's ``_after_stage``), reads part 1 from
storage and history there, and checks at the end that it is byte for byte the same in storage,
in history and on the stream's replay (``_part_one_kept``).

- ``test_m12_1176_cut_before_delivery``: a cut before any delivery takes today's path: the turn
  fails (503 ``model_unavailable``) and nothing is committed.
- ``test_m12_1176_cut_after_delivery``: a cut after the lead was delivered keeps the complete
  beats received and the turn continues: they commit as the second stage, and
  ``multi.lead`` reports ``stop`` ``stream_cut`` and ``tail {dropped: 0, cause: stream_cut}``.
- ``test_m12_1176_cut_after_deadline``: the same cut once the deadline has passed ends the turn
  ``incomplete`` after the lead (ADR-239).
- ``test_m12_1176_malformed``: a first beat that cannot be taken on its own stops early delivery
  (``stop`` ``malformed``): nothing commits while the render streams, and the render's end
  decides the lead from its valid retry, as under ``lead``.
- ``test_m12_1176_invalid_after_delivery``: a reply that fails validation after the delivery is
  not retried: its tail is validated beat by beat, the valid beat kept and the invalid one
  dropped (``stream_tail_dropped``, ``tail {dropped: 1, cause: invalid_structure}``).
- ``test_m12_1176_gate_after_delivery``: a draft the output gate rejects after the delivery is
  not regenerated: its violating tail beat goes through the repair ladder on its own
  (``tail {dropped: 1, cause: output_policy}``). The complement under ``lead``: the same render
  is regenerated whole.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.views import audit_view
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.structured import progressive
from tests.auth_support import auth_settings
from tests.integration import test_m12_1164_lead as lead_suite
from tests.integration import test_m12_1174_stream as stream_suite
from tests.integration.test_m12_1115_delivery import _stream
from tests.progressive_support import Probe, lead_codes
from tests.respond_support import body, respond, respond_client
from tests.structured_turn_support import beat, render, turn_report

pytestmark = pytest.mark.integration

SMILE = lead_suite.SMILE
NOD = "Maren nods slowly."
GREETING = "Good evening to you both."
LEAK = "The moonstone sleeps under the well."
REPAIRED = "The stone sleeps somewhere safe."
SECRET = "moonstone"
STREAM = stream_suite.STREAM
LEAD = stream_suite.LEAD
NO_CLAIMS = lead_suite.NO_CLAIMS
MALFORMED = {"kind": "sing", "text": "La la la."}
"""A beat no schema takes (an unknown kind): the whole reply fails validation."""


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@pytest.fixture(autouse=True)
async def _probed(engine: AsyncEngine) -> AsyncIterator[Probe]:
    """#1112's invariant on every turn here."""
    probe = Probe()
    with progressive.observe_settles(probe.observe):
        yield probe
    await probe.check(engine)


def _reply(*beats: dict[str, Any]) -> str:
    return json.dumps({"beats": list(beats)})


def _beat_chunks(reply: str) -> list[str]:
    """``reply`` in one chunk per beat (each ending at its beat's closing brace), then the
    rest: a ``stream_cut`` keeps the first half."""
    found: list[str] = []
    start = 0
    for item in json.loads(reply)["beats"]:
        text = json.dumps(item)
        end = reply.index(text, start) + len(text)
        found.append(reply[start:end])
        start = end
    return [*found, reply[start:]]


async def _held(
    client: Any, engine: AsyncEngine, story: str, ids: dict[str, str], monkeypatch: Any
) -> dict[str, Any]:
    """The turn played, held at its lead's commit to read part 1 there (storage, history)."""
    with lead_suite._after_stage(monkeypatch, 0) as (reached, release):
        playing = asyncio.create_task(respond(client, story, body(ids["Wren"], "Well?")))
        await asyncio.wait_for(reached.wait(), 60)
        op = await lead_suite._turn_op(engine, story)
        early_events = await lead_suite._events(engine, op.operation_id)
        early_items = await lead_suite._history(client, story, op.narrative_turn)
        release.set()
        answer = await asyncio.wait_for(playing, 60)
    return {"answer": answer, "op": op, "events": early_events, "items": early_items}


async def _part_one_kept(
    client: Any, engine: AsyncEngine, story: str, held: dict[str, Any]
) -> None:
    """Part 1, as read at the lead's commit, is byte for byte the same in storage, in history
    and on the stream's replay (ADR-242)."""
    op = held["op"]
    numbers = [e[0] for e in held["events"]]
    assert numbers == [2]
    events = await lead_suite._events(engine, op.operation_id)
    assert events[: len(numbers)] == held["events"]
    items = await lead_suite._history(client, story, op.narrative_turn)
    early = [i for i in held["items"] if i["beat"] in numbers]
    assert [i for i in items if i["beat"] in numbers] == early
    replayed = lead_suite._delivered(await _stream(client, op.operation_id, viewpoint="omniscient"))
    assert replayed[0]["beats"] == early


async def _texts(client: Any, story: str, op: Any) -> list[str]:
    return lead_suite._texts(await lead_suite._history(client, story, op.narrative_turn))


def _generations(stub: Any) -> int:
    return sum(1 for c in stub.calls if c.purpose == "generation")


# -- a cut stream ---------------------------------------------------------------------------------


async def test_m12_1176_cut_before_delivery(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """FR-EXT-19, NFR-PERF-9: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **STREAM)
        stub.reset()
        reply = render(beat("do", SMILE), beat("say", GREETING, intent="sincere"))
        # Four chunks of ten characters, then the rest: the cut keeps two, inside beat one.
        stub.script_stream("generation", [reply[:10], reply[10:20], reply[20:30], reply[30:]])
        stub.fault("generation", "stream_cut")
        answer = await respond(client, story, body(ids["Wren"], "Well?"))
        assert answer.status_code == 503, answer.text
        assert answer.json()["error"]["code"] == "model_unavailable"
        op = await lead_suite._turn_op(engine, story)
        assert lead_suite._speakers(op) == []
        assert await lead_suite._events(engine, op.operation_id) == []


async def test_m12_1176_cut_after_delivery(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-EXT-16, FR-EXT-19, FR-REPAIR-5, NFR-PERF-9: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **STREAM)
        stub.reset()
        reply = render(beat("do", SMILE), beat("do", NOD), beat("say", GREETING, intent="sincere"))
        stub.script_stream("generation", _beat_chunks(reply))  # four chunks: the cut keeps two
        stub.fault("generation", "stream_cut")
        stub.script("extraction_backstop", [NO_CLAIMS])
        held = await _held(client, engine, story, ids, monkeypatch)
        answer, op = held["answer"], held["op"]
        assert answer.status_code == 200, answer.text
        op = await lead_suite._turn_op(engine, story)
        assert op.turn_stage == "completed"
        assert "incomplete" not in answer.json() or answer.json()["incomplete"] is None
        assert [s.get("continues") for s in lead_suite._speakers(op)] == [None, True]
        texts = await _texts(client, story, op)
        assert SMILE in texts
        assert NOD in texts
        assert GREETING not in texts
        assert _generations(stub) == 1
        report = await turn_report(engine, story)
        assert lead_codes(report["multi"]["lead"]) == {
            "delivered": True,
            "beats": 1,
            "stop": "stream_cut",
            "mode": "stream",
            "stream": "used",
            "tail": {"dropped": 0, "cause": "stream_cut"},
        }
        await _part_one_kept(client, engine, story, held)


async def test_m12_1176_cut_after_deadline(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-EXT-16, FR-EXT-19, NFR-PERF-7: see the module docstring."""
    delivered: list[bool] = []
    expired = TurnBudget.expired

    def passed(self: TurnBudget) -> bool:
        return bool(delivered) or expired(self)

    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **STREAM)
        stub.reset()
        reply = render(beat("do", SMILE), beat("do", NOD), beat("say", GREETING, intent="sincere"))
        stub.script_stream("generation", _beat_chunks(reply))
        stub.fault("generation", "stream_cut")
        with lead_suite._after_stage(monkeypatch, 0, hold=False) as (reached, _):
            monkeypatch.setattr(TurnBudget, "expired", passed)
            playing = asyncio.create_task(respond(client, story, body(ids["Wren"], "Well?")))
            await asyncio.wait_for(reached.wait(), 60)
            delivered.append(True)  # the deadline passes once the lead is delivered
            answer = await asyncio.wait_for(playing, 60)
        assert answer.status_code == 200, answer.text
        assert answer.json()["incomplete"] == {"reason": "deadline", "delivered": [ids["Maren"]]}
        op = await lead_suite._turn_op(engine, story)
        assert op.turn_stage == "abandoned"
        assert [s.get("continues") for s in lead_suite._speakers(op)] == [None]
        texts = await _texts(client, story, op)
        assert SMILE in texts
        assert NOD not in texts


# -- a reply that does not validate --------------------------------------------------------------


async def test_m12_1176_malformed(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NFR-PERF-9, FR-MULTI-11, FR-MODEL-6: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **STREAM)
        stub.reset()
        bad = _reply(MALFORMED, beat("do", SMILE))
        stub.script_stream("generation", _beat_chunks(bad))
        good = render(beat("do", SMILE), beat("say", GREETING, intent="sincere"))
        stub.script_stream("generation", _beat_chunks(good))
        stub.script("extraction_backstop", [NO_CLAIMS])
        with stream_suite._render_end(monkeypatch, stub) as seen:
            answer = await respond(client, story, body(ids["Wren"], "Well?"))
        assert answer.status_code == 200, answer.text
        assert seen["at_lead"] is True  # nothing committed while a render streamed
        assert _generations(stub) == 2  # the structured retry, as today
        report = await turn_report(engine, story)
        assert report["multi"]["lead"]["stop"] == "malformed"
        assert report["multi"]["lead"]["mode"] == "stream"
        texts = await _texts(client, story, await lead_suite._turn_op(engine, story))
        assert SMILE in texts
        assert GREETING in texts


async def test_m12_1176_invalid_after_delivery(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-MODEL-6, FR-REPAIR-5, FR-EXT-16, NFR-PERF-9: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **STREAM)
        stub.reset()
        bad = _reply(beat("do", SMILE), beat("do", NOD), MALFORMED)
        stub.script_stream("generation", _beat_chunks(bad))
        stub.script("extraction_backstop", [NO_CLAIMS])
        held = await _held(client, engine, story, ids, monkeypatch)
        answer = held["answer"]
        assert answer.status_code == 200, answer.text
        assert _generations(stub) == 1  # no structured retry after the delivery
        assert "stream_tail_dropped" in answer.json()["degradation"]
        op = await lead_suite._turn_op(engine, story)
        assert [s.get("continues") for s in lead_suite._speakers(op)] == [None, True]
        texts = await _texts(client, story, op)
        assert SMILE in texts
        assert NOD in texts
        assert "La la la." not in texts
        report = await turn_report(engine, story)
        assert report["multi"]["lead"]["tail"] == {"dropped": 1, "cause": "invalid_structure"}
        assert report["multi"]["lead"]["stop"] == "none"
        await _part_one_kept(client, engine, story, held)


# -- a draft the output gate rejects -------------------------------------------------------------


async def _gated(
    settings: Settings,
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    values: dict[str, Any],
) -> dict[str, Any]:
    policy = {
        "name": "No moonstone",
        "applies_to": ["text_output"],
        "rule": {"type": "wordlist", "words": [SECRET]},
        "message": "Keep the stone unnamed.",
    }
    async with respond_client(settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(client, engine, **values)
        await lead_suite._patch_ok(client, story, {"policies": [policy]})
        stub.reset()
        leaked = render(beat("do", SMILE), beat("say", LEAK, intent="sincere"), beat("do", NOD))
        stub.script_stream("generation", _beat_chunks(leaked))
        clean = render(beat("do", SMILE), beat("say", GREETING, intent="sincere"))
        stub.script("generation", [clean])
        stub.script("regeneration", [lead_suite._regenerated(REPAIRED)])
        stub.script("extraction_backstop", [NO_CLAIMS] * 3)
        if values == STREAM:
            held = await _held(client, engine, story, ids, monkeypatch)
            await _part_one_kept(client, engine, story, held)
            answer = held["answer"]
        else:
            answer = await respond(client, story, body(ids["Wren"], "Well?"))
        assert answer.status_code == 200, answer.text
        op = await lead_suite._turn_op(engine, story)
        report = await turn_report(engine, story)
        return {
            "texts": await _texts(client, story, op),
            "generations": _generations(stub),
            "purposes": [c.purpose for c in stub.calls],
            "stages": [s.get("continues") for s in lead_suite._speakers(op)],
            "lead": report["multi"]["lead"],
            "rejected": [e.type for e in await audit_view(engine, story)].count(
                "guardrail_output_rejected"
            ),
        }


async def test_m12_1176_gate_after_delivery(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-GUARD-2, FR-GUARD-6, FR-REPAIR-5, FR-MULTI-11, NFR-PERF-9: see the module docstring."""
    streamed = await _gated(stub_settings, engine, monkeypatch, STREAM)
    assert streamed["generations"] == 1  # never regenerated whole
    assert streamed["rejected"] == 1  # the rejected draft's audit event, as the gate records it
    assert "regeneration" in streamed["purposes"]  # the tail beat's own repair
    assert not any(SECRET in t for t in streamed["texts"])
    assert SMILE in streamed["texts"]
    assert REPAIRED in streamed["texts"]
    assert NOD in streamed["texts"]
    assert streamed["stages"] == [None, True]
    assert lead_codes(streamed["lead"]) == {
        "delivered": True,
        "beats": 1,
        "stop": "none",
        "mode": "stream",
        "stream": "used",
        "tail": {"dropped": 1, "cause": "output_policy"},
    }
    # The complement: under ``lead`` the rejected draft is regenerated whole.
    lead = await _gated(stub_settings, engine, monkeypatch, LEAD)
    assert lead["generations"] == 2
    assert lead["rejected"] == 1
    assert GREETING in lead["texts"]
    assert not any(SECRET in t for t in lead["texts"])
