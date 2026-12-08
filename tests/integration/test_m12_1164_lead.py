"""#1164 (ADR-258; NFR-PERF-9, FR-MULTI-11, FR-EXT-16, FR-RESP-1): early delivery of the first
speaker's clean leading beats.

Under ``delivery = progressive`` and ``early_delivery = lead`` the first primary's render may
commit as two speaker stages: its lead (the longest run of its beats from the first that phase A
settled with no extraction, no effects, no failed check and no settlement change) is verified,
settled and committed before the rest of the render is extracted; the rest commits as a second
stage of the same primary, whose ``speaker`` entry and ``speaker_delivered`` carry
``continues: true``. The stub plays every turn; a held call (``StubAdapter.hold``) shows what is
committed while the extraction or a repair runs.

- ``test_m12_1164_lead_before_extraction``: the lead (a ``do`` gesture) is committed, in storage
  and history, while the extraction of the flagged line is still held; the second stage
  continues; ``multi.lead`` and ``epistrel_progressive_lead_total`` record it.
- ``test_m12_1164_flagged_first_beat`` (complement): a flagged first beat delivers nothing
  early, and the primary is one stage.
- ``test_m12_1164_tail_repaired`` (complement): a later beat contradicting canon, repaired or
  ending as the fallback line (dropped: its speaker has a real line), leaves part 1
  byte-identical in storage, in history and on the stream's replay.
- ``test_m12_1164_no_lead``: a first beat with an effect, a flagged narrator beat, and a render
  released as the safe fallback deliver nothing early (``effects``, ``narrator``, ``held``).
- ``test_m12_1164_rebase_at_tail`` and ``test_m12_1164_rebase_at_lead``: a ``Regenerate`` at the
  second stage's commit keeps the lead as the primary's whole part (``lead_tail_dropped``) and
  the next primary plays; one at the lead's commit restarts the turn.
- ``test_m12_1164_deadline_after_lead`` and ``test_m12_1164_interrupted``: the turn ends
  ``incomplete`` with the first speaker named once in ``delivered``.
- ``test_m12_1164_off_is_unchanged``: under ``off`` #1163's recorded signature of a progressive
  turn is unchanged; ``test_m12_1164_lead_is_equivalent``: under ``lead`` each #1163 scenario
  (forced progressive) has ``off``'s beats, verdicts, beliefs and ``used_by_kind``.
- ``test_m12_1164_stream``: the stream's parts with the viewpoint filter at the split (a thought
  in the lead reaches the omniscient stream only), ``continues``, the long poll's parts and an
  ending naming the speaker once.
- ``test_m12_1164_settings``: the setting round-trips; ``lead`` without progressive delivery is
  422 ``early_delivery_conflict`` whichever is written second; under the Interactive preset an
  explicit ``lead`` leads (``multi.lead`` with no ``mode``), null streams (ADR-265: ``mode``
  ``stream``) and an explicit ``off`` keeps one stage.
- ``test_m12_1164_invariant``: #1112's invariant suite replayed under ``lead`` (its scenarios
  extract every beat, so no lead is delivered there: the lead's checks change nothing when they
  stop it). Every other test here checks the invariant on its own turns, each lead and the rest
  after it a part of its own (``_probed``).

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core import delivery
from epistrel.core.concurrency import Regenerate, RevalidationState
from epistrel.core.concurrency import decide as original_decide
from epistrel.core.events.operation import Operation
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.models.metrics import sample
from epistrel.orchestrator.structured import pipeline, progressive, staged
from epistrel.testing.determinism import Normalizer
from epistrel.testing.profiles import interactive
from tests import effect_support as es
from tests import multi_support as ms
from tests import perception_support as ps
from tests.auth_support import auth_settings
from tests.detection_support import claims_answer
from tests.event_support import execute_in_tx, rows
from tests.idempotency_support import KEY
from tests.integration import test_m12_1112_invariant as invariant
from tests.integration import test_m12_1163_two_phase as two_phase
from tests.integration.test_m12_1115_delivery import ASYNC, _stream
from tests.profile_support import store_overrides
from tests.progressive_support import Probe, forced_progressive
from tests.respond_support import body, respond, respond_client
from tests.story_support import READ, WRITE
from tests.structured_turn_support import (
    age_fact,
    beat,
    claim,
    render,
    structured_story,
    turn_report,
)

pytestmark = pytest.mark.integration

SMILE = "Maren smiles at the window."
COUSIN = "Linda is my cousin."
SEVENTY = "I am seventy years old."
THOUGHT = "Maren wonders whether the letter arrived."
WAVE = "Linda waves from the door."
WORDS = "Meet me at the pier at dawn."
FEE = "Maren takes two coins for the lamp oil."
NARRATED = "Marcus is Linda's cousin."
MARCUS = "I saw Linda at the market."
"""Maren's line naming Linda, whom no declared claim covers: it flags (``gated``)."""
RAIN = "Rain taps softly on the shutters tonight."
SPEAKER = "speaker"
LEAD = {"delivery": "progressive", "early_delivery": "lead"}
LEAD_TOTAL = "epistrel_progressive_lead_total"


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@pytest.fixture(autouse=True)
async def _probed(engine: AsyncEngine) -> AsyncIterator[Probe]:
    """#1112's invariant on every turn here: each part (a lead and the rest after it each one)
    is, as it settled, its beats in the committed turn (``tests.progressive_support.Probe``)."""
    probe = Probe()
    with progressive.observe_settles(probe.observe):
        yield probe
    await probe.check(engine)


COUSIN_CLAIM = claims_answer(
    two_phase.extracted("Linda is my cousin", "Linda", "cousin_of", "Maren")
)
NARRATED_CLAIM = claims_answer(
    two_phase.extracted("Marcus is Linda's cousin", "Marcus", "cousin_of", "Linda")
)
NO_CLAIMS = claims_answer()


def _regenerated(text_: str, *props: dict[str, Any]) -> str:
    return json.dumps({"text": text_, "propositions": list(props)})


async def _story(client: Any, engine: AsyncEngine, **settings: Any) -> tuple[str, dict[str, str]]:
    """Wren (the player), Maren and Linda, one combined render, gated extraction, with the
    story settings given (progressive delivery with ``lead`` unless given)."""
    story, ids = await structured_story(client, "Wren", "Maren", "Linda")
    await store_overrides(engine, story, {"verification": {"extraction_mode": "gated"}})
    await _patch_ok(client, story, settings or LEAD)
    return story, ids


async def _room(client: Any, engine: AsyncEngine, **settings: Any) -> tuple[str, dict[str, str]]:
    """``_story`` with Maren and Linda rendered per character in one hall (two primaries)."""
    story, ids = await structured_story(client, "Wren", "Maren", "Linda")
    await ms.per_character(engine, story, verification={"extraction_mode": "gated"})
    hall = await ps.place_entity(engine, story, "hall")
    for name in ("Wren", "Maren", "Linda"):
        await ps.put(engine, story, ids[name], hall)
    await _patch_ok(client, story, settings or LEAD)
    return story, ids


async def _patch_ok(client: Any, story: str, values: dict[str, Any]) -> None:
    patched = await client.patch(f"/stories/{story}/settings", json=values, headers=WRITE)
    assert patched.status_code == 200, patched.text


def _two(ids: dict[str, str], say: str = "Well?") -> dict[str, Any]:
    return body(ids["Wren"], say, render_character_ids=[ids["Maren"], ids["Linda"]])


def _script_two(stub: Any, *maren: dict[str, Any]) -> None:
    stub.reset()
    ms.renders_for(stub, "Maren", ms.render(*maren))
    ms.renders_for(stub, "Linda", ms.render(beat("do", WAVE)))
    stub.script("extraction_backstop", [NO_CLAIMS])


async def _turn_op(engine: AsyncEngine, story: str) -> Any:
    found = await rows(
        engine,
        "SELECT operation_id, status::text AS status, turn_stage::text AS turn_stage, "
        "narrative_turn, timeline_revision, stage_log, attempts FROM operations "
        "WHERE story_id = :s AND kind = 'turn' AND status <> 'queued' "
        "ORDER BY narrative_turn DESC, turn_variant DESC LIMIT 1",
        s=story,
    )
    return found[0]


def _speakers(op: Any) -> list[dict[str, Any]]:
    return [dict(e) for e in op.stage_log or [] if e.get("stage") == SPEAKER]


async def _events(engine: AsyncEngine, operation_id: str) -> list[tuple[int, str, str]]:
    """The operation's committed beats (number, type, payload), in beat order."""
    found = await rows(
        engine,
        "SELECT beat, type, payload FROM events WHERE operation_id = :o "
        "AND type LIKE 'beat_%' AND beat > 1 ORDER BY beat",
        o=operation_id,
    )
    return [(int(r.beat), str(r.type), json.dumps(r.payload, sort_keys=True)) for r in found]


async def _history(client: Any, story: str, turn: int) -> list[dict[str, Any]]:
    response = await client.get(
        f"/stories/{story}/history", params={"viewpoint": "omniscient"}, headers=READ
    )
    assert response.status_code == 200, response.text
    return [i for i in response.json()["items"] if i["turn"] == turn]


def _texts(items: list[dict[str, Any]]) -> list[str]:
    return [i["text"] for i in items]


def _delivered(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e["data"] for e in events if e["event"] == delivery.SPEAKER_DELIVERED]


@contextmanager
def _after_stage(
    monkeypatch: pytest.MonkeyPatch, part: int, *, hold: bool = True
) -> Iterator[tuple[asyncio.Event, asyncio.Event]]:
    """Once speaker stage ``part`` has first committed, ``reached`` is set and (``hold``) the
    turn waits for ``release``; once only."""
    reached, release = asyncio.Event(), asyncio.Event()
    original = Operation.commit

    async def commit(self: Operation, decide: Any = None) -> None:
        await original(self, decide)
        parts = [int(e["part"]) for e in self._stages if e.get("stage") == SPEAKER]
        if not reached.is_set() and part in parts:
            reached.set()
            if hold:
                await release.wait()

    monkeypatch.setattr(Operation, "commit", commit)
    yield reached, release


# -- the lead is delivered before the extraction ends -------------------------------------------


async def test_m12_1164_lead_before_extraction(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """NFR-PERF-9, FR-MULTI-11, FR-EXT-16: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _story(client, engine)
        stub.reset()
        stub.script(
            "generation", [render(beat("do", SMILE), beat("say", COUSIN, intent="sincere"))]
        )
        stub.script("extraction_backstop", [COUSIN_CLAIM])
        delivered = sample(LEAD_TOTAL, outcome="delivered")
        latch = stub.hold("extraction_backstop")
        playing = asyncio.create_task(respond(client, story, body(ids["Wren"], "Well?")))
        await asyncio.wait_for(latch.entered.wait(), 60)
        # The extraction is still running: the lead is committed and visible already.
        op = await _turn_op(engine, story)
        (first,) = _speakers(op)
        assert first["character_id"] == ids["Maren"]
        assert "continues" not in first
        assert op.turn_stage == "intent_committed"
        texts = _texts(await _history(client, story, op.narrative_turn))
        assert SMILE in texts
        assert COUSIN not in texts
        assert [c.purpose for c in stub.calls][-1] == "extraction_backstop"
        latch.release()
        answer = await asyncio.wait_for(playing, 60)
        assert answer.status_code == 200, answer.text
        op = await _turn_op(engine, story)
        speakers = _speakers(op)
        assert [(s["character_id"], s.get("continues")) for s in speakers] == [
            (ids["Maren"], None),
            (ids["Maren"], True),
        ]
        assert [s["last_beat"] for s in speakers] == [2, 3]
        assert speakers[0]["at"] <= speakers[1]["at"]
        assert speakers[0]["revision"] < speakers[1]["revision"]
        found = [(b["beat"], b["kind"]) for b in answer.json()["beats"]]
        assert found[:3] == [(1, "player_input"), (2, "beat_do"), (3, "beat_say")]
        report = await turn_report(engine, story)
        assert report["multi"]["lead"] == {"delivered": True, "beats": 1, "stop": "extraction"}
        assert [p["character_id"] for p in report["multi"]["parts"]] == [ids["Maren"]] * 2
        assert report["time_to_first_delivery_ms"] is not None
        assert sample(LEAD_TOTAL, outcome="delivered") == delivered + 1


async def test_m12_1164_flagged_first_beat(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _story(client, engine)
        stub.reset()
        stub.script(
            "generation", [render(beat("say", COUSIN, intent="sincere"), beat("do", SMILE))]
        )
        stub.script("extraction_backstop", [COUSIN_CLAIM])
        stopped = sample(LEAD_TOTAL, outcome="extraction")
        answer = await respond(client, story, body(ids["Wren"], "Well?"))
        assert answer.status_code == 200, answer.text
        op = await _turn_op(engine, story)
        assert [(s["character_id"], s.get("continues")) for s in _speakers(op)] == [
            (ids["Maren"], None)
        ]
        report = await turn_report(engine, story)
        assert report["multi"]["lead"] == {"delivered": False, "beats": 0, "stop": "extraction"}
        assert sample(LEAD_TOTAL, outcome="extraction") == stopped + 1


# -- what follows the lead never changes it ------------------------------------------------------


@pytest.mark.parametrize("ending", ["repaired", "fallback"])
async def test_m12_1164_tail_repaired(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None, ending: str
) -> None:
    """FR-MULTI-11, FR-EXT-16, FR-REPAIR-5: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _story(client, engine)
        await age_fact(engine, story, ids["Maren"], 64)
        stub.reset()
        stub.script(
            "generation",
            [
                render(
                    beat("do", SMILE),
                    beat("say", SEVENTY, intent="sincere", propositions=[claim("I", "age", "70")]),
                )
            ],
        )
        regenerated = (
            _regenerated("I'm sixty-four.", claim("I", "age", "64"))
            if ending == "repaired"
            else _regenerated("I'm 71.", claim("I", "age", "71"))
        )
        stub.script("regeneration", [regenerated])
        latch = stub.hold("regeneration")
        playing = asyncio.create_task(respond(client, story, body(ids["Wren"], "How old?")))
        await asyncio.wait_for(latch.entered.wait(), 60)
        op = await _turn_op(engine, story)
        early_events = await _events(engine, op.operation_id)
        early_items = await _history(client, story, op.narrative_turn)
        assert [e[0] for e in early_events] == [2]
        assert SMILE in _texts(early_items)
        latch.release()
        answer = await asyncio.wait_for(playing, 60)
        assert answer.status_code == 200, answer.text
        events = await _events(engine, op.operation_id)
        items = await _history(client, story, op.narrative_turn)
        # Part 1, in storage and in history, is byte for byte what was delivered early.
        assert events[0] == early_events[0]
        assert [i for i in items if i["beat"] == 2] == [i for i in early_items if i["beat"] == 2]
        replayed = _delivered(await _stream(client, op.operation_id, viewpoint="omniscient"))
        assert [b["beat"] for b in replayed[0]["beats"]] == [2]
        assert replayed[0]["beats"] == [i for i in early_items if i["beat"] == 2]
        texts = _texts(items)
        assert SEVENTY not in texts
        report = await turn_report(engine, story)
        assert report["multi"]["lead"] == {"delivered": True, "beats": 1, "stop": "violation"}
        if ending == "repaired":
            assert "I'm sixty-four." in texts
            assert [s.get("continues") for s in _speakers(await _turn_op(engine, story))] == [
                None,
                True,
            ]
            assert replayed[1]["continues"] is True
        else:
            # The fallback line is dropped: Maren's lead is her real line.
            assert "I'm 71." not in texts
            assert [e[0] for e in events] == [2]
            assert "repair_dropped" in answer.json()["degradation"]
            assert [s.get("continues") for s in _speakers(await _turn_op(engine, story))] == [None]


# -- no lead --------------------------------------------------------------------------------------


async def _effects_story(client: Any, engine: AsyncEngine, stub: Any) -> tuple[str, Any]:
    story, ids = await es.shop(
        client, engine, es.gold(), gold_of_player=100, names=("Cal", "Maren")
    )
    await ms.per_character(engine, story, verification={"extraction_mode": "gated"})
    await _patch_ok(client, story, LEAD)
    stub.reset()
    fee = es.effect("gold", scope_key=ids["Cal"], delta=-2, reason="lamp oil")
    stub.script(
        "generation",
        [render(beat("do", FEE, effects=[fee]), beat("say", "Done.", intent="sincere"))],
    )
    return story, body(ids["Cal"], "Some oil, please.")


async def _narrator_story(client: Any, engine: AsyncEngine, stub: Any) -> tuple[str, Any]:
    story, ids = await structured_story(client, "Wren", "Maren", "Linda")
    await ms.per_character(engine, story, verification={"extraction_mode": "always"})
    await _patch_ok(client, story, LEAD)
    stub.reset()
    es.narrator(stub, es.render(beat("narration", NARRATED)))
    ms.renders_for(stub, "Maren", ms.render(beat("do", SMILE)))
    ms.renders_for(stub, "Linda", ms.render(beat("do", WAVE)))
    stub.script("extraction_backstop", [NO_CLAIMS] * 4)
    return story, body(
        ids["Wren"], None, do="Wren opens the door.", render_character_ids=[ids["Maren"]]
    )


async def _held_story(client: Any, engine: AsyncEngine, stub: Any) -> tuple[str, Any]:
    story, ids = await _room(client, engine)
    # Every attempt of Maren's renders no visible beat (an invalid structure): her safe
    # fallback line, released for her.
    _script_two(stub, beat("think", THOUGHT))
    return story, _two(ids)


NO_LEAD: dict[str, Callable[..., Any]] = {
    "effects": _effects_story,
    "narrator": _narrator_story,
    "held": _held_story,
}


@pytest.mark.parametrize("stop", list(NO_LEAD))
async def test_m12_1164_no_lead(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None, stop: str
) -> None:
    """NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, request = await NO_LEAD[stop](client, engine, stub)
        stopped = sample(LEAD_TOTAL, outcome=stop)
        answer = await respond(client, story, request)
        assert answer.status_code == 200, answer.text
        report = await turn_report(engine, story)
        assert report["multi"]["lead"] == {"delivered": False, "beats": 0, "stop": stop}
        assert sample(LEAD_TOTAL, outcome=stop) == stopped + 1
        op = await _turn_op(engine, story)
        assert not [s for s in _speakers(op) if s.get("continues")]


# -- rebases ------------------------------------------------------------------------------------


def _regenerate_at(monkeypatch: pytest.MonkeyPatch, call: int) -> list[RevalidationState]:
    calls: list[RevalidationState] = []

    def decide(state: RevalidationState) -> Any:
        calls.append(state)
        if len(calls) == call:
            return Regenerate(reason="read_set_touched", touched=("canon",))
        return original_decide(state)

    monkeypatch.setattr(pipeline, "revalidation_decide", decide)
    return calls


async def test_m12_1164_rebase_at_tail(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-CONC-5,6, FR-EXT-16, FR-MULTI-11: see the module docstring."""
    _regenerate_at(monkeypatch, 2)  # the second stage's commit
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script_two(stub, beat("do", SMILE), beat("say", MARCUS, intent="sincere"))
        answer = await respond(client, story, _two(ids), {KEY: "t-1"})
        assert answer.status_code == 200, answer.text
        assert len(ms.render_prompts(stub, "Maren")) == 1  # its lead committed: never again
        assert len(ms.render_prompts(stub, "Linda")) == 1
        op = await _turn_op(engine, story)
        assert [(s["character_id"], s.get("continues")) for s in _speakers(op)] == [
            (ids["Maren"], None),
            (ids["Linda"], None),
        ]
        assert any(a.get("reason") == "read_set_touched" for a in op.attempts)
        texts = [b["text"] for b in answer.json()["beats"]]
        assert SMILE in texts
        assert WAVE in texts
        assert MARCUS not in texts
        assert "lead_tail_dropped" in answer.json()["degradation"]
        report = await turn_report(engine, story)
        assert report["multi"]["lead"]["delivered"] is True


async def test_m12_1164_rebase_at_lead(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-CONC-5,6, FR-EXT-16, FR-MULTI-11: see the module docstring."""
    _regenerate_at(monkeypatch, 1)  # the lead's commit
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script_two(stub, beat("do", SMILE), beat("say", MARCUS, intent="sincere"))
        stub.script("extraction_backstop", [NO_CLAIMS])
        answer = await respond(client, story, _two(ids), {KEY: "l-1"})
        assert answer.status_code == 200, answer.text
        assert len(ms.render_prompts(stub, "Maren")) == 2  # the turn restarted
        op = await _turn_op(engine, story)
        assert [(s["character_id"], s.get("continues")) for s in _speakers(op)] == [
            (ids["Maren"], None),
            (ids["Maren"], True),
            (ids["Linda"], None),
        ]
        texts = [b["text"] for b in answer.json()["beats"]]
        assert [t for t in texts if t in (SMILE, MARCUS, WAVE)] == [SMILE, MARCUS, WAVE]
        assert "lead_tail_dropped" not in answer.json()["degradation"]


# -- a turn ending early ------------------------------------------------------------------------


async def test_m12_1164_deadline_after_lead(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-EXT-16, FR-RESP-1, NFR-PERF-9: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script_two(stub, beat("do", SMILE), beat("say", MARCUS, intent="sincere"))
        expired = TurnBudget.expired
        with _after_stage(monkeypatch, 0, hold=False) as (reached, _):
            monkeypatch.setattr(
                TurnBudget, "expired", lambda self: reached.is_set() or expired(self)
            )
            answer = await respond(client, story, _two(ids), {KEY: "d-1"})
        monkeypatch.setattr(TurnBudget, "expired", expired)
        assert answer.status_code == 200, answer.text
        found = answer.json()
        assert found["incomplete"]["reason"] == "deadline"
        assert found["incomplete"]["delivered"] == [ids["Maren"]]
        texts = [b["text"] for b in found["beats"]]
        assert SMILE in texts
        assert WAVE not in texts
        assert ms.render_prompts(stub, "Linda") == []
        op = await _turn_op(engine, story)
        assert op.turn_stage == "abandoned"
        assert _speakers(op)[0]["character_id"] == ids["Maren"]
        view = await client.get(f"/operations/{op.operation_id}", headers=READ)
        assert view.status_code == 200, view.text


async def test_m12_1164_interrupted(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-EXT-16, NFR-REL-1: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script_two(stub, beat("do", SMILE), beat("say", MARCUS, intent="sincere"))
        with _after_stage(monkeypatch, 0) as (reached, _):
            playing = asyncio.create_task(respond(client, story, _two(ids), {KEY: "i-1"}))
            await asyncio.wait_for(reached.wait(), 60)
            playing.cancel()  # the request's process goes away after the lead
            with contextlib.suppress(asyncio.CancelledError):
                await playing
        op = await _turn_op(engine, story)
        assert op.turn_stage == "intent_committed"
        assert [s.get("continues") for s in _speakers(op)] == [None]
        await execute_in_tx(
            engine,
            ("UPDATE idempotency_keys SET lease_until = now() WHERE key = :k", {"k": "i-1"}),
            (
                "UPDATE stories SET in_flight_lease_until = now() "
                "WHERE id = :s AND in_flight_turn IS NOT NULL",
                {"s": story},
            ),
        )
        stub.calls.clear()
        again = await respond(client, story, _two(ids), {KEY: "i-1"})
        assert again.status_code == 200, again.text
        found = again.json()
        assert found["incomplete"] == {"reason": "interrupted", "delivered": [ids["Maren"]]}
        assert [b["text"] for b in found["beats"] if b["beat"] > 1] == [SMILE]
        assert not [c for c in stub.calls if c.purpose == "generation"]


# -- equivalence --------------------------------------------------------------------------------


async def test_m12_1164_off_is_unchanged(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    monkeypatch.setattr(progressive, "early_delivery_of", lambda *_: progressive.OFF)
    found = await two_phase._played(stub_settings, engine, "progressive")
    assert found == two_phase._recorded("progressive")


async def _beliefs(engine: AsyncEngine, story: str) -> list[Any]:
    found = await rows(
        engine,
        "SELECT to_jsonb(b) AS belief, to_jsonb(p) AS proposition FROM beliefs b "
        "JOIN propositions p ON p.id = b.proposition_id WHERE b.story_id = :s ORDER BY b.id",
        s=story,
    )
    normalize = Normalizer()
    normalize(story)
    return [normalize({"belief": r.belief, "proposition": r.proposition}) for r in found]


async def _equivalence(
    settings: Settings, engine: AsyncEngine, name: str, monkeypatch: pytest.MonkeyPatch, lead: bool
) -> dict[str, Any]:
    with forced_progressive(monkeypatch, lead=lead):
        async with respond_client(settings, engine) as (client, epistrel):
            played = await two_phase.SCENARIOS[name](client, engine, epistrel.models.stub)
            (latest,) = await rows(engine, "SELECT id FROM stories ORDER BY id DESC LIMIT 1")
    signature = two_phase._signature(played)
    return {
        "beats": signature["beats"],
        "verdicts": signature["verdicts"],
        "used_by_kind": signature["used_by_kind"],
        "beliefs": await _beliefs(engine, str(latest.id)),
        "lead": (played.report.get("multi") or {}).get("lead"),
    }


@pytest.mark.parametrize("name", list(two_phase.SCENARIOS))
async def test_m12_1164_lead_is_equivalent(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    """NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    off = await _equivalence(stub_settings, engine, name, monkeypatch, lead=False)
    on = await _equivalence(stub_settings, engine, name, monkeypatch, lead=True)
    assert off.pop("lead") is None
    assert on.pop("lead") is not None
    assert on == off


# -- the stream ---------------------------------------------------------------------------------


async def test_m12_1164_stream(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """FR-RESP-1,12,13, FR-EXT-16: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script_two(
            stub,
            beat("think", THOUGHT),
            beat("do", SMILE),
            beat("say", MARCUS, intent="sincere"),
        )
        accepted = await respond(client, story, _two(ids), ASYNC)
        assert accepted.status_code == 202, accepted.text
        operation_id = accepted.json()["operation_id"]
        own = await _stream(client, operation_id, viewpoint=f"character:{ids['Wren']}")
        parts = _delivered(own)
        assert [(p["character_id"], p.get("continues")) for p in parts] == [
            (ids["Maren"], False),
            (ids["Maren"], True),
            (ids["Linda"], False),
        ]
        # The viewpoint filter at the split: forward only, the thought never in Wren's view.
        assert [b["text"] for b in parts[0]["beats"]] == [SMILE]
        assert [b["text"] for b in parts[1]["beats"]] == [MARCUS]
        assert [b["text"] for b in parts[2]["beats"]] == [WAVE]
        omniscient = _delivered(await _stream(client, operation_id, viewpoint="omniscient"))
        assert [b["text"] for b in omniscient[0]["beats"]] == [THOUGHT, SMILE]
        assert [b["text"] for b in omniscient[1]["beats"]] == [MARCUS]
        ending = [e for e in own if e["event"] != delivery.SPEAKER_DELIVERED]
        assert ending, own
        view = await client.get(
            f"/operations/{operation_id}",
            params={"viewpoint": f"character:{ids['Wren']}"},
            headers=READ,
        )
        assert view.status_code == 200, view.text
        assert [p.get("continues") for p in view.json()["delivered"]] == [False, True, False]
        op = await _turn_op(engine, story)
        assert staged.delivered_of(op.stage_log) == [ids["Maren"], ids["Linda"]]


# -- the setting --------------------------------------------------------------------------------


async def test_m12_1164_settings(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await structured_story(client, "Wren", "Maren", "Linda")

        async def patch(**values: Any) -> Any:
            return await client.patch(f"/stories/{story}/settings", json=values, headers=WRITE)

        read = await client.get(f"/stories/{story}/settings", headers=READ)
        assert read.json()["settings"]["early_delivery"] is None
        refused = await patch(early_delivery="lead")
        assert refused.status_code == 422, refused.text
        assert "early_delivery_conflict" in refused.text
        assert (await patch(early_delivery="soon")).status_code == 422
        assert (await patch(early_delivery="off")).status_code == 200
        assert (await patch(delivery="progressive", early_delivery="lead")).status_code == 200
        read = await client.get(f"/stories/{story}/settings", headers=READ)
        assert read.json()["settings"]["early_delivery"] == "lead"
        # Written the other way round: leaving progressive delivery while ``lead`` is set.
        refused = await patch(delivery="whole")
        assert refused.status_code == 422, refused.text
        assert "early_delivery_conflict" in refused.text
        assert (await patch(early_delivery=None)).status_code == 200
        read = await client.get(f"/stories/{story}/settings", headers=READ)
        assert read.json()["settings"]["early_delivery"] is None

        # The Interactive preset with progressive delivery: an explicit ``lead`` leads, null
        # streams (ADR-265), ``off`` neither.
        for value, stages in (("lead", 2), (None, 2), ("off", 1)):
            story, ids = await structured_story(client, "Wren", "Maren", "Linda")
            assigned = await client.put(
                f"/stories/{story}/engine-profile",
                json={"profile_id": interactive(), "ignore_warnings": True},
                headers=WRITE,
            )
            assert assigned.status_code == 200, assigned.text
            await _patch_ok(client, story, {"delivery": "progressive", "early_delivery": value})
            stub.reset()
            stub.script(
                "generation", [render(beat("do", SMILE), beat("say", COUSIN, intent="sincere"))]
            )
            stub.script("extraction_backstop", [COUSIN_CLAIM])
            answer = await respond(client, story, body(ids["Wren"], "Well?"))
            assert answer.status_code == 200, answer.text
            op = await _turn_op(engine, story)
            assert len(_speakers(op)) == stages, value
            lead = (await turn_report(engine, story)).get("multi", {}).get("lead")
            assert (lead is not None) == (value != "off"), value
            if lead is not None:
                assert lead.get("mode") == (None if value == "lead" else "stream"), lead


# -- #1112's invariant, replayed under lead -----------------------------------------------------


@pytest.mark.parametrize(
    ("name", "scenario"), invariant.SCENARIOS, ids=[n for n, _ in invariant.SCENARIOS]
)
async def test_m12_1164_invariant(
    name: str,
    scenario: Callable[..., Any],
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FR-MULTI-11, FR-RESP-1: see the module docstring."""
    given: dict[str, Any] = {
        "stub_settings": stub_settings,
        "engine": engine,
        "drained_embedding_jobs": drained_embedding_jobs,
        "caplog": caplog,
    }
    wanted = inspect.signature(scenario).parameters
    with forced_progressive(monkeypatch, lead=True) as probe:
        await scenario(**{k: v for k, v in given.items() if k in wanted})
    compared = await probe.check(engine)
    if name in invariant.NEVER_PROGRESSIVE:
        assert compared == 0, name
    else:
        assert compared, f"{name}: no progressive turn settled"
