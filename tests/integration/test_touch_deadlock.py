"""#1124: a retrieval's memory touch (``last_accessed_at``) never deadlocks or fails a turn.

A live SocialGambit turn died with 503 on ``deadlock detected``: the touch's ``UPDATE … WHERE
id IN (…)`` locked memory rows in its scan order while a background writer (importance,
consolidation) held one of them and waited on another the touch held. These run on a real
Postgres: the overlapping-lock pattern, then the touch under it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import psycopg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from epistrel.core.enums import MemoryKind
from epistrel.core.events import Operation
from epistrel.core.ids import new_ulid
from epistrel.core.memory import records
from epistrel.core.retrieval import pipeline
from tests.canon_support import run, world
from tests.event_support import sqlstate
from tests.memory_support import turn, use_structured

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("drained_embedding_jobs")]

DEADLOCK = "40P01"
SERIALIZATION_FAILURE = "40001"


async def _two_memories(engine: AsyncEngine) -> tuple[str, str, str]:
    """A structured story with two memories: its id and the two ids in ascending order."""
    w = await world(engine)
    await use_structured(engine, w.story_id)
    _, written = await turn(engine, w.story_id, actor=w.characters["Cal"])
    first, second = sorted(m.id for m in written)[:2]
    return w.story_id, first, second


async def _accessed(engine: AsyncEngine, story_id: str, *ids: str) -> dict[str, Any]:
    async with engine.connect() as conn:
        found = await conn.execute(
            text("SELECT id, last_accessed_at FROM memories WHERE story_id = :s AND id = ANY(:i)"),
            {"s": story_id, "i": list(ids)},
        )
        return {str(r.id).strip(): r.last_accessed_at for r in found}


async def _set_importance(conn: AsyncConnection, story_id: str, memory_id: str) -> None:
    """A background writer's row write (``set_importance``'s statement, as raw SQL)."""
    await conn.execute(
        text("UPDATE memories SET importance = 0.5 WHERE story_id = :s AND id = :m"),
        {"s": story_id, "m": memory_id},
    )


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


async def test_rows_locked_in_opposite_orders_deadlock(engine: AsyncEngine) -> None:
    """The control (the pattern #1124 hit): a statement that waits for its row locks, taking
    them in one order while a writer holds the second and then asks for the first, is killed
    by Postgres as a deadlock. This is what the touch did before."""
    story, first, second = await _two_memories(engine)
    async with engine.connect() as writer, engine.connect() as toucher:
        await writer.begin()
        await toucher.begin()
        pid = int(await toucher.scalar(text("SELECT pg_backend_pid()")) or 0)
        await _set_importance(writer, story, second)  # the writer holds the second row

        async def waiting_touch() -> None:
            await toucher.execute(
                text(
                    "SELECT id FROM memories WHERE story_id = :s AND id IN (:a, :b) "
                    "ORDER BY id FOR UPDATE"
                ),
                {"s": story, "a": first, "b": second},
            )

        touching = asyncio.create_task(waiting_touch())
        await _waiting_on_a_lock(engine, pid)  # it holds the first, waits on the second
        outcomes = await asyncio.gather(
            touching, _set_importance(writer, story, first), return_exceptions=True
        )
        failed = [o for o in outcomes if isinstance(o, BaseException)]
        assert len(failed) == 1, outcomes
        assert isinstance(failed[0], DBAPIError)
        assert sqlstate(failed[0]) == DEADLOCK
        await writer.rollback()
        await toucher.rollback()


async def test_the_touch_never_waits_so_it_never_deadlocks(engine: AsyncEngine) -> None:
    """#1124: under the same interleaving the touch takes the row it can and skips the one the
    writer holds: it returns at once, it is never part of a deadlock, and the writer then
    takes the other row and commits. Complement: the row it could lock is touched
    (``last_accessed_at`` set); the row the writer held keeps its old value."""
    story, first, second = await _two_memories(engine)
    assert await _accessed(engine, story, first, second) == {first: None, second: None}
    async with engine.connect() as writer:
        await writer.begin()
        await _set_importance(writer, story, second)
        async with engine.begin() as toucher:
            touched = await asyncio.wait_for(
                pipeline._touch(toucher, story, [second, first]), timeout=5
            )
        assert touched == 1
        await asyncio.wait_for(_set_importance(writer, story, first), timeout=5)
        await writer.commit()
    accessed = await _accessed(engine, story, first, second)
    assert accessed[first] is not None
    assert accessed[second] is None


async def test_the_touch_sets_last_accessed_at_on_every_free_row(engine: AsyncEngine) -> None:
    """#1124's complement: with no other transaction in the way, the deferred touches of a
    turn (``deferring_touches`` + ``flush_touches``) set every returned memory's
    ``last_accessed_at`` and answer how many."""
    story, first, second = await _two_memories(engine)
    with pipeline.deferring_touches():
        deferred = pipeline._DEFERRED.get()
        assert deferred is not None
        deferred.setdefault(story, set()).update({first, second})
        assert await pipeline.flush_touches(engine) == 2
    accessed = await _accessed(engine, story, first, second)
    assert accessed[first] is not None
    assert accessed[second] is not None


async def test_a_failed_flush_never_raises_into_the_turn(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """#1124: a database error in the turn's deferred touch (a deadlock Postgres reports) is
    logged with its class name and SQLSTATE, never raised: the turn already answered.
    Complement: the log line names no memory text, and the next story's touches still run."""
    story, first, second = await _two_memories(engine)
    other, third, _ = await _two_memories(engine)
    real = pipeline._touch

    async def deadlocks(conn: AsyncConnection, story_id: str, ids: Any) -> int:
        if story_id == story:
            raise OperationalError("UPDATE memories", {}, psycopg.errors.DeadlockDetected("x"))
        return await real(conn, story_id, ids)

    monkeypatch.setattr(pipeline, "_touch", deadlocks)
    caplog.set_level(logging.WARNING, logger=pipeline.__name__)
    with pipeline.deferring_touches():
        deferred = pipeline._DEFERRED.get()
        assert deferred is not None
        deferred[story] = {first, second}
        deferred[other] = {third}
        assert await pipeline.flush_touches(engine) == 1
    (line,) = [r.getMessage() for r in caplog.records if "memory touch skipped" in r.message]
    assert "OperationalError" in line
    assert DEADLOCK in line
    assert "Hello there" not in line
    assert "A reply" not in line
    assert (await _accessed(engine, other, third))[third] is not None
    assert set((await _accessed(engine, story, first, second)).values()) == {None}


async def test_an_inline_touch_under_a_snapshot_swallows_a_serialization_failure(
    engine: AsyncEngine,
) -> None:
    """#1124: a touch inside the caller's ``REPEATABLE READ`` transaction (no deferral scope)
    on a row another transaction changed since the snapshot is a serialization failure; it is
    rolled back to its savepoint and dropped, and the caller's transaction carries on.
    Complement: without the concurrent change the inline touch writes the row."""
    story, first, second = await _two_memories(engine)
    async with engine.connect() as reader:
        await reader.begin()
        await reader.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        await reader.scalar(text("SELECT count(*) FROM memories WHERE story_id = :s"), {"s": story})
        async with engine.begin() as writer:
            await _set_importance(writer, story, first)
        await pipeline._touch_inline(reader, story, [first])  # 40001 inside: dropped
        assert await reader.scalar(text("SELECT 1")) == 1  # the transaction still works
        await pipeline._touch_inline(reader, story, [second])
        await reader.commit()
    accessed = await _accessed(engine, story, first, second)
    assert accessed[first] is None
    assert accessed[second] is not None
    # The serialization failure is what the savepoint caught (not a silent no-op).
    async with engine.connect() as reader:
        await reader.begin()
        await reader.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"))
        await reader.scalar(
            text("SELECT 1 FROM memories WHERE story_id = :s LIMIT 1"), {"s": story}
        )
        async with engine.begin() as writer:
            await _set_importance(writer, story, second)
        with pytest.raises(DBAPIError) as caught:
            await pipeline._touch(reader, story, [second])
        assert sqlstate(caught.value) == SERIALIZATION_FAILURE
        await reader.rollback()


async def test_consolidation_coverage_locks_its_rows_in_id_order(engine: AsyncEngine) -> None:
    """#1124's writer side: ``lock_in_id_order`` takes the rows' locks ascending, so a writer
    that holds the higher id makes it wait holding the lower one (never the reverse), the order
    ``set_importance`` and the vector writes use. Complement: with nothing held it returns."""
    story, first, second = await _two_memories(engine)
    async with engine.begin() as conn:
        await records.lock_in_id_order(conn, story, [second, first])
    async with engine.connect() as holder, engine.connect() as locker:
        await holder.begin()
        await locker.begin()
        pid = int(await locker.scalar(text("SELECT pg_backend_pid()")) or 0)
        await _set_importance(holder, story, second)
        locking = asyncio.create_task(records.lock_in_id_order(locker, story, [second, first]))
        await _waiting_on_a_lock(engine, pid)
        # It holds the lower id while it waits on the higher: the first row is locked.
        async with engine.connect() as probe:
            with pytest.raises(DBAPIError) as caught:
                await probe.execute(
                    text(
                        "SELECT id FROM memories WHERE story_id = :s AND id = :m FOR UPDATE NOWAIT"
                    ),
                    {"s": story, "m": first},
                )
            assert sqlstate(caught.value) == "55P03"
            await probe.rollback()
        await holder.rollback()
        await asyncio.wait_for(locking, timeout=5)
        await locker.rollback()


async def _scanned_last(engine: AsyncEngine, story_id: str, first: str, second: str) -> None:
    """Rewrite the ``first`` row (a no-op update) until its live tuple sits after ``second``'s
    on disk, so a sequential scan meets ``second`` first: a plan's scan order is then the
    reverse of id order (bounded: 10 rewrites)."""
    for _ in range(10):
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE memories SET importance = importance WHERE story_id = :s AND id = :m"),
                {"s": story_id, "m": first},
            )
            order = await conn.scalars(
                text(
                    "SELECT id FROM memories WHERE story_id = :s AND id IN (:a, :b) ORDER BY ctid"
                ),
                {"s": story_id, "a": first, "b": second},
            )
            if [str(i).strip() for i in order] == [second, first]:
                return
    raise AssertionError("the first row never moved after the second on disk")


async def test_write_consolidated_locks_its_covered_rows_in_id_order(engine: AsyncEngine) -> None:
    """#1124 at its call site: ``write_consolidated`` takes its covered inputs' row locks in id
    order before its ``UPDATE … IN``, even when that update's plan scans them in the reverse
    order (a sequential scan over rows whose disk order is the reverse of their ids). A writer
    that holds the lower id and then wants the higher (the order ``set_importance`` and the
    vector writes take) makes it wait holding neither, so the writer gets the higher row at
    once: no deadlock. Complement: once the writer commits, the consolidation commits and both
    inputs are covered by its output. Without the id-order lock the update takes the higher
    row as it scans and waits on the lower one, and the writer's next row is a deadlock."""
    story, first, second = await _two_memories(engine)
    await _scanned_last(engine, story, first, second)
    output = new_ulid()
    pid: asyncio.Future[int] = asyncio.get_running_loop().create_future()

    async def consolidate(conn: AsyncConnection, op: Operation) -> list[records.Memory]:
        # Only sequential scans: the covering update meets the higher id first.
        for knob in ("enable_indexscan", "enable_indexonlyscan", "enable_bitmapscan"):
            await conn.execute(text(f"SET LOCAL {knob} = off"))
        pid.set_result(int(await conn.scalar(text("SELECT pg_backend_pid()")) or 0))
        row = {
            "id": output,
            "kind": MemoryKind.SEMANTIC.value,
            "text": "Cal greeted someone.",
            "visibility": {"scope": "objective"},
        }
        return await records.write_consolidated(conn, op, [row], covered=[second, first])

    async with engine.connect() as writer:
        await writer.begin()
        await writer.execute(text("SET LOCAL lock_timeout = '5s'"))
        await _set_importance(writer, story, first)  # the writer holds the lower id
        consolidating = asyncio.create_task(run(engine, story, consolidate, said="consolidate"))
        try:
            await _waiting_on_a_lock(engine, await asyncio.wait_for(pid, timeout=10))
            # It waits on the lower id holding neither: the higher row is free.
            async with engine.connect() as probe:
                await probe.execute(
                    text(
                        "SELECT id FROM memories WHERE story_id = :s AND id = :m FOR UPDATE NOWAIT"
                    ),
                    {"s": story, "m": second},
                )
                await probe.rollback()
            await asyncio.wait_for(_set_importance(writer, story, second), timeout=5)
            await writer.commit()
        finally:
            await writer.rollback()
            _, written = await asyncio.wait_for(consolidating, timeout=10)
    assert [m.id for m in written] == [output]
    async with engine.connect() as conn:
        covered = await conn.execute(
            text("SELECT id, covered_by FROM memories WHERE story_id = :s AND id IN (:a, :b)"),
            {"s": story, "a": first, "b": second},
        )
        assert {str(r.id).strip(): [str(c).strip() for c in r.covered_by] for r in covered} == {
            first: [output],
            second: [output],
        }


async def test_set_importance_locks_its_batch_in_id_order(engine: AsyncEngine) -> None:
    """#1210 (#1124): the real ``set_importance`` writes a batch row by row in id order, the
    order consolidation's ``lock_in_id_order`` takes. With another transaction holding the
    higher id, the batch writes the lower row and then waits on the higher one, so the lower
    row is locked while it waits (a ``NOWAIT`` probe on it fails); in the reverse order it
    would wait on the higher row holding nothing, and a writer holding the lower id that then
    wants the higher (consolidation's order) would deadlock against it. Complement: once the
    holder lets go the batch writes both rows. The order is read from the lock itself, not
    from timing, and every wait is bounded."""
    story, first, second = await _two_memories(engine)
    async with engine.connect() as conn:
        unscored = await conn.scalar(
            text(
                "SELECT count(*) FROM memories WHERE story_id = :s AND id IN (:a, :b) "
                "AND importance IS NULL"
            ),
            {"s": story, "a": first, "b": second},
        )
    assert unscored == 2  # both rows are writable, so the batch locks both
    async with engine.connect() as holder, engine.connect() as setter:
        await holder.begin()
        await setter.begin()
        await setter.execute(text("SET LOCAL lock_timeout = '10s'"))
        pid = int(await setter.scalar(text("SELECT pg_backend_pid()")) or 0)
        # The holder locks the higher id without scoring it.
        await holder.execute(
            text("SELECT id FROM memories WHERE story_id = :s AND id = :m FOR UPDATE"),
            {"s": story, "m": second},
        )
        setting = asyncio.create_task(
            records.set_importance(setter, story, {second: 0.9, first: 0.4})
        )
        try:
            await _waiting_on_a_lock(engine, pid)
            # It waits on the higher id holding the lower: the first row is locked.
            async with engine.connect() as probe:
                with pytest.raises(DBAPIError) as caught:
                    await probe.execute(
                        text(
                            "SELECT id FROM memories WHERE story_id = :s AND id = :m "
                            "FOR UPDATE NOWAIT"
                        ),
                        {"s": story, "m": first},
                    )
                assert sqlstate(caught.value) == "55P03"
                await probe.rollback()
        finally:
            await holder.rollback()
            written = await asyncio.wait_for(setting, timeout=10)
        await setter.commit()
    assert written == 2
    async with engine.connect() as conn:
        scored = await conn.execute(
            text("SELECT id, importance FROM memories WHERE story_id = :s AND id IN (:a, :b)"),
            {"s": story, "a": first, "b": second},
        )
        assert {str(r.id).strip(): r.importance for r in scored} == {
            first: pytest.approx(0.4),
            second: pytest.approx(0.9),
        }
