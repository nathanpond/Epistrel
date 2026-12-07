"""#1113 (ADR-236, ADR-239; FR-EXT-16,19, FR-STORE-5, FR-MULTI-11, FR-CONC-5,6, NFR-REL-1):
under ``delivery = progressive`` each primary, once settled, commits as a stage.

- ``test_m12_1113_three_stages``: a three-primary progressive turn commits three speaker stages,
  each with its own timeline revision (``stage_log``), then its completion, its settlement
  (#1114) and its response.
  While the third primary renders, the story's slot is held (a second turn under ``reject`` is
  423 ``story_busy``) and history shows the turn ``incomplete`` with the first two primaries'
  beats only. Complement: the same turn under ``whole`` commits once, with no stage.
- ``test_m12_1113_queue``: under ``turn_concurrency = queue`` a second turn sent during the
  stages waits in the queue and runs after the completion.
- ``test_m12_1113_queue_held_stages`` (#1139): the blocking request whose queued turn is the
  progressive one answers its own finished turn, never a reference, even though its turn's
  operation is ``committed`` from its first stage on and its later stages take longer than
  ``queue_drainer.RESULT_GRACE_S`` (patched to 0): while they are held the request still waits.
- ``test_m12_1113_deadline``: the deadline passing after stage 1 ends the turn ``incomplete``
  there: the request answers stage 1's beats with ``incomplete {reason: deadline, delivered}``,
  the later primaries are never rendered, history shows the turn ``incomplete``, the slot is
  free, a same-key retry replays the answer and the next turn starts normally.
- ``test_m12_1113_budget`` (#1151): the call budget refusing the next primary's render after
  stage 1 ends the turn ``incomplete {reason: budget}`` there, never #1092's safe fallback
  line: stage 1 stays committed, the later primaries have no render call, and a same-key retry
  answers what was committed.
- ``test_m12_1113_model_failure_retry``: a required model failure after stage 1 fails the
  request and leaves the turn ``incomplete`` at 1; a retry with the same ``Idempotency-Key``
  answers what was committed and the turn's state without rendering anything again.
- ``test_m12_1113_control_action``: a control action between stages (a truncation discarding
  the turn) ends it at its committed stage (409 ``timeline_changed``): the stage's beats stay
  committed, the later primaries never render, the slot is free and the next turn runs.
- ``test_m12_1113_interrupted`` (NFR-REL-1): a turn whose request went away after stage 1 is
  left at that stage; a same-key retry closes it ``incomplete`` (``interrupted``) and answers
  stage 1, rendering nothing; it is never continued.
- ``test_m12_1113_rebase``: a read-set conflict at stage 2's commit regenerates from stage 2
  only: the first primary is rendered once, the second twice, and each primary commits one
  stage.
- ``test_m12_1113_rebase_speculating`` (#1117): the same rebase under ``speculate = on``: the
  next primary's speculation pending at stage 2's commit is discarded with that attempt, and
  the regenerated attempt starts its own (adopted), never the stale one.
- ``test_m12_1113_synchronous_refused`` (ADR-239): a progressive turn on a story with a
  ``synchronous`` provider's State is 422 ``delivery_effects_conflict`` before anything
  renders. Complement: under ``whole`` the same turn is a staged turn as before.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.concurrency import Regenerate, RevalidationState
from epistrel.core.concurrency import decide as original_decide
from epistrel.core.events.operation import Operation
from epistrel.orchestrator import queue_drainer
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.structured import pipeline, speculation
from tests import multi_support as ms
from tests import perception_support as ps
from tests import staged_support as sp
from tests.auth_support import auth_settings
from tests.event_support import execute_in_tx, rows
from tests.idempotency_support import KEY
from tests.respond_support import body, respond, respond_client
from tests.story_support import READ, WRITE
from tests.structured_turn_support import beat, structured_story, turn_report

pytestmark = pytest.mark.integration

BOBBY = "Bobby taps the brass key against the desk."
JENNI = "Jenni says the lamp has been on all night."
DOT = "Dot says hello to everyone."
SPEAKER = "speaker"


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


async def _room(client: Any, engine: AsyncEngine, **story: Any) -> tuple[str, dict[str, str]]:
    """Cal (the player), Bobby, Jenni and Dot in the study, per-character renders, with the
    story settings ``story`` (``delivery`` progressive unless given)."""
    story_id, ids = await structured_story(client, "Cal", "Bobby", "Jenni", "Dot")
    await ms.per_character(engine, story_id)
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


def _script(stub: Any) -> None:
    stub.reset()
    ms.renders_for(stub, "Bobby", ms.render(beat("do", BOBBY)))
    ms.renders_for(stub, "Jenni", ms.render(beat("say", JENNI, intent="sincere")))
    ms.renders_for(stub, "Dot", ms.render(beat("say", DOT, intent="sincere")))


def _three(ids: dict[str, str], say: str = "Who is here?") -> dict[str, Any]:
    return body(ids["Cal"], say, render_character_ids=[ids["Bobby"], ids["Jenni"], ids["Dot"]])


def _parts(op: Operation) -> list[int]:
    return [int(e["part"]) for e in op._stages if e.get("stage") == SPEAKER]


@contextmanager
def _after_stage(
    monkeypatch: pytest.MonkeyPatch, part: int, *, hold: bool = True
) -> Iterator[tuple[asyncio.Event, asyncio.Event]]:
    """Once speaker stage ``part`` (0-based) of a progressive turn has committed, ``reached``
    is set and (``hold``) the turn waits for ``release`` before its next stage; once only."""
    reached, release = asyncio.Event(), asyncio.Event()
    original = Operation.commit

    async def commit(self: Operation, decide: Any = None) -> None:
        await original(self, decide)
        if not reached.is_set() and part in _parts(self):
            reached.set()
            if hold:
                await release.wait()

    monkeypatch.setattr(Operation, "commit", commit)
    yield reached, release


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


async def _history(client: Any, story: str, turn: int) -> tuple[dict[str, Any], list[str]]:
    response = await client.get(
        f"/stories/{story}/history", params={"viewpoint": "omniscient"}, headers=READ
    )
    assert response.status_code == 200, response.text
    page = response.json()
    (summary,) = [t for t in page["turns"] if t["turn"] == turn]
    return summary, [i["text"] for i in page["items"] if i["turn"] == turn]


async def _holder(engine: AsyncEngine, story: str) -> Any:
    found = await rows(engine, "SELECT in_flight_turn FROM stories WHERE id = :s", s=story)
    return found[0].in_flight_turn


def _stages(op: Any) -> list[tuple[str, Any]]:
    return [(e["stage"], e.get("character_id")) for e in op.stage_log or []]


# -- stage commits, the held slot, history ------------------------------------------------------


async def test_m12_1113_three_stages(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        before = await sp.revision(engine, story)
        _script(stub)
        with _after_stage(monkeypatch, 1) as (reached, release):
            playing = asyncio.create_task(respond(client, story, _three(ids), {KEY: "t-1"}))
            await asyncio.wait_for(reached.wait(), 60)
            op = await _turn_op(engine, story)
            assert (op.status, op.turn_stage) == ("committed", "intent_committed")
            assert _stages(op) == [(SPEAKER, ids["Bobby"]), (SPEAKER, ids["Jenni"])]
            assert [e["revision"] for e in op.stage_log] == [before + 1, before + 2]
            assert await sp.revision(engine, story) == before + 2
            assert await _holder(engine, story) == op.operation_id
            summary, texts = await _history(client, story, op.narrative_turn)
            assert summary["incomplete"] is True
            assert summary["message"] is None
            assert BOBBY in texts
            assert JENNI in texts
            assert DOT not in texts
            busy = await respond(client, story, _three(ids, "Wait."), {KEY: "t-2"})
            assert busy.status_code == 423, busy.text
            assert busy.json()["error"]["details"]["operation_id"] == op.operation_id
            release.set()
            answer = await asyncio.wait_for(playing, 60)
        assert answer.status_code == 200, answer.text
        assert "incomplete" not in answer.json()
        op = await _turn_op(engine, story)
        assert op.turn_stage == "completed"
        assert _stages(op) == [
            (SPEAKER, ids["Bobby"]),
            (SPEAKER, ids["Jenni"]),
            (SPEAKER, ids["Dot"]),
            ("completion", None),
            ("settlement", None),  # #1114 (ADR-241)
            ("response", None),
        ]
        revisions = [e["revision"] for e in op.stage_log]
        assert revisions == [
            before + 1,
            before + 2,
            before + 3,
            before + 4,
            before + 5,
            before + 5,
        ]
        assert answer.json()["timeline_revision"] == before + 5
        assert await _holder(engine, story) is None
        summary, texts = await _history(client, story, op.narrative_turn)
        assert "incomplete" not in summary
        assert summary["message"] is not None
        assert [t for t in texts if t in (BOBBY, JENNI, DOT)] == [BOBBY, JENNI, DOT]
        # Each beat committed once, at its own stage.
        beats = await rows(
            engine,
            "SELECT count(*) AS n FROM events WHERE operation_id = :o AND type LIKE 'beat_%'",
            o=op.operation_id,
        )
        assert beats[0].n == 3
        view = await client.get(f"/operations/{op.operation_id}", headers=READ)
        assert [(s["name"], s["status"], s["revision"]) for s in view.json()["stages"]] == [
            (SPEAKER, "done", before + 1),
            (SPEAKER, "done", before + 2),
            (SPEAKER, "done", before + 3),
            ("completion", "done", before + 4),
            ("settlement", "done", before + 5),
            ("response", "done", before + 5),
        ]
        # Complement: under whole the same turn commits once, with no stage.
        story, ids = await _room(client, engine, delivery="whole")
        before = await sp.revision(engine, story)
        _script(stub)
        whole = await respond(client, story, _three(ids), {KEY: "t-3"})
        assert whole.status_code == 200, whole.text
        op = await _turn_op(engine, story)
        assert (op.turn_stage, op.stage_log) == (None, None)
        assert await sp.revision(engine, story) == before + 1


async def test_m12_1113_queue(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine, turn_concurrency="queue")
        _script(stub)
        with _after_stage(monkeypatch, 0) as (reached, release):
            first = asyncio.create_task(respond(client, story, _three(ids), {KEY: "q-1"}))
            await asyncio.wait_for(reached.wait(), 60)
            second = asyncio.create_task(respond(client, story, _three(ids, "Next?"), {KEY: "q-2"}))
            for _ in range(600):
                queued = await rows(
                    engine,
                    "SELECT count(*) AS n FROM operations "
                    "WHERE story_id = :s AND status = 'queued'",
                    s=story,
                )
                if queued[0].n:
                    break
                await asyncio.sleep(0.05)
            assert queued[0].n == 1
            release.set()
            one = await asyncio.wait_for(first, 60)
            two = await asyncio.wait_for(second, 60)
        assert one.status_code == 200, one.text
        assert two.status_code == 200, two.text
        assert two.json()["turn"] == one.json()["turn"] + 1
        assert two.json()["timeline_revision"] == one.json()["timeline_revision"] + 5


async def test_m12_1113_queue_held_stages(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    monkeypatch.setattr(queue_drainer, "RESULT_GRACE_S", 0.0)
    held: dict[str, asyncio.Event] = {}
    reached, release = asyncio.Event(), asyncio.Event()
    original = Operation.commit

    async def commit(self: Operation, decide: Any = None) -> None:
        # Each turn's first speaker stage: the first turn's is held until the second is
        # queued, the second's (the queued turn's) until the test has watched its request wait.
        await original(self, decide)
        if self.operation_id not in held and 0 in _parts(self):
            held[self.operation_id] = asyncio.Event()
            if len(held) == 2:
                reached.set()
            await (held[self.operation_id] if len(held) == 1 else release).wait()

    monkeypatch.setattr(Operation, "commit", commit)
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine, turn_concurrency="queue")
        _script(stub)
        first = asyncio.create_task(respond(client, story, _three(ids), {KEY: "h-1"}))
        for _ in range(1200):
            if held:
                break
            await asyncio.sleep(0.05)
        second = asyncio.create_task(respond(client, story, _three(ids, "Next?"), {KEY: "h-2"}))
        for _ in range(1200):
            queued = await rows(
                engine,
                "SELECT count(*) AS n FROM operations WHERE story_id = :s AND status = 'queued'",
                s=story,
            )
            if queued[0].n:
                break
            await asyncio.sleep(0.05)
        assert queued[0].n == 1
        (first_op,) = held
        held[first_op].set()
        one = await asyncio.wait_for(first, 60)
        await asyncio.wait_for(reached.wait(), 60)
        # The queued turn committed its first stage (its operation is ``committed``) and is
        # held there, longer than the grace: its blocking request is still waiting.
        op = await _turn_op(engine, story)
        assert (op.status, op.turn_stage) == ("committed", "intent_committed")
        await asyncio.sleep(0.5)
        early = second.done()
        release.set()
        two = await asyncio.wait_for(second, 60)
    assert not early, two.text  # #1139: it was answered a reference at the first stage
    assert one.status_code == 200, one.text
    assert two.status_code == 200, two.text
    assert "reference" not in two.json()
    assert two.json()["turn"] == one.json()["turn"] + 1
    assert two.json()["timeline_revision"] == one.json()["timeline_revision"] + 5
    assert "incomplete" not in two.json()


# -- failure after stage k ------------------------------------------------------------------------


async def test_m12_1113_deadline(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        before = await sp.revision(engine, story)
        _script(stub)
        expired = TurnBudget.expired
        with _after_stage(monkeypatch, 0, hold=False) as (reached, _):
            monkeypatch.setattr(
                TurnBudget, "expired", lambda self: reached.is_set() or expired(self)
            )
            answer = await respond(client, story, _three(ids), {KEY: "d-1"})
        monkeypatch.setattr(TurnBudget, "expired", expired)
        assert answer.status_code == 200, answer.text
        found = answer.json()
        assert found["incomplete"] == {"reason": "deadline", "delivered": [ids["Bobby"]]}
        assert BOBBY in found["message"]["text"]
        texts = [b["text"] for b in found["beats"]]
        assert BOBBY in texts
        assert JENNI not in texts
        assert DOT not in texts
        # The later primaries were never rendered.
        assert ms.render_prompts(stub, "Jenni") == []
        assert ms.render_prompts(stub, "Dot") == []
        op = await _turn_op(engine, story)
        assert op.turn_stage == "abandoned"
        assert [(e["stage"], e["status"]) for e in op.stage_log] == [
            (SPEAKER, "done"),
            ("incomplete", "deadline"),
            ("response", "done"),
        ]
        assert await sp.revision(engine, story) == before + 1
        assert await _holder(engine, story) is None
        view = await client.get(f"/operations/{op.operation_id}", headers=READ)
        assert [(s["name"], s["status"]) for s in view.json()["stages"]] == [
            (SPEAKER, "done"),
            ("completion", "skipped"),
            ("settlement", "skipped"),
            ("response", "done"),
        ]
        summary, texts = await _history(client, story, op.narrative_turn)
        assert summary["incomplete"] is True
        assert summary["message"] is None
        assert BOBBY in texts
        assert JENNI not in texts
        # A same-key retry replays the answer; nothing renders again.
        stub.calls.clear()
        again = await respond(client, story, _three(ids), {KEY: "d-1"})
        assert again.status_code == 200, again.text
        assert again.json()["incomplete"] == found["incomplete"]
        assert again.json()["message"] == found["message"]
        assert not [c for c in stub.calls if c.purpose == "generation"]
        # The next turn starts normally.
        _script(stub)
        nxt = await respond(client, story, _three(ids, "And now?"), {KEY: "d-2"})
        assert nxt.status_code == 200, nxt.text
        assert nxt.json()["turn"] == op.narrative_turn + 1
        assert "incomplete" not in nxt.json()


async def test_m12_1113_budget(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        before = await sp.revision(engine, story)
        _script(stub)
        affordable = TurnBudget.affordable
        with monkeypatch.context() as patched, _after_stage(patched, 0, hold=False) as (reached, _):
            # After stage 1 the call budget cannot afford another render.
            patched.setattr(
                TurnBudget,
                "affordable",
                lambda self, purpose, *, first: (
                    not (reached.is_set() and purpose == "generation")
                    and affordable(self, purpose, first=first)
                ),
            )
            answer = await respond(client, story, _three(ids), {KEY: "b-1"})
        assert answer.status_code == 200, answer.text
        found = answer.json()
        assert found["incomplete"] == {"reason": "budget", "delivered": [ids["Bobby"]]}
        texts = [b["text"] for b in found["beats"]]
        assert BOBBY in texts
        assert JENNI not in texts
        assert DOT not in texts
        # Never #1092's safe fallback line: the later primaries have no beat and no render call.
        later = {ids["Jenni"], ids["Dot"]}
        assert [b for b in found["beats"] if b.get("actor_character_id") in later] == []
        assert ms.render_prompts(stub, "Jenni") == []
        assert ms.render_prompts(stub, "Dot") == []
        # The committed stage is kept; the turn ended incomplete there with its slot free.
        op = await _turn_op(engine, story)
        assert op.turn_stage == "abandoned"
        assert [(e["stage"], e["status"]) for e in op.stage_log] == [
            (SPEAKER, "done"),
            ("incomplete", "budget"),
            ("response", "done"),
        ]
        kept = await rows(
            engine,
            "SELECT payload->>'text' AS text FROM events WHERE operation_id = :o "
            "AND type LIKE 'beat_%'",
            o=op.operation_id,
        )
        assert [k.text for k in kept] == [BOBBY]
        assert await sp.revision(engine, story) == before + 1
        assert await _holder(engine, story) is None
        # A same-key retry answers what was committed, rendering nothing.
        stub.calls.clear()
        again = await respond(client, story, _three(ids), {KEY: "b-1"})
        assert again.status_code == 200, again.text
        assert again.json()["incomplete"] == found["incomplete"]
        assert again.json()["message"] == found["message"]
        assert [b["text"] for b in again.json()["beats"]] == texts
        assert not [c for c in stub.calls if c.purpose == "generation"]


async def test_m12_1113_model_failure_retry(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script(stub)
        with _after_stage(monkeypatch, 0, hold=False) as (reached, _):
            stub.fault_hook = lambda purpose: (
                "http_401" if reached.is_set() and purpose == "generation" else None
            )
            failed = await respond(client, story, _three(ids), {KEY: "m-1"})
        stub.fault_hook = None
        assert failed.status_code >= 500, failed.text
        op = await _turn_op(engine, story)
        assert op.turn_stage == "abandoned"
        assert [e["stage"] for e in op.stage_log] == [SPEAKER, "incomplete"]
        reason = op.stage_log[-1]["status"]
        assert reason == failed.json()["error"]["code"]
        assert await _holder(engine, story) is None
        # The retry answers what was committed and the turn's state, rendering nothing.
        stub.calls.clear()
        again = await respond(client, story, _three(ids), {KEY: "m-1"})
        assert again.status_code == 200, again.text
        found = again.json()
        assert found["incomplete"] == {"reason": reason, "delivered": [ids["Bobby"]]}
        assert [b["text"] for b in found["beats"] if b["text"] == BOBBY] == [BOBBY]
        assert found["timeline_revision"] == op.timeline_revision
        assert not [c for c in stub.calls if c.purpose == "generation"]
        op = await _turn_op(engine, story)
        assert [e["stage"] for e in op.stage_log] == [SPEAKER, "incomplete", "response"]
        # And again: the stored answer.
        third = await respond(client, story, _three(ids), {KEY: "m-1"})
        assert third.status_code == 200, third.text
        assert third.json()["incomplete"] == found["incomplete"]


async def test_m12_1113_control_action(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script(stub)
        with _after_stage(monkeypatch, 0) as (reached, release):
            playing = asyncio.create_task(respond(client, story, _three(ids), {KEY: "c-1"}))
            await asyncio.wait_for(reached.wait(), 60)
            op = await _turn_op(engine, story)
            truncated = await client.post(
                f"/stories/{story}/truncate",
                json={"to_turn": op.narrative_turn - 1},
                headers=WRITE,
            )
            assert truncated.status_code == 200, truncated.text
            release.set()
            answer = await asyncio.wait_for(playing, 60)
        assert answer.status_code == 409, answer.text
        assert answer.json()["error"]["code"] == "timeline_changed"
        op = await _turn_op(engine, story)
        # The discard ended the turn at its committed stage; nothing it committed is removed.
        assert op.turn_stage == "abandoned"
        assert [e["stage"] for e in op.stage_log] == [SPEAKER]
        kept = await rows(
            engine,
            "SELECT type FROM events WHERE operation_id = :o AND type LIKE 'beat_%'",
            o=op.operation_id,
        )
        assert len(kept) == 1
        assert ms.render_prompts(stub, "Dot") == []
        assert await _holder(engine, story) is None
        # The next turn starts normally.
        _script(stub)
        nxt = await respond(client, story, _three(ids, "Again?"), {KEY: "c-2"})
        assert nxt.status_code == 200, nxt.text


async def test_m12_1113_interrupted(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script(stub)
        with _after_stage(monkeypatch, 0) as (reached, _):
            playing = asyncio.create_task(respond(client, story, _three(ids), {KEY: "i-1"}))
            await asyncio.wait_for(reached.wait(), 60)
            playing.cancel()  # the request's process goes away after stage 1
            with contextlib.suppress(asyncio.CancelledError):
                await playing
        op = await _turn_op(engine, story)
        assert op.turn_stage == "intent_committed"
        # A dead process renews nothing: its key's and its slot's leases run out.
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
        again = await respond(client, story, _three(ids), {KEY: "i-1"})
        assert again.status_code == 200, again.text
        found = again.json()
        assert found["incomplete"] == {"reason": "interrupted", "delivered": [ids["Bobby"]]}
        assert not [c for c in stub.calls if c.purpose == "generation"]
        op = await _turn_op(engine, story)
        assert op.turn_stage == "abandoned"
        assert [(e["stage"], e["status"]) for e in op.stage_log] == [
            (SPEAKER, "done"),
            ("incomplete", "interrupted"),
            ("response", "done"),
        ]
        assert await _holder(engine, story) is None


# -- a rebase regenerates from the stage --------------------------------------------------------


async def test_m12_1113_rebase(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    calls: list[RevalidationState] = []

    def touched_at_stage_two(state: RevalidationState) -> Any:
        calls.append(state)
        if len(calls) == 2:  # stage 2's first commit: its read set touched meanwhile
            return Regenerate(reason="read_set_touched", touched=("canon",))
        return original_decide(state)

    monkeypatch.setattr(pipeline, "revalidation_decide", touched_at_stage_two)
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        before = await sp.revision(engine, story)
        _script(stub)
        answer = await respond(client, story, _three(ids), {KEY: "r-1"})
        assert answer.status_code == 200, answer.text
        assert len(ms.render_prompts(stub, "Bobby")) == 1  # committed: never re-rendered
        assert len(ms.render_prompts(stub, "Jenni")) == 2  # regenerated from its stage
        assert len(ms.render_prompts(stub, "Dot")) == 1
        op = await _turn_op(engine, story)
        assert _stages(op)[:3] == [
            (SPEAKER, ids["Bobby"]),
            (SPEAKER, ids["Jenni"]),
            (SPEAKER, ids["Dot"]),
        ]
        assert [e["revision"] for e in op.stage_log][:4] == [
            before + 1,
            before + 2,
            before + 3,
            before + 4,
        ]
        assert any(a.get("reason") == "read_set_touched" for a in op.attempts)
        texts = [b["text"] for b in answer.json()["beats"]]
        assert [t for t in texts if t in (BOBBY, JENNI, DOT)] == [BOBBY, JENNI, DOT]


async def test_m12_1113_rebase_speculating(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    calls: list[RevalidationState] = []

    def touched_at_stage_two(state: RevalidationState) -> Any:
        calls.append(state)
        if len(calls) == 2:  # stage 2's first commit: its read set touched meanwhile
            return Regenerate(reason="read_set_touched", touched=("canon",))
        return original_decide(state)

    merged: list[tuple[Any, bool]] = []
    merge_calls = speculation.merge_calls

    def merging(budget: TurnBudget, spec: Any, *, adopted: bool) -> None:
        merge_calls(budget, spec, adopted=adopted)
        merged.append((spec, adopted))

    monkeypatch.setattr(pipeline, "revalidation_decide", touched_at_stage_two)
    monkeypatch.setattr(speculation, "merge_calls", merging)
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine, speculate="on")
        _script(stub)
        answer = await respond(client, story, _three(ids), {KEY: "rs-1"})
        assert answer.status_code == 200, answer.text
        assert len(ms.render_prompts(stub, "Bobby")) == 1
        op = await _turn_op(engine, story)
        assert _stages(op)[:3] == [
            (SPEAKER, ids["Bobby"]),
            (SPEAKER, ids["Jenni"]),
            (SPEAKER, ids["Dot"]),
        ]
        # Jenni's speculation adopted; Dot's, pending when stage 2's commit asked for the
        # rebase, discarded with that attempt; the regenerated attempt's own one for Dot
        # adopted (never the stale one).
        assert [(s.primary_id, a) for s, a in merged] == [
            (ids["Jenni"], True),
            (ids["Dot"], False),
            (ids["Dot"], True),
        ]
        assert merged[1][0] is not merged[2][0]
        report = await turn_report(engine, story)
        assert report["multi"]["speculation"]["started"] == 1
        assert report["multi"]["speculation"]["adopted"] == 1
        texts = [b["text"] for b in answer.json()["beats"]]
        assert [t for t in texts if t in (BOBBY, JENNI, DOT)] == [BOBBY, JENNI, DOT]


# -- ADR-239: a synchronous provider's effects ----------------------------------------------------


async def test_m12_1113_synchronous_refused(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, cal, _, _ = await sp.sync_story(client, engine, epistrel)
        patched = await client.patch(
            f"/stories/{story}/settings", json={"delivery": "progressive"}, headers=WRITE
        )
        assert patched.status_code == 200, patched.text
        sp.script_purchase(stub, cal)
        refused = await sp.buy(client, story, cal)
        assert refused.status_code == 422, refused.text
        error = refused.json()["error"]
        assert error["code"] == "validation_error"
        assert error["details"]["reason"] == "delivery_effects_conflict"
        assert not [c for c in stub.calls if c.purpose == "generation"]
        # Complement: under whole the purchase is a staged turn, as before.
        patched = await client.patch(
            f"/stories/{story}/settings", json={"delivery": "whole"}, headers=WRITE
        )
        assert patched.status_code == 200, patched.text
        sp.script_purchase(stub, cal)
        played = await sp.buy(client, story, cal)
        assert played.status_code == 200, played.text
        assert await sp.stage_names(engine, story) == [
            "intent",
            "claim",
            "outcome",
            "completion",
            "response",
        ]
