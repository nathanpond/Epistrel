"""#1114 (ADR-241; FR-EXT-16, FR-RESP-1, NFR-PERF-7): under ``delivery = progressive`` the
epistemic work no delivered text depends on runs after the last delivery, as the turn's
``settlement`` stage, inside the story's held slot.

The scenario is S-TESTIMONY's (``tests/scenario/test_s_testimony.py``): Jenni tells the parlor
that Olivia sent the parcel; Bobby (her friend) and Marcus (who saw otherwise) are adjudicated
(``belief_adjudication``), the others get speech acts and exposures. The polish pass is off, so
a ``whole`` turn and a ``progressive`` one make the same calls (ADR-236: a progressive turn is
never polished).

- ``test_m12_1114_equivalence``: on two fresh databases the same turn under ``whole`` and under
  ``progressive`` leaves the same beliefs, belief transitions, exposures, memories, utterances,
  facts, propositions, promissory ledger, thunks and dependency edges, the same turn events
  (their timeline revisions masked: the progressive turn bumps once per stage, ADR-236), the same
  ``budget.used_by_kind`` and the same model calls in the same order. The progressive turn
  logs ``speaker``, ``completion``, ``settlement`` and ``response``; complement: the whole turn
  logs no stage.
- ``test_m12_1114_budget_tight``: under a call cap that leaves the testimony unfunded
  (``testimony_defaulted``), ``budget.used_by_kind`` and the degradation are identical in both
  modes (deferral changes no budget decision).
- ``test_m12_1114_settlement_failure``: a failure in the settlement's ``belief_adjudication``
  step after delivery leaves the turn's delivered beats and message committed; the turn is
  ``completed`` with a ``settlement`` stage ``failed`` (``reason: failed``), its degradation
  ``settlement_incomplete`` (in the response, the turn report and ``GET /operations/{id}``,
  with its ``model_calls``, ``budget`` and ``elapsed_ms``), no testimony belief and no
  utterance written, and its slot free. The next turn runs and reports
  ``prior_settlement_incomplete``; complement: the turn after it (whose turn settled) does not.
  Complement: a ``belief_adjudication`` model fault is no settlement failure: the turn settles,
  degraded ``adjudication_unavailable``.
- ``test_m12_1114_settlement_failure_repairs`` (#1147): a delivered stage whose claim ran the
  repair ladder and was dropped (Jenni says she is seventy, against her canon 64, her
  regeneration still fails, and her other line drops the fallback), then a failed settlement:
  the turn report holds the stage's ``repairs`` entry and ``repair`` totals, and
  ``epistrel_repairs_total`` counts it once.
  Complement: the failed settlement of a turn with no repair records neither and counts
  nothing.
- ``test_m12_1114_queued_behind_settlement``: while the settlement runs (its adjudication
  held), the turn's completion is committed (history shows its message, not ``incomplete``),
  the slot is still held: under ``reject`` a second turn is 423 ``story_busy``; under ``queue``
  it waits in the queue and starts after the settlement committed (its first stage's revision is
  the settlement's plus one).
- ``test_m12_1114_same_key_retry_while_live`` (#1147): a same-key retry sent while the turn is
  still live (its settlement held) waits on it instead of starting a turn; once the settlement
  finishes, both answer the same turn and message, nothing renders twice, and the story has one
  turn operation.
- ``test_m12_1114_settlement_interrupted`` (#1152): the turn's process dies during its
  settlement (its request cancelled while the adjudication is held), after its completion. A
  same-key retry resumes it: the turn is closed ``completed`` with a ``settlement`` entry
  ``{status: failed, reason: interrupted}``, its slot free, nothing the settlement writes
  written; the retry answers the delivered turn with ``settlement_incomplete``, rendering
  nothing. Its turn report (``staged.interrupted_report``, ADR-247) and ``GET /operations/{id}``
  hold the degradation ``settlement_incomplete`` (cause ``interrupted``) and leave the model
  calls, the budget and the elapsed time ``null`` (unknown: the dead process held them). The
  next turn reports ``prior_settlement_incomplete``.
- ``test_m12_1114_settlement_discarded`` (#1147): a control action discarding the turn during
  its settlement (a truncation while the adjudication is held) refuses the settlement's commit
  and the turn is no longer unfinished (``close_unsettled`` answers ``False``): the request is
  409 ``timeline_changed``, the turn stays ``abandoned`` with no ``settlement`` entry and no
  report, nothing the settlement writes is written, the slot is free, and the next turn runs
  without ``prior_settlement_incomplete``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from prometheus_client import REGISTRY
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.db import make_engine
from epistrel.core.profiles.story import ProfileOverridesPatch, set_overrides
from epistrel.core.propositions.model import Interval, Polarity, Proposition
from epistrel.core.propositions.vocabulary import FRIEND_OF
from epistrel.orchestrator.epistemic import adjudicate
from epistrel.testing.determinism import differences, state
from tests import perception_support as ps
from tests import staged_support as sp
from tests import takeback_support
from tests import testimony_support as ts
from tests.auth_support import auth_settings
from tests.conformance.conftest import migrated_database
from tests.determinism.test_determinism import masked
from tests.event_support import execute_in_tx, rows
from tests.idempotency_support import KEY
from tests.respond_support import body, respond, respond_client
from tests.story_support import READ, WRITE
from tests.structured_turn_support import age_fact, beat, claim, render, turn_report

pytestmark = pytest.mark.integration

NAMES = ("Wren", "Jenni", "Bobby", "Marcus", "Sarah", "Kid")
EPISTEMIC = (
    "beliefs",
    "belief_transitions",
    "belief_state",
    "nested_belief_state",
    "exposures",
    "divergences",
    "memories",
    "utterances",
    "facts",
    "propositions",
    "promissory_ledger",
    "thunks",
    "dependency_edges",
)
"""The tables the settlement writes: beliefs, memories and the ledger."""
REVISIONS = ("timeline_revision", "base_revision")


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def _assertion() -> str:
    return render(
        beat(
            "say",
            ts.claim_line(ts.PARCEL),
            intent="sincere",
            propositions=[claim("Olivia", "sent", ts.PARCEL)],
        )
    )


async def _setup(
    client: Any,
    engine: AsyncEngine,
    delivery: str,
    *,
    model_calls: int | None = None,
    **story: Any,
) -> tuple[str, dict[str, str]]:
    """S-TESTIMONY's parlor (testimony ``model``), the polish off, under ``delivery``."""
    found, ids, things = await ts.room(client, engine, *NAMES, away=("Sarah",), item=ts.PARCEL)
    overrides: dict[str, Any] = {
        "character_knowledge": {"partitions": True, "testimony": "model", "lazy_resolution": True},
        "perception": {"level": "full"},
        "repair": {"polish": {"enabled": False}},
    }
    if model_calls is not None:
        overrides["budgets"] = {"model_calls": model_calls}
    takeback_support.overridden(found, overrides)
    await set_overrides(
        engine,
        found,
        ProfileOverridesPatch(settings=overrides, ignore_warnings=True),
        principal="p-author",
        facts=ps.NO_FACTS,
    )
    await ps._author(
        engine,
        found,
        Proposition(
            subject_id=ids["Bobby"],
            predicate_id=FRIEND_OF,
            object_id=ids["Jenni"],
            valid_time=Interval.of(None, None),
        ),
    )
    await ts.make_minor(engine, ids["Kid"])
    await ts.observed(engine, found, ids["Marcus"], ts.sent(things, Polarity.NEGATED))
    patched = await client.patch(
        f"/stories/{found}/settings", json={"delivery": delivery, **story}, headers=WRITE
    )
    assert patched.status_code == 200, patched.text
    return found, ids


def _script(stub: Any) -> None:
    stub.reset()
    stub.when("Marcus (trust", ts.adjudicated("accept", 0.95), purpose="belief_adjudication")
    stub.script("generation", [_assertion()])
    stub.script("salience_detection", [ts.salient_say(2, ts.claim_line(ts.PARCEL), ts.PARCEL)])


def _quiet(stub: Any) -> None:
    """A later turn: Jenni nods (nothing to adjudicate)."""
    stub.reset()
    stub.script("generation", [render(beat("do", "Jenni nods."))])


async def _turn_op(engine: AsyncEngine, story: str, turn: int | None = None) -> Any:
    found = await rows(
        engine,
        "SELECT operation_id, status::text AS status, turn_stage::text AS turn_stage, "
        "narrative_turn, timeline_revision, stage_log, turn_report FROM operations "
        "WHERE story_id = :s AND kind = 'turn' AND status <> 'queued' "
        "AND (CAST(:t AS integer) IS NULL OR narrative_turn = :t) "
        "ORDER BY narrative_turn DESC, turn_variant DESC LIMIT 1",
        s=story,
        t=turn,
    )
    return found[0]


def _stages(op: Any) -> list[tuple[str, str]]:
    return [(e["stage"], e["status"]) for e in op.stage_log or []]


def _calls(stub: Any) -> list[tuple[str, str | None]]:
    return [(c.purpose, c.response_schema) for c in stub.calls]


def _unrevised(found: Any) -> Any:
    """A normalised state's rows with their timeline revisions dropped (ADR-236: a progressive
    turn's stages each bump the revision)."""
    if isinstance(found, dict):
        return {k: _unrevised(v) for k, v in found.items() if k not in REVISIONS}
    if isinstance(found, list):
        return [_unrevised(v) for v in found]
    return found


def _turn_events(found: Any) -> Any:
    """The turn's events (the story's setup differs by the ``delivery`` patch's
    ``config_changed``), their story-wide ``seq`` and revisions masked."""
    turn = [
        {k: v for k, v in e.items() if k != "seq"}
        for e in found["events"]
        if e.get("narrative_turn") is not None
    ]
    assert turn
    return masked({"events": _unrevised(turn)})


async def _play_fresh(
    pg_url: str, delivery: str, *, model_calls: int | None = None
) -> tuple[Any, dict[str, Any], list[Any], Any]:
    """The turn on a fresh database under ``delivery``: its answer, its turn report, the model
    calls in order and the story state (normalised)."""
    with migrated_database(pg_url, f"epistrel_1114_{secrets.token_hex(4)}") as url:
        settings = auth_settings(url, model_adapter="stub")
        db = make_engine(settings)
        try:
            async with respond_client(settings, db) as (client, epistrel):
                stub = epistrel.models.stub
                story, ids = await _setup(client, db, delivery, model_calls=model_calls)
                _script(stub)
                answer = await respond(client, story, body(ids["Wren"], "What happened?"))
                assert answer.status_code == 200, answer.text
                report = await turn_report(db, story)
                op = await _turn_op(db, story)
                return (answer.json(), report, _calls(stub), (await state(db), op))
        finally:
            await db.dispose()


# -- equivalence ---------------------------------------------------------------------------------


async def test_m12_1114_equivalence(pg_url: str) -> None:
    """See the module docstring."""
    whole_answer, whole_report, whole_calls, (whole_state, whole_op) = await _play_fresh(
        pg_url, "whole"
    )
    prog_answer, prog_report, prog_calls, (prog_state, prog_op) = await _play_fresh(
        pg_url, "progressive"
    )
    # The scenario adjudicates, so the settlement has model work to defer.
    assert [p for p, _ in prog_calls].count("belief_adjudication") == 2
    assert prog_calls == whole_calls
    assert prog_report["budget"]["used_by_kind"] == whole_report["budget"]["used_by_kind"]
    assert prog_report["degradation"] == whole_report["degradation"]
    left, right = masked(whole_state), masked(prog_state)
    for table in ("beliefs", "belief_transitions", "memories", "utterances"):
        assert left[table], table  # the turn wrote what the comparison covers
    for table in EPISTEMIC:
        assert differences(left[table], right[table]) == [], table
    assert differences(_turn_events(whole_state), _turn_events(prog_state)) == []
    assert prog_answer["message"]["text"] == whole_answer["message"]["text"]
    assert _stages(prog_op) == [
        ("speaker", "done"),
        ("completion", "done"),
        ("settlement", "done"),
        ("response", "done"),
    ]
    # Complement: the whole turn commits once, with no stage.
    assert (whole_op.turn_stage, whole_op.stage_log) == (None, None)


async def test_m12_1114_budget_tight(pg_url: str) -> None:
    """See the module docstring."""
    _, roomy, _, _ = await _play_fresh(pg_url, "whole")
    # One call short of the turn's need: the testimony (optional work) goes unfunded.
    cap = roomy["budget"]["used"] - 1
    _, whole_report, whole_calls, _ = await _play_fresh(pg_url, "whole", model_calls=cap)
    _, prog_report, prog_calls, _ = await _play_fresh(pg_url, "progressive", model_calls=cap)
    assert "testimony_defaulted" in whole_report["degradation"]
    assert prog_report["budget"]["used_by_kind"] == whole_report["budget"]["used_by_kind"]
    assert prog_report["budget"]["used"] == whole_report["budget"]["used"]
    assert prog_report["degradation"] == whole_report["degradation"]
    assert prog_calls == whole_calls


# -- a failed settlement --------------------------------------------------------------------------


@contextmanager
def _failing_adjudication(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[int]]:
    """The settlement's ``belief_adjudication`` step fails (once) after its model calls."""
    original = adjudicate.adjudicate_turn
    failed: list[int] = []

    async def failing(*args: Any, **kwargs: Any) -> Any:
        found = await original(*args, **kwargs)
        if not failed:
            failed.append(1)
            raise RuntimeError("stub failure in belief_adjudication")
        return found

    monkeypatch.setattr(adjudicate, "adjudicate_turn", failing)
    try:
        yield failed
    finally:
        monkeypatch.setattr(adjudicate, "adjudicate_turn", original)


async def test_m12_1114_settlement_failure(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _setup(client, engine, "progressive")
        before = await sp.revision(engine, story)
        _script(stub)
        with _failing_adjudication(monkeypatch) as failed:
            answer = await respond(client, story, body(ids["Wren"], "What happened?"), {KEY: "f-1"})
        assert failed == [1]
        assert answer.status_code == 200, answer.text
        found = answer.json()
        assert "settlement_incomplete" in found["degradation"]
        assert ts.claim_line(ts.PARCEL) in found["message"]["text"]
        assert ts.claim_line(ts.PARCEL) in [b["text"] for b in found["beats"]]
        op = await _turn_op(engine, story)
        assert op.turn_stage == "completed"
        assert _stages(op) == [
            ("speaker", "done"),
            ("completion", "done"),
            ("settlement", "failed"),
            ("response", "done"),
        ]
        settlement = next(e for e in op.stage_log if e["stage"] == "settlement")
        assert settlement["reason"] == "failed"
        # The delivered stages stayed committed; the failed settlement moved no revision.
        assert await sp.revision(engine, story) == before + 2
        assert await _holder(engine, story) is None
        report = op.turn_report
        assert "settlement_incomplete" in report["degradation"]
        assert {"step": "settlement_incomplete", "cause": "failed"} in [
            {"step": d["step"], "cause": d["cause"]} for d in report["degradation_details"]
        ]
        # Nothing the settlement writes was written: no utterance, no testimony belief.
        utterances = await rows(
            engine, "SELECT count(*) AS n FROM utterances WHERE story_id = :s", s=story
        )
        assert utterances[0].n == 0
        assert ts.first_order(await ts.beliefs_of(engine, story, ids["Bobby"])) == []
        # GET /operations/{id}: the stages and the final counters.
        view = await client.get(f"/operations/{op.operation_id}", headers=READ)
        assert view.status_code == 200, view.text
        got = view.json()
        assert [(s["name"], s["status"]) for s in got["stages"]] == _stages(op)
        assert "settlement_incomplete" in got["degradation"]
        assert len(got["model_calls"]) == got["budget"]["used"] > 0
        assert isinstance(got["elapsed_ms"], int)
        # History shows the delivered turn complete.
        summary = await _summary(client, story, op.narrative_turn)
        assert "incomplete" not in summary
        assert summary["message"] is not None
        # The next turn runs without it, and says so.
        _quiet(stub)
        nxt = await respond(client, story, body(ids["Wren"], "And then?"), {KEY: "f-2"})
        assert nxt.status_code == 200, nxt.text
        assert "prior_settlement_incomplete" in nxt.json()["degradation"]
        assert _stages(await _turn_op(engine, story))[-2] == ("settlement", "done")
        # Complement: the turn after a settled one does not.
        _quiet(stub)
        third = await respond(client, story, body(ids["Wren"], "Well?"), {KEY: "f-3"})
        assert third.status_code == 200, third.text
        assert "prior_settlement_incomplete" not in third.json()["degradation"]
        # Complement: a model fault in the adjudication is degradation, not a failed settlement.
        story, ids = await _setup(client, engine, "progressive")
        _script(stub)
        stub.fault("belief_adjudication", "http_500", 20)
        faulted = await respond(client, story, body(ids["Wren"], "What happened?"))
        assert faulted.status_code == 200, faulted.text
        assert "settlement_incomplete" not in faulted.json()["degradation"]
        assert "adjudication_unavailable" in faulted.json()["degradation"]
        op = await _turn_op(engine, story)
        assert ("settlement", "done") in _stages(op)


async def _holder(engine: AsyncEngine, story: str) -> Any:
    found = await rows(engine, "SELECT in_flight_turn FROM stories WHERE id = :s", s=story)
    return found[0].in_flight_turn


async def _summary(client: Any, story: str, turn: int) -> dict[str, Any]:
    response = await client.get(
        f"/stories/{story}/history", params={"viewpoint": "omniscient"}, headers=READ
    )
    assert response.status_code == 200, response.text
    (summary,) = [t for t in response.json()["turns"] if t["turn"] == turn]
    return dict(summary)


SEVENTY = "I'm seventy, you know."


def _repairs_total() -> float:
    """``epistrel_repairs_total`` over every rung and class."""
    return sum(
        sample.value
        for metric in REGISTRY.collect()
        for sample in metric.samples
        if sample.name == "epistrel_repairs_total"
    )


async def test_m12_1114_settlement_failure_repairs(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _setup(client, engine, "progressive")
        await age_fact(engine, story, ids["Jenni"], 64)
        stub.reset()
        stub.when("Marcus (trust", ts.adjudicated("accept", 0.95), purpose="belief_adjudication")
        stub.script("salience_detection", [ts.salient_say(2, ts.claim_line(ts.PARCEL), ts.PARCEL)])
        stub.script(
            "generation",
            [
                render(
                    beat(
                        "say",
                        ts.claim_line(ts.PARCEL),
                        intent="sincere",
                        propositions=[claim("Olivia", "sent", ts.PARCEL)],
                    ),
                    beat("say", SEVENTY, intent="sincere", propositions=[claim("I", "age", "70")]),
                )
            ],
        )
        stub.when(
            "seventy",
            json.dumps({"text": "I'm 71.", "propositions": [claim("I", "age", "71")]}),
            purpose="regeneration",
        )
        before = _repairs_total()
        with _failing_adjudication(monkeypatch) as failed:
            answer = await respond(client, story, body(ids["Wren"], "What happened?"), {KEY: "r-1"})
        assert failed == [1]
        assert answer.status_code == 200, answer.text
        found = answer.json()
        assert "settlement_incomplete" in found["degradation"]
        assert "repair_dropped" in found["degradation"], found["degradation"]
        assert SEVENTY not in found["message"]["text"]
        op = await _turn_op(engine, story)
        assert ("settlement", "failed") in _stages(op)
        report = op.turn_report
        assert report["repairs"], report
        assert report["repair"]["dropped"] == 1, report["repair"]
        assert report["repair"]["regenerations"] == 1, report["repair"]
        assert _repairs_total() - before == len(report["repairs"]) == 1

        # Complement: a failed settlement with no repair records and counts none.
        story, ids = await _setup(client, engine, "progressive")
        _script(stub)
        before = _repairs_total()
        with _failing_adjudication(monkeypatch) as failed:
            answer = await respond(client, story, body(ids["Wren"], "What happened?"), {KEY: "r-2"})
        assert failed == [1]
        assert answer.status_code == 200, answer.text
        op = await _turn_op(engine, story)
        assert ("settlement", "failed") in _stages(op)
        assert "repairs" not in op.turn_report
        assert "repair" not in op.turn_report
        assert _repairs_total() == before


# -- the held slot ------------------------------------------------------------------------------


async def test_m12_1114_queued_behind_settlement(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        for concurrency in ("reject", "queue"):
            story, ids = await _setup(client, engine, "progressive", turn_concurrency=concurrency)
            _script(stub)
            latch = stub.hold("belief_adjudication")
            first = asyncio.create_task(
                respond(client, story, body(ids["Wren"], "What happened?"), {KEY: f"{story}-1"})
            )
            await asyncio.wait_for(latch.entered.wait(), 60)
            op = await _turn_op(engine, story)
            assert (op.status, op.turn_stage) == ("committed", "intent_committed")
            assert _stages(op) == [("speaker", "done"), ("completion", "done")]
            assert await _holder(engine, story) == op.operation_id
            summary = await _summary(client, story, op.narrative_turn)
            assert summary["message"] is not None
            assert "incomplete" not in summary
            view = await client.get(f"/operations/{op.operation_id}", headers=READ)
            assert view.json()["degradation"] is None  # no report before the settlement
            assert [(s["name"], s["status"]) for s in view.json()["stages"]][-2:] == [
                ("settlement", "running"),
                ("response", "pending"),
            ]
            if concurrency == "reject":
                busy = await respond(client, story, body(ids["Wren"], "Wait."), {KEY: "b"})
                assert busy.status_code == 423, busy.text
                assert busy.json()["error"]["details"]["operation_id"] == op.operation_id
                latch.release()
                one = await asyncio.wait_for(first, 60)
                assert one.status_code == 200, one.text
                continue
            second = asyncio.create_task(
                respond(client, story, body(ids["Wren"], "And then?"), {KEY: f"{story}-2"})
            )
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
            stub.script("generation", [render(beat("do", "Jenni nods."))])
            latch.release()
            one = await asyncio.wait_for(first, 60)
            two = await asyncio.wait_for(second, 60)
            assert one.status_code == 200, one.text
            assert two.status_code == 200, two.text
            assert two.json()["turn"] == one.json()["turn"] + 1
            settled = await _turn_op(engine, story, one.json()["turn"])
            entry = next(e for e in settled.stage_log if e["stage"] == "settlement")
            later = await _turn_op(engine, story, two.json()["turn"])
            assert later.stage_log[0]["revision"] == entry["revision"] + 1


async def test_m12_1114_same_key_retry_while_live(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _setup(client, engine, "progressive")
        _script(stub)
        latch = stub.hold("belief_adjudication")
        key = {KEY: f"{story}-live"}
        first = asyncio.create_task(
            respond(client, story, body(ids["Wren"], "What happened?"), key)
        )
        await asyncio.wait_for(latch.entered.wait(), 60)
        renders = [c for c in _calls(stub) if c[0] == "generation"]
        again = asyncio.create_task(
            respond(client, story, body(ids["Wren"], "What happened?"), key)
        )
        await asyncio.sleep(0.5)
        assert not again.done()  # the retry waits on the live call, it does not start a turn
        latch.release()
        one = await asyncio.wait_for(first, 60)
        two = await asyncio.wait_for(again, 60)
        assert one.status_code == 200, one.text
        assert two.status_code == 200, two.text
        assert two.json()["turn"] == one.json()["turn"]
        assert two.json()["message"] == one.json()["message"]
        assert [c for c in _calls(stub) if c[0] == "generation"] == renders
        ops = await rows(
            engine,
            "SELECT count(*) AS n FROM operations WHERE story_id = :s AND kind = 'turn'",
            s=story,
        )
        assert ops[0].n == 1


# -- a settlement that did not finish -----------------------------------------------------------


async def test_m12_1114_settlement_interrupted(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _setup(client, engine, "progressive")
        before = await sp.revision(engine, story)
        _script(stub)
        latch = stub.hold("belief_adjudication")
        playing = asyncio.create_task(
            respond(client, story, body(ids["Wren"], "What happened?"), {KEY: "x-1"})
        )
        await asyncio.wait_for(latch.entered.wait(), 60)
        playing.cancel()  # the turn's process goes away during its settlement
        with contextlib.suppress(asyncio.CancelledError):
            await playing
        latch.release()
        op = await _turn_op(engine, story)
        assert (op.status, op.turn_stage) == ("committed", "intent_committed")
        assert _stages(op) == [("speaker", "done"), ("completion", "done")]
        # A dead process renews nothing: its key's and its slot's leases run out.
        await execute_in_tx(
            engine,
            ("UPDATE idempotency_keys SET lease_until = now() WHERE key = :k", {"k": "x-1"}),
            (
                "UPDATE stories SET in_flight_lease_until = now() "
                "WHERE id = :s AND in_flight_turn IS NOT NULL",
                {"s": story},
            ),
        )
        stub.calls.clear()
        again = await respond(client, story, body(ids["Wren"], "What happened?"), {KEY: "x-1"})
        assert again.status_code == 200, again.text
        found = again.json()
        assert "incomplete" not in found
        assert ts.claim_line(ts.PARCEL) in found["message"]["text"]
        assert found["degradation"] == ["settlement_incomplete"]
        assert found["degradation_details"] == [
            {"step": "settlement_incomplete", "cause": "interrupted"}
        ]
        assert stub.calls == []  # nothing rendered or adjudicated again
        op = await _turn_op(engine, story)
        assert op.turn_stage == "completed"
        assert _stages(op) == [
            ("speaker", "done"),
            ("completion", "done"),
            ("settlement", "failed"),
            ("response", "done"),
        ]
        settlement = next(e for e in op.stage_log if e["stage"] == "settlement")
        assert settlement["reason"] == "interrupted"
        assert await sp.revision(engine, story) == before + 2
        assert await _holder(engine, story) is None
        # The turn report: the degradation, and the counters the dead process held unknown.
        report = op.turn_report
        assert report["degradation"] == ["settlement_incomplete"]
        assert report["degradation_details"] == [
            {"step": "settlement_incomplete", "cause": "interrupted"}
        ]
        assert {k: report[k] for k in ("model_calls", "call_counts", "budget", "elapsed_ms")} == {
            "model_calls": None,
            "call_counts": None,
            "budget": None,
            "elapsed_ms": None,
        }
        view = await client.get(f"/operations/{op.operation_id}", headers=READ)
        assert view.status_code == 200, view.text
        got = view.json()
        assert [(s["name"], s["status"]) for s in got["stages"]] == _stages(op)
        assert got["degradation"] == ["settlement_incomplete"]
        assert (got["model_calls"], got["budget"], got["elapsed_ms"]) == (None, None, None)
        # Nothing the settlement writes was written.
        utterances = await rows(
            engine, "SELECT count(*) AS n FROM utterances WHERE story_id = :s", s=story
        )
        assert utterances[0].n == 0
        assert ts.first_order(await ts.beliefs_of(engine, story, ids["Bobby"])) == []
        summary = await _summary(client, story, op.narrative_turn)
        assert "incomplete" not in summary
        assert summary["message"] is not None
        # The next turn runs without it, and says so.
        _quiet(stub)
        nxt = await respond(client, story, body(ids["Wren"], "And then?"), {KEY: "x-2"})
        assert nxt.status_code == 200, nxt.text
        assert "prior_settlement_incomplete" in nxt.json()["degradation"]


async def test_m12_1114_settlement_discarded(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _setup(client, engine, "progressive")
        _script(stub)
        latch = stub.hold("belief_adjudication")
        playing = asyncio.create_task(
            respond(client, story, body(ids["Wren"], "What happened?"), {KEY: "t-1"})
        )
        await asyncio.wait_for(latch.entered.wait(), 60)
        op = await _turn_op(engine, story)
        assert _stages(op) == [("speaker", "done"), ("completion", "done")]
        truncated = await client.post(
            f"/stories/{story}/truncate",
            json={"to_turn": op.narrative_turn - 1},
            headers=WRITE,
        )
        assert truncated.status_code == 200, truncated.text
        latch.release()
        answer = await asyncio.wait_for(playing, 60)
        assert answer.status_code == 409, answer.text
        assert answer.json()["error"]["code"] == "timeline_changed"
        op = await _turn_op(engine, story, op.narrative_turn)
        assert op.turn_stage == "abandoned"
        assert _stages(op) == [("speaker", "done"), ("completion", "done")]
        assert op.turn_report is None or "model_calls" not in op.turn_report
        utterances = await rows(
            engine, "SELECT count(*) AS n FROM utterances WHERE story_id = :s", s=story
        )
        assert utterances[0].n == 0
        assert await _holder(engine, story) is None
        # The next turn runs; no settlement failed, so it reports none.
        _quiet(stub)
        nxt = await respond(client, story, body(ids["Wren"], "Again?"), {KEY: "t-2"})
        assert nxt.status_code == 200, nxt.text
        assert "prior_settlement_incomplete" not in nxt.json()["degradation"]
