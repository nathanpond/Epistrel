"""S-FORK-SNAPSHOT, M2 part: a fork reads one snapshot of its source (docs/04 §7, FR-CONC-10;
#67). Turns and edits commit on the source while the fork copies; the copy equals the source at
exactly the revision it names, never a mix."""

from __future__ import annotations

import asyncio
import random
import sys
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from epistrel.core import fork as forking
from epistrel.core import idempotency, timeline
from epistrel.core.errors import DatabaseUnavailable
from tests.concurrency_support import assert_single_chain, revision, set_pins
from tests.event_support import new_story, play_turn, scalar
from tests.fork_support import Content, content, fork
from tests.idempotency_support import key_row

TURNS = 30
FORKS = 8
PRINCIPAL = "p-player"


async def _state(engine: AsyncEngine, story: str) -> Content:
    return await content(engine, story)


@pytest.mark.part("M2", "FR-CONC-10")
async def test_s_fork_snapshot__interleaved(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn, a pinned-memory edit and a truncation commit on the source after the fork has
    read the source's revision and before it reads the operations to copy: the fork equals the
    source as it was at that revision, all three are absent, and the source has them.
    Complement: the interleaved writes did commit (the source moved three revisions on)."""
    story = await new_story(engine)
    for n in range(1, 5):
        await play_turn(engine, story, f"turn {n}")
    await set_pins(engine, story, "before the fork")
    at_start = await _state(engine, story)
    start = await revision(engine, story)

    original = forking._select_operations
    interleaved: list[int] = []

    async def write_meanwhile(conn: AsyncConnection, *args: Any) -> Any:
        if not interleaved:
            await play_turn(engine, story, "turn 5, during the fork")
            await set_pins(engine, story, "during the fork")
            await timeline.truncate(
                engine, story, timeline.TruncateRequest(to_turn=2), principal=PRINCIPAL
            )
            interleaved.append(await revision(engine, story))
        return await original(conn, *args)

    monkeypatch.setattr(forking, "_select_operations", write_meanwhile)
    done = await fork(engine, story)
    assert interleaved == [start + 3]
    assert done.forked_from.revision == start
    assert done.forked_from.at_turn == 4
    copied = await content(engine, done.story_id, skip_operation=done.operation_id)
    assert copied == at_start
    assert (await _state(engine, story)).next_turn_index == 3
    await assert_single_chain(engine, done.story_id)


@pytest.mark.part("M2", "FR-CONC-10")
async def test_s_fork_snapshot(engine: AsyncEngine) -> None:
    """Turns and pinned-memory edits commit on the source one after another while forks run
    concurrently: every fork equals the snapshot of the source taken right after the commit
    that produced the revision it names. Complement: the forks landed on several different
    revisions, so the source really moved under them."""
    story = await new_story(engine)
    snapshots: dict[int, Content] = {await revision(engine, story): await _state(engine, story)}
    done = asyncio.Event()

    async def record() -> None:
        # The only writer: nothing commits between its last commit and this snapshot.
        snapshots[await revision(engine, story)] = await _state(engine, story)
        await asyncio.sleep(0)

    async def play() -> None:
        try:
            for n in range(1, TURNS + 1):
                await play_turn(engine, story, f"turn {n}")
                await record()
                if n % 4 == 0:
                    await set_pins(engine, story, f"pinned after turn {n}")
                    await record()
        finally:
            done.set()

    async def forks() -> list[forking.Forked]:
        made: list[forking.Forked] = []
        while not done.is_set() or len(made) < FORKS:
            made.append(await fork(engine, story))
            await asyncio.sleep(0.01)
        return made

    _, made = await asyncio.gather(play(), forks())
    assert len({f.forked_from.revision for f in made}) > 1
    for forked in made:
        expected = snapshots[forked.forked_from.revision]
        copied = await content(engine, forked.story_id, skip_operation=forked.operation_id)
        assert copied == expected, forked.forked_from
        assert expected.next_turn_index == forked.forked_from.at_turn + 1


class _SerializationFailure(Exception):
    sqlstate = forking.SERIALIZATION_FAILURE


@pytest.mark.part("M2", "FR-CONC-10")
async def test_s_fork_snapshot__retry(engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch) -> None:
    """A snapshot copy that hits a serialization failure is retried from scratch, and after
    ``SNAPSHOT_ATTEMPTS`` failures the fork is 503 ``database_unavailable`` with no story
    written. Each retry waits a jittered pause that doubles per failure, the pause reaches
    ``asyncio.sleep`` (#512), and the last failure waits none (#510). Complement: any other
    database error is not retried."""
    story = await new_story(engine)
    await play_turn(engine, story, "turn 1")
    original = forking._copy
    calls: list[int] = []
    pauses: list[int] = []
    slept: list[float] = []
    real_sleep = asyncio.sleep

    def pause(failures: int, rng: Any = None) -> float:
        pauses.append(failures)
        return 0.001 * failures

    async def recorded_sleep(delay: float, *args: Any, **kwargs: Any) -> Any:
        # #512: record only the fork module's own waits (asyncio.sleep is module-global), so the
        # test proves the computed pause reaches the sleep, not merely that it was computed.
        if sys._getframe(1).f_globals.get("__name__") == forking.__name__:
            slept.append(delay)
        return await real_sleep(delay, *args, **kwargs)

    monkeypatch.setattr(forking, "snapshot_backoff_s", pause)
    monkeypatch.setattr(asyncio, "sleep", recorded_sleep)

    def failing(times: int, error: Exception) -> Any:
        async def copy(*args: Any, **kwargs: Any) -> Any:
            calls.append(1)
            if len(calls) <= times:
                raise OperationalError("fork", {}, error)
            return await original(*args, **kwargs)

        return copy

    stories_before = await scalar(engine, "SELECT count(*) FROM stories")
    monkeypatch.setattr(forking, "_copy", failing(2, _SerializationFailure()))
    done = await fork(engine, story)
    assert len(calls) == 3
    assert pauses == [1, 2]
    assert slept == [0.001, 0.002]
    assert await scalar(engine, "SELECT count(*) FROM stories") == stories_before + 1

    calls.clear()
    pauses.clear()
    slept.clear()
    monkeypatch.setattr(
        forking, "_copy", failing(forking.SNAPSHOT_ATTEMPTS, _SerializationFailure())
    )
    with pytest.raises(DatabaseUnavailable) as refused:
        await fork(engine, story)
    assert (refused.value.http_status, refused.value.code) == (503, "database_unavailable")
    assert len(calls) == forking.SNAPSHOT_ATTEMPTS
    assert pauses == list(range(1, forking.SNAPSHOT_ATTEMPTS))  # none after the last
    assert slept == [0.001 * n for n in range(1, forking.SNAPSHOT_ATTEMPTS)]
    assert await scalar(engine, "SELECT count(*) FROM stories") == stories_before + 1

    calls.clear()
    monkeypatch.setattr(forking, "_copy", failing(1, RuntimeError("not a serialization failure")))
    with pytest.raises(OperationalError):
        await fork(engine, story)
    assert len(calls) == 1
    assert done.story_id


@pytest.mark.part("M2", "FR-CONC-10")
async def test_s_fork_snapshot__own_lease_renewal(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#637: a keyed fork whose copy outlasts several of its own lease renewals commits on its
    first snapshot attempt and binds its key: the key's row is locked first, so a renewal waits
    for the copy instead of committing under the snapshot and failing the bind (a serialization
    failure on every attempt, then 503). Complement: the renewal ran again once the fork
    committed (the lease moved past where it stood during the copy).

    #1182: a renewal already in flight when the copy takes its snapshot can still commit before
    the copy locks the key's row, which costs the fork one retry by design; the regression this
    guards (every attempt failing) raises ``DatabaseUnavailable`` from ``fork`` instead. So at
    most one retry is allowed, and the fork must bind its key."""
    story = await new_story(engine)
    await play_turn(engine, story, "turn 1")
    monkeypatch.setattr(idempotency, "LEASE_S", 0.15)  # a renewal every 0.05 s
    monkeypatch.setattr(forking, "snapshot_backoff_s", lambda failures, rng=None: 0.0)
    original_select = forking._select_operations
    original_copy = forking._copy
    attempts: list[int] = []
    leases: list[Any] = []

    async def slow_select(conn: AsyncConnection, *args: Any) -> Any:
        await asyncio.sleep(0.3)
        return await original_select(conn, *args)

    async def counted(*args: Any, **kwargs: Any) -> Any:
        attempts.append(1)
        return await original_copy(*args, **kwargs)

    monkeypatch.setattr(forking, "_select_operations", slow_select)
    monkeypatch.setattr(forking, "_copy", counted)
    key = f"fork-own-lease-{story}"
    call = idempotency.IdempotentCall(
        engine,
        scope=idempotency.Scope.STORY,
        scope_id=story,
        key=key,
        operation="fork",
        principal=PRINCIPAL,
        codec=idempotency.ResultCodec.of(dict[str, int]),
        wait_s=10.0,
    )
    await call.claim({"n": 1})
    try:
        with idempotency.calling(call):
            done = await fork(engine, story)
        leases.append((await key_row(engine, key)).lease_until)
        await asyncio.sleep(0.2)
        leases.append((await key_row(engine, key)).lease_until)
    finally:
        await call.release()
    assert 1 <= len(attempts) <= 2, attempts
    assert (await key_row(engine, key)).operation_id == done.operation_id
    assert leases[1] > leases[0]


def test_snapshot_backoff_doubles_with_jitter() -> None:
    """#510: the pause before snapshot attempt n + 1 is ``SNAPSHOT_BACKOFF_S·2^(n-1)`` within
    ± ``SNAPSHOT_BACKOFF_JITTER``, and two draws of it differ (the jitter spreads concurrent
    forks' retries apart)."""
    rng = random.Random(510)  # noqa: S311 - a fixed seed, not a secret
    for failures in (1, 2, 3):
        base = forking.SNAPSHOT_BACKOFF_S * 2 ** (failures - 1)
        drawn = [forking.snapshot_backoff_s(failures, rng) for _ in range(50)]
        low, high = 1 - forking.SNAPSHOT_BACKOFF_JITTER, 1 + forking.SNAPSHOT_BACKOFF_JITTER
        assert all(base * low <= d <= base * high for d in drawn), (failures, drawn)
        assert len(set(drawn)) > 1
