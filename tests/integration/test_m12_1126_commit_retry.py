"""A turn whose commit transaction Postgres rolls back for a conflict is committed by one retry
(#1126, ADR-276; FR-CONC-2, FR-CONC-4, FR-STORE-5, NFR-REL-1).

Before #1126 a deadlock (40P01) or a serialization failure (40001) in a turn's commit reached
the consumer as 503 ``database_unavailable`` (``reason: conflict``, #1124, ADR-229), after every
paid model call of the turn. Now ``Operation.commit`` runs the transaction again, once, over the
same staged events and commit steps, under the same operation id: no model call is made again.

These run on a real Postgres, at the core (``Operation``) and through the REST ``respond`` path:

- **One conflict, one commit.** A turn whose first attempt is rolled back (a real deadlock the
  test forms against the commit's story lock, or an injected 40001) commits once: one operation,
  its events written once with dense ``seq``, one revalidation attempt recorded, a commit step's
  Python-side change made once (``on_commit_retry``), the retry logged with ids and the SQLSTATE
  only (invariant 3) and counted. Through ``respond``: 200, the same answer, turn report and
  model calls as the same turn with no conflict.
- **Two conflicts.** The retry's conflict is raised as the first would have been: 503
  ``database_unavailable`` with ``reason: conflict``, nothing written, the operation ``failed``,
  no third attempt.
- **Only turns.** Any other operation's conflict is raised at once, its commit steps run once.
- **The retry starts from what the rollback left.** A revision another transaction committed
  between the attempts is the one the retry builds on: the stage entries carry the revision
  the retry leaves, not the rolled-back attempt's. Its revalidation sees the operation
  unpositioned; the structured read set, the turn memo and the predicate registry cache drop
  what the attempt recorded and keep what generation did; a result the rolled-back attempt
  stored for the idempotent call is not taken for stored.
- **A continuation keeps its turn.** A staged (#212) or progressive (#1113) turn's later stage
  whose commit is retried stays at the turn's position; through ``respond``, a progressive
  turn's second speaker stage retried leaves the same stage log, revisions and beats as with
  no conflict.
- **Not retried:** a lock timeout (423 ``story_busy``, #472) is raised at once.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
import pytest
from prometheus_client import REGISTRY
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from epistrel.config import Settings
from epistrel.core import idempotency, turn_memo
from epistrel.core.concurrency import decide
from epistrel.core.enums import OperationKind, Provenance, StagedTurnStage
from epistrel.core.errors import StoryBusy
from epistrel.core.events import operation as operation_module
from epistrel.core.events.operation import Operation
from epistrel.core.propositions import registry as predicate_registry
from epistrel.core.readset import QueryKey, StructuredReadSet
from epistrel.observability import metrics
from epistrel.orchestrator.structured import pipeline
from epistrel.testing import crash
from tests import multi_support as ms
from tests import perception_support as ps
from tests import staged_support as sp
from tests.auth_support import auth_settings
from tests.event_support import new_story, play_turn, rows
from tests.idempotency_support import KEY
from tests.respond_support import body, respond, respond_client
from tests.story_support import WRITE
from tests.structured_turn_support import beat, render, structured_story, turn_report

pytestmark = pytest.mark.integration

DEADLOCK = "40P01"
SERIALIZATION_FAILURE = "40001"
REASONS = {DEADLOCK: "deadlock", SERIALIZATION_FAILURE: "serialization_failure"}
PARTNER_LOCK = 0x1126_0001
"""The advisory lock the deadlock partner holds while the commit waits on it."""
SAID = "The secret word is marmalade."
REPLY = "Ada whispers that the cellar door is unlocked."
PROBE = "commit_retry_probe"


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def _retries(reason: str, outcome: str) -> float:
    return (
        REGISTRY.get_sample_value(
            "epistrel_commit_retries_total", {"reason": reason, "outcome": outcome}
        )
        or 0.0
    )


def _probes() -> float:
    return REGISTRY.get_sample_value("epistrel_turn_degradation_total", {"step": PROBE}) or 0.0


def _conflict(sqlstate: str) -> OperationalError:
    """What SQLAlchemy raises when Postgres rolls a statement's transaction back."""
    error = (
        psycopg.errors.DeadlockDetected("deadlock detected")
        if sqlstate == DEADLOCK
        else psycopg.errors.SerializationFailure("could not serialize access")
    )
    return OperationalError("UPDATE stories", {}, error)


async def _waiting_on_a_lock(engine: AsyncEngine, pid: int) -> None:
    """Until backend ``pid`` waits on a lock (bounded: 10 s)."""
    async with engine.connect() as watch:
        for _ in range(200):
            waiting = await watch.scalar(
                text("SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid = :p"),
                {"p": pid},
            )
            if waiting:
                return
            await watch.rollback()
            await asyncio.sleep(0.05)
    raise AssertionError("the statement never waited on a lock")


class Conflicts:
    """A turn hook (run in every turn commit attempt, after the operation is finalised, so the
    whole attempt's work is done when it fails) that rolls the first ``times`` attempts back:
    with a real deadlock (``real``: a partner transaction holds an advisory lock the commit
    then waits on, and asks for the story row the commit holds; Postgres aborts the commit,
    whose deadlock check runs first), else by raising the conflict ``sqlstate``. ``on``
    (0-based) skips the turn commits before it."""

    def __init__(
        self,
        engine: AsyncEngine,
        sqlstate: str = DEADLOCK,
        *,
        times: int = 1,
        real: bool = False,
        on: int = 0,
    ) -> None:
        self.engine = engine
        self.sqlstate = sqlstate
        self.times = times
        self.real = real
        self.skip = on
        self.calls = 0
        self.partners: list[asyncio.Task[None]] = []

    async def __call__(
        self, conn: AsyncConnection, story_id: str, turn: int, made_dormant: tuple[str, ...]
    ) -> None:
        self.calls += 1
        if self.skip > 0:
            self.skip -= 1
            return
        if self.times == 0:
            return
        self.times -= 1
        if not self.real:
            raise _conflict(self.sqlstate)
        partner = await self.engine.connect()
        await partner.begin()
        superuser = await partner.scalar(text("SELECT current_setting('is_superuser')")) == "on"
        await partner.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PARTNER_LOCK})
        if superuser:
            # Postgres aborts the backend whose deadlock check finds the cycle: the partner's
            # check is put off, so the commit's (``deadlock_timeout`` after it starts waiting,
            # with the partner already waiting) is the one that does.
            await partner.execute(text("SET LOCAL deadlock_timeout = '60s'"))
        pid = int(await conn.scalar(text("SELECT pg_backend_pid()")) or 0)
        partner_pid = int(await partner.scalar(text("SELECT pg_backend_pid()")) or 0)

        async def ask_for_the_story() -> None:
            try:
                if not superuser:
                    await _waiting_on_a_lock(self.engine, pid)
                await partner.execute(
                    text("SELECT 1 FROM stories WHERE id = :s FOR UPDATE"), {"s": story_id}
                )
            finally:
                await partner.rollback()
                await partner.close()

        self.partners.append(asyncio.create_task(ask_for_the_story()))
        if superuser:
            await _waiting_on_a_lock(self.engine, partner_pid)
        # Waits on the partner's lock while the partner waits on the story row: a deadlock.
        await conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": PARTNER_LOCK})
        raise AssertionError("the commit was not the deadlock's victim")

    async def settled(self) -> None:
        await asyncio.wait_for(asyncio.gather(*self.partners), 30)


@contextmanager
def _hooked(monkeypatch: pytest.MonkeyPatch, hook: Conflicts) -> Iterator[Conflicts]:
    monkeypatch.setattr(operation_module, "TURN_HOOKS", [*operation_module.TURN_HOOKS, hook])
    yield hook


async def _events(engine: AsyncEngine, operation_id: str) -> list[Any]:
    return await rows(
        engine,
        "SELECT seq, type, narrative_turn, turn_variant FROM events WHERE operation_id = :o "
        "ORDER BY seq",
        o=operation_id,
    )


async def _dense(engine: AsyncEngine, story: str) -> bool:
    """The story's ``seq`` values are 1..n with no gap and no repeat."""
    seqs = [
        r.seq for r in await rows(engine, "SELECT seq FROM events WHERE story_id = :s", s=story)
    ]
    return sorted(seqs) == list(range(1, len(seqs) + 1))


async def _op_row(engine: AsyncEngine, operation_id: str) -> Any:
    (found,) = await rows(
        engine,
        "SELECT status::text AS status, narrative_turn, turn_variant, timeline_revision, "
        "attempts, stage_log, turn_stage::text AS turn_stage FROM operations "
        "WHERE operation_id = :o",
        o=operation_id,
    )
    return found


async def _story(engine: AsyncEngine, story: str) -> tuple[int, int]:
    (found,) = await rows(
        engine, "SELECT timeline_revision, next_turn_index FROM stories WHERE id = :s", s=story
    )
    return int(found.timeline_revision), int(found.next_turn_index)


def _turn(engine: AsyncEngine, story: str) -> Operation:
    return Operation(engine, story_id=story, kind=OperationKind.TURN, principal="p-test")


def _stage_events(op: Operation) -> None:
    op.append("player_input", {"text": SAID}, provenance=Provenance.PLAYER)
    op.append("message_rendered", {"text": REPLY})


async def _commit_turn(
    op: Operation,
    *steps: Callable[[AsyncConnection], Awaitable[None]],
    decide: Any = None,
) -> None:
    """Begin ``op``, stage the turn's events and ``steps``, and commit it."""
    async with op:
        _stage_events(op)
        for step in steps:
            op.add_commit_step(step)
        await op.commit(decide=decide)


def _counting_step(op: Operation, seen: list[int]) -> Callable[[AsyncConnection], Awaitable[None]]:
    """A commit step with a Python-side effect (an append to a list the caller reads), made
    re-runnable the way ADR-276 asks: it registers its undo before the change."""

    async def step(conn: AsyncConnection) -> None:
        mark = len(seen)

        def undo() -> None:
            del seen[mark:]

        op.on_commit_retry(undo)
        seen.append(int(await conn.scalar(text("SELECT 1")) or 0))
        # A counter the attempt increments counts once (``metrics.holding_counts``).
        metrics.count_degradation([PROBE])

    return step


# -- core: one conflict, one commit ------------------------------------------------------------


@pytest.mark.parametrize("sqlstate", [DEADLOCK, SERIALIZATION_FAILURE])
async def test_a_turn_commit_rolled_back_by_a_conflict_commits_once(
    engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    sqlstate: str,
) -> None:
    """See the module docstring: the injected conflict comes after the whole attempt ran (the
    turn hooks run after finalisation), so everything the attempt did is redone once."""
    story = await new_story(engine)
    await play_turn(engine, story, "first")
    revision, next_turn = await _story(engine, story)
    before = _retries(REASONS[sqlstate], "committed")
    probes = _probes()
    seen: list[int] = []
    caplog.set_level(logging.WARNING, logger=operation_module.__name__)
    with _hooked(monkeypatch, Conflicts(engine, sqlstate)) as conflicts:
        async with _turn(engine, story) as op:
            _stage_events(op)
            op.add_commit_step(_counting_step(op, seen))
            await op.commit(decide=decide)
    assert conflicts.calls == 2
    row = await _op_row(engine, op.operation_id)
    assert (row.status, row.narrative_turn, row.turn_variant) == ("committed", next_turn, 1)
    assert (op.narrative_turn, op.turn_variant, op.timeline_revision) == (
        next_turn,
        1,
        revision + 1,
    )
    events = await _events(engine, op.operation_id)
    assert [e.type for e in events] == ["player_input", "message_rendered"]
    assert tuple(e.seq for e in events) == op.seqs
    assert await _dense(engine, story)
    assert await _story(engine, story) == (revision + 1, next_turn + 1)
    # One revalidation attempt recorded, the committed one; the step's change made once.
    assert [a.get("committed_revision") for a in row.attempts] == [revision + 1]
    assert [a["outcome"] for a in op.attempts] == [a["outcome"] for a in row.attempts]
    assert seen == [1]
    assert _probes() == probes + 1
    assert _retries(REASONS[sqlstate], "committed") == before + 1
    (line,) = [r.getMessage() for r in caplog.records if "retried" in r.getMessage()]
    assert op.operation_id in line
    assert story in line
    assert sqlstate in line
    assert "OperationalError" in line
    assert SAID not in line
    assert REPLY not in line
    assert "UPDATE" not in line  # the statement text is never logged


async def test_a_retry_that_conflicts_again_writes_nothing_and_fails(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The retry's own conflict is raised as the first's would have been: the operation is
    ``failed``, no event of it exists, the story did not move, and there is no third
    attempt."""
    story = await new_story(engine)
    await play_turn(engine, story, "first")
    revision, next_turn = await _story(engine, story)
    before = _retries("deadlock", "conflict")
    probes = _probes()
    seen: list[int] = []
    with _hooked(monkeypatch, Conflicts(engine, times=2)) as conflicts:
        op = _turn(engine, story)
        with pytest.raises(OperationalError) as raised:
            await _commit_turn(op, _counting_step(op, seen), decide=decide)
    assert getattr(raised.value.orig, "sqlstate", None) == DEADLOCK
    assert conflicts.calls == 2
    row = await _op_row(engine, op.operation_id)
    assert (row.status, row.narrative_turn, row.timeline_revision) == ("failed", None, None)
    assert await _events(engine, op.operation_id) == []
    assert await _story(engine, story) == (revision, next_turn)
    assert (op.narrative_turn, op.seqs) == (None, ())
    assert seen == [1]  # the second attempt's run; the first's was undone
    # The rolled-back first attempt's count is dropped; the last attempt's counts as a failed
    # commit's always has.
    assert _probes() == probes + 1
    assert _retries("deadlock", "conflict") == before + 1


async def test_a_non_turn_operation_is_not_retried(engine: AsyncEngine) -> None:
    """A control operation's conflict is raised at once: its commit step ran once, it is
    ``failed`` with nothing written, and nothing counts as a retry. Complement: the same
    operation with no conflict commits."""
    story = await new_story(engine)
    await play_turn(engine, story, "first")
    revision, _ = await _story(engine, story)
    before = sum(
        _retries(reason, outcome)
        for reason in REASONS.values()
        for outcome in ("committed", "conflict", "other")
    )
    runs: list[int] = []

    async def control(fail: bool) -> Operation:
        op = Operation(
            engine,
            story_id=story,
            kind=OperationKind.CONTROL,
            principal="p-test",
            bumps_revision=True,
        )

        async def step(conn: AsyncConnection) -> None:
            runs.append(1)
            if fail:
                raise _conflict(DEADLOCK)

        async with op:
            op.append("player_input", {"text": "a note"}, provenance=Provenance.PLAYER)
            op.add_commit_step(step)
            await op.commit()
        return op

    with pytest.raises(OperationalError):
        await control(fail=True)
    assert runs == [1]
    (failing,) = await rows(
        engine,
        "SELECT operation_id, status::text AS status FROM operations "
        "WHERE story_id = :s AND kind = 'control'",
        s=story,
    )
    assert failing.status == "failed"
    assert await _events(engine, failing.operation_id) == []
    assert await _story(engine, story) == (revision, 2)
    after = sum(
        _retries(reason, outcome)
        for reason in REASONS.values()
        for outcome in ("committed", "conflict", "other")
    )
    assert after == before
    passing = await control(fail=False)
    assert (await _op_row(engine, passing.operation_id)).status == "committed"


async def test_a_lock_timeout_is_not_retried(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#472's lock timeout is no conflict: 423 ``story_busy`` at once, one attempt."""
    story = await new_story(engine)
    monkeypatch.setattr(operation_module, "LOCK_TIMEOUT", "100ms")
    attempts: list[int] = []
    original = Operation._attempt

    async def counted(self: Operation, decide_: Any, *, retryable: bool) -> None:
        attempts.append(1)
        await original(self, decide_, retryable=retryable)

    monkeypatch.setattr(Operation, "_attempt", counted)
    op = _turn(engine, story)

    async def commit_while_held() -> None:
        async with op:  # begun first: its row's foreign key would wait on the holder's lock
            _stage_events(op)
            async with engine.connect() as holder:
                await holder.begin()
                await holder.execute(
                    text("SELECT 1 FROM stories WHERE id = :s FOR UPDATE"), {"s": story}
                )
                try:
                    await op.commit()
                finally:
                    await holder.rollback()

    with pytest.raises(StoryBusy):
        await commit_while_held()
    assert attempts == [1]
    assert (await _op_row(engine, op.operation_id)).status == "failed"


async def test_the_retry_builds_on_what_the_rollback_left(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transaction waiting on the story lock (it bumps the revision) gets it when the first
    attempt rolls back and commits before the retry: the retry's turn leaves the revision
    after it, and the turn's stage entry carries that revision, not the one the rolled-back
    attempt had filled in."""
    story = await new_story(engine)
    revision, _ = await _story(engine, story)
    bumps: list[asyncio.Task[None]] = []

    class BumpThenConflict(Conflicts):
        async def __call__(
            self, conn: AsyncConnection, story_id: str, turn: int, made_dormant: tuple[str, ...]
        ) -> None:
            if self.times == 0:
                return
            pid = int(await conn.scalar(text("SELECT pg_backend_pid()")) or 0)
            bumper = await self.engine.connect()
            bumper_pid = int(await bumper.scalar(text("SELECT pg_backend_pid()")) or 0)
            await bumper.rollback()

            async def bump() -> None:
                try:
                    async with bumper.begin():
                        await bumper.execute(
                            text(
                                "UPDATE stories SET timeline_revision = timeline_revision + 1 "
                                "WHERE id = :s"
                            ),
                            {"s": story_id},
                        )
                finally:
                    await bumper.close()

            bumps.append(asyncio.create_task(bump()))
            await _waiting_on_a_lock(self.engine, bumper_pid)
            assert pid != bumper_pid
            await super().__call__(conn, story_id, turn, made_dormant)

    with _hooked(monkeypatch, BumpThenConflict(engine)):
        async with _turn(engine, story) as op:
            _stage_events(op)
            op.stage_turn("intent")
            await op.commit()
    await asyncio.wait_for(asyncio.gather(*bumps), 30)
    row = await _op_row(engine, op.operation_id)
    assert row.timeline_revision == revision + 2
    assert op.timeline_revision == revision + 2
    assert [(e["stage"], e["revision"]) for e in row.stage_log] == [("intent", revision + 2)]
    assert await _dense(engine, story)


async def test_a_continuation_retried_keeps_the_turn_position(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A staged turn's later stage (``reopen``, #212) whose commit conflicts once commits at
    the turn's own position, under the same operation, its stage entry once."""
    story = await new_story(engine)
    await play_turn(engine, story, "first")
    async with _turn(engine, story) as op:
        _stage_events(op)
        op.turn_stage = StagedTurnStage.INTENT_COMMITTED
        op.stage_turn("intent")
        await op.commit()
    turn, variant, intent_seqs = op.narrative_turn, op.turn_variant, op.seqs
    revision, next_turn = await _story(engine, story)
    seen: list[int] = []
    with _hooked(monkeypatch, Conflicts(engine)) as conflicts:
        op.reopen()
        op.append("message_rendered", {"text": "The completion."})
        op.add_commit_step(_counting_step(op, seen))
        op.turn_stage = StagedTurnStage.COMPLETED
        op.stage_turn("completion")
        await op.commit()
    assert conflicts.calls == 2
    assert (op.narrative_turn, op.turn_variant) == (turn, variant)
    assert op.seqs == (intent_seqs[-1] + 1,)
    row = await _op_row(engine, op.operation_id)
    assert (row.status, row.turn_stage, row.narrative_turn) == ("committed", "completed", turn)
    assert [(e["stage"], e["revision"]) for e in row.stage_log] == [
        ("intent", revision),
        ("completion", revision + 1),
    ]
    events = await _events(engine, op.operation_id)
    assert [(e.type, e.narrative_turn, e.turn_variant) for e in events] == [
        ("player_input", turn, variant),
        ("message_rendered", turn, variant),
        ("message_rendered", turn, variant),
    ]
    assert await _dense(engine, story)
    assert await _story(engine, story) == (revision + 1, next_turn)
    assert seen == [1]


async def test_the_retry_reads_afresh_what_the_rolled_back_attempt_read(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What a rolled-back attempt left in the turn's in-process state is gone for the retry,
    and what was there before is kept:

    - its revalidation sees the operation unpositioned, as the first attempt's did;
    - a structured read set's lookup its commit step recorded (answered differently by the
      retry, as a thunk minted with a new id is) is no ``ReadSetInconsistent``, and the stored
      read set holds the retry's answer and the generation's key, once each;
    - the turn memo forgets what the attempt remembered and keeps generation's entries;
    - the predicate registry read the attempt cached is read again."""
    story = await new_story(engine)
    await play_turn(engine, story, "first")
    seen_position: list[int | None] = []
    seen_memo: list[Any] = []
    seen_cached: list[bool] = []
    answers = iter(["h-first", "h-retry"])
    generation_key = QueryKey(subjects=("c-1",), predicate_id="generation", result_hash="h-g")

    def deciding(state: Any) -> Any:
        seen_position.append(op.narrative_turn)
        return decide(state)

    async def step(conn: AsyncConnection) -> None:
        seen_memo.append(turn_memo.get(("probe", story)))
        turn_memo.put(("probe", story), "only the attempt wrote this")
        cache = predicate_registry._TURN_CACHE.get()
        seen_cached.append(cache is not None and story in cache)
        await predicate_registry.load(conn, story)
        read_set.record(
            QueryKey(subjects=("c-1",), predicate_id="thunk", result_hash=next(answers))
        )

    read_set = StructuredReadSet()
    with (
        _hooked(monkeypatch, Conflicts(engine)),
        turn_memo.scope(),
        predicate_registry.turn_cache(),
    ):
        turn_memo.put(("precondition_reads", 2), frozenset({"f-1"}))
        op = _turn(engine, story)
        op.use_read_set(read_set)
        async with op:
            read_set.record(generation_key)
            _stage_events(op)
            op.add_commit_step(step)
            await op.commit(decide=deciding)
        assert turn_memo.get(("precondition_reads", 2)) == frozenset({"f-1"})
    assert seen_position == [None, None]
    assert seen_memo == [turn_memo.MISSING, turn_memo.MISSING]
    assert seen_cached == [False, False]
    (stored,) = await rows(
        engine, "SELECT read_set FROM operations WHERE operation_id = :o", o=op.operation_id
    )
    assert sorted((k["predicate_id"], k["result_hash"]) for k in stored.read_set["keys"]) == [
        ("generation", "h-g"),
        ("thunk", "h-retry"),
    ]


class _Call:
    """An idempotent call's commit-time half (``IdempotentCall.bind``): it stores the call's
    result in the commit transaction and remembers it did."""

    def __init__(self) -> None:
        self.committed_value: Any = None
        self.stored_in_commit = False

    async def bind(self, conn: AsyncConnection, operation: Operation) -> None:
        self.committed_value = operation.seqs
        self.stored_in_commit = True


async def test_a_result_the_rolled_back_attempt_stored_is_not_kept(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The first attempt stores the call's result and is rolled back after it (the conflict at
    the end of the transaction); the retry fails before it stores one: the call does not take
    the rolled-back result for stored, so its key is released as for any failed turn."""
    story = await new_story(engine)
    call = _Call()
    original = crash.hit
    conflicts = iter([_conflict(DEADLOCK)])

    def hit(point: str, kind: str | None = None) -> None:
        if point == "before_commit":
            error = next(conflicts, None)
            if error is not None:
                raise error
        original(point, kind)

    class Boom(Exception):
        pass

    runs: list[int] = []

    async def second_fails(
        conn: AsyncConnection, story_id: str, turn: int, made_dormant: tuple[str, ...]
    ) -> None:
        runs.append(1)
        if len(runs) == 2:
            raise Boom  # the retry, before it reaches the call

    monkeypatch.setattr(crash, "hit", hit)
    monkeypatch.setattr(
        operation_module, "TURN_HOOKS", [*operation_module.TURN_HOOKS, second_fails]
    )
    token = idempotency._CURRENT.set(call)  # type: ignore[arg-type]
    try:
        op = _turn(engine, story)
        with pytest.raises(Boom):
            await _commit_turn(op)
    finally:
        idempotency._CURRENT.reset(token)
    assert len(runs) == 2
    assert (call.stored_in_commit, call.committed_value) == (False, None)
    assert (await _op_row(engine, op.operation_id)).status == "failed"


# -- REST: a structured turn -------------------------------------------------------------------


async def _structured(client: Any, engine: AsyncEngine) -> tuple[str, dict[str, str]]:
    story, ids = await structured_story(client, "Wren", "Ada")
    room = await ps.place_entity(engine, story, "the cellar")
    for who in ids.values():
        await ps.put(engine, story, who, room)
    return story, ids


async def _play(client: Any, stub: Any, story: str, actor: str) -> Any:
    stub.reset()
    stub.script("generation", [render(beat("say", REPLY, intent="sincere"))])
    return await respond(client, story, body(actor, "Is anyone down here?"))


async def _turn_ops(engine: AsyncEngine, story: str) -> list[Any]:
    return await rows(
        engine,
        "SELECT operation_id, status::text AS status, narrative_turn, attempts FROM operations "
        "WHERE story_id = :s AND kind = 'turn' ORDER BY operation_id",
        s=story,
    )


def _spy_undos(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Whether each ``write_turn`` run's retry undo (``pipeline._commit_undo``) has run."""
    ran: list[bool] = []
    original = pipeline._commit_undo

    def spied(*args: Any) -> Callable[[], None]:
        undo = original(*args)
        index = len(ran)
        ran.append(False)

        def marked() -> None:
            ran[index] = True
            undo()

        return marked

    monkeypatch.setattr(pipeline, "_commit_undo", spied)
    return ran


def _stable(answer: dict[str, Any]) -> dict[str, Any]:
    """What a turn's answer says about the turn, without its ids, times and counters."""
    return {
        "message": answer["message"]["text"],
        "beats": [(b.get("kind"), b.get("text")) for b in answer.get("beats", [])],
        "degradation": answer.get("degradation"),
        "degradation_details": answer.get("degradation_details"),
        "incomplete": answer.get("incomplete"),
        "requested": answer.get("requested"),
    }


@pytest.mark.parametrize(
    ("sqlstate", "real"), [(DEADLOCK, True), (SERIALIZATION_FAILURE, False)], ids=["40P01", "40001"]
)
async def test_a_structured_turn_whose_commit_conflicts_answers_once(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
    sqlstate: str,
    real: bool,
) -> None:
    """Through ``respond``: the turn whose commit is rolled back once (40P01: a real deadlock
    against the commit's story lock) answers 200, with the same answer, turn report and model
    calls as the same turn on a twin story with no conflict; one operation, its events once,
    one revalidation attempt."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        twin, twin_ids = await _structured(client, engine)
        control = await _play(client, stub, twin, twin_ids["Wren"])
        assert control.status_code == 200, control.text
        control_calls = [c.purpose for c in stub.calls]
        story, ids = await _structured(client, engine)
        before = _retries(REASONS[sqlstate], "committed")
        undos = _spy_undos(monkeypatch)
        with _hooked(monkeypatch, Conflicts(engine, sqlstate, real=real)) as conflicts:
            answer = await _play(client, stub, story, ids["Wren"])
            await conflicts.settled()
        assert answer.status_code == 200, answer.text
        assert conflicts.calls == 2
        # ``write_turn`` ran in both attempts; what the first changed was put back once.
        assert undos == [True, False]
        assert [c.purpose for c in stub.calls] == control_calls
        assert _stable(answer.json()) == _stable(control.json())
        assert answer.json()["timeline_revision"] == control.json()["timeline_revision"]
        (op,) = await _turn_ops(engine, story)
        (control_op,) = await _turn_ops(engine, twin)
        assert op.status == "committed"
        assert len(op.attempts) == len(control_op.attempts) == 1
        events = await _events(engine, op.operation_id)
        control_events = await _events(engine, control_op.operation_id)
        assert [e.type for e in events] == [e.type for e in control_events]
        assert await _dense(engine, story)
        report, control_report = await turn_report(engine, story), await turn_report(engine, twin)
        for key in ("degradation", "repairs", "verify", "commit", "epistemic", "multi"):
            assert report.get(key) == control_report.get(key), key
        assert _retries(REASONS[sqlstate], "committed") == before + 1


async def test_a_structured_turn_conflicting_twice_is_503_conflict(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two real deadlocks: 503 ``database_unavailable`` with ``reason: conflict``, the turn's
    operation ``failed`` with no event, the story's revision and next turn unmoved."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _structured(client, engine)
        revision, next_turn = await _story(engine, story)
        with _hooked(monkeypatch, Conflicts(engine, times=2, real=True)) as conflicts:
            answer = await _play(client, stub, story, ids["Wren"])
            await conflicts.settled()
        assert conflicts.calls == 2
        assert answer.status_code == 503, answer.text
        error = answer.json()["error"]
        assert (error["code"], error["details"]) == ("database_unavailable", {"reason": "conflict"})
        (op,) = await _turn_ops(engine, story)
        assert op.status == "failed"
        assert await _events(engine, op.operation_id) == []
        assert await _story(engine, story) == (revision, next_turn)


# -- REST: a progressive turn's later stage ----------------------------------------------------

BOBBY = "Bobby taps the brass key against the desk."
JENNI = "Jenni says the lamp has been on all night."
DOT = "Dot says hello to everyone."


async def _room(client: Any, engine: AsyncEngine) -> tuple[str, dict[str, str]]:
    story, ids = await structured_story(client, "Cal", "Bobby", "Jenni", "Dot")
    await ms.per_character(engine, story)
    study = await ps.place_entity(engine, story, "study")
    for name in ("Cal", "Bobby", "Jenni", "Dot"):
        await ps.put(engine, story, ids[name], study)
    patched = await client.patch(
        f"/stories/{story}/settings", json={"delivery": "progressive"}, headers=WRITE
    )
    assert patched.status_code == 200, patched.text
    return story, ids


async def _progressive(client: Any, stub: Any, story: str, ids: dict[str, str], key: str) -> Any:
    stub.reset()
    ms.renders_for(stub, "Bobby", ms.render(beat("do", BOBBY)))
    ms.renders_for(stub, "Jenni", ms.render(beat("say", JENNI, intent="sincere")))
    ms.renders_for(stub, "Dot", ms.render(beat("say", DOT, intent="sincere")))
    payload = body(
        ids["Cal"], "Who is here?", render_character_ids=[ids["Bobby"], ids["Jenni"], ids["Dot"]]
    )
    return await respond(client, story, payload, {KEY: key})


async def test_a_progressive_turns_later_stage_retried_keeps_the_turn(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The second speaker stage (a continuation of the turn's operation, #1113) deadlocks once:
    the turn answers 200 with the same stage log, revisions, beats and model calls as a twin
    story's turn with no conflict, at the same turn."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        twin, twin_ids = await _room(client, engine)
        twin_before = await sp.revision(engine, twin)
        control = await _progressive(client, stub, twin, twin_ids, "c-1")
        assert control.status_code == 200, control.text
        control_calls = sorted(c.purpose for c in stub.calls)
        story, ids = await _room(client, engine)
        before = await sp.revision(engine, story)
        with _hooked(monkeypatch, Conflicts(engine, real=True, on=1)) as conflicts:
            answer = await _progressive(client, stub, story, ids, "r-1")
            await conflicts.settled()
        assert answer.status_code == 200, answer.text
        assert conflicts.times == 0  # the second stage's first attempt deadlocked
        assert sorted(c.purpose for c in stub.calls) == control_calls
        (op,) = await _turn_ops(engine, story)
        (control_op,) = await _turn_ops(engine, twin)
        stage_log = (await _op_row(engine, op.operation_id)).stage_log
        control_log = (await _op_row(engine, control_op.operation_id)).stage_log
        assert [(e["stage"], e.get("part"), e["revision"] - before) for e in stage_log] == [
            (e["stage"], e.get("part"), e["revision"] - twin_before) for e in control_log
        ]
        assert [e["stage"] for e in stage_log][:2] == ["speaker", "speaker"]
        events = await _events(engine, op.operation_id)
        assert {e.narrative_turn for e in events} == {op.narrative_turn}
        assert [e.type for e in events] == [
            e.type for e in await _events(engine, control_op.operation_id)
        ]
        beats = [
            r.n
            for r in await rows(
                engine,
                "SELECT count(*) AS n FROM events WHERE operation_id = :o AND type LIKE 'beat_%'",
                o=op.operation_id,
            )
        ]
        assert beats == [3]
        assert await _dense(engine, story)
        assert _stable(answer.json()) == _stable(control.json())
