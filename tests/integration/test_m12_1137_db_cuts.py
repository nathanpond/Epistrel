"""#1137 (NFR-PERF-9): two cuts of a structured turn's database work before its first delivery.

- The guard context's reads (effective policies, cast, threshold and the scene routing places
  the cast in) are shared within a turn (``core.turn_memo.bound``): the planner and the input
  gate share one; everything after the operation begins shares another, until it re-captures
  its configuration (FR-CONC-16) or commits a stage. A two-primary turn reads them twice, not
  once per guard (four or more before).
- The first render's check environment is read while its model call is in flight
  (``pipeline.prefetch_env``), and those reads are in the turn's read set, which the commit
  revalidates (FR-CONC-4)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core import turn_memo
from epistrel.core.tables import operations
from epistrel.orchestrator.policies import store
from epistrel.orchestrator.structured import pipeline
from epistrel.orchestrator.verify import extraction
from tests import multi_support as ms
from tests.auth_support import auth_settings
from tests.fixtures.key_room import KeyRoom, key_room
from tests.respond_support import body, respond, respond_client
from tests.structured_turn_support import beat

pytestmark = pytest.mark.integration


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@contextmanager
def counting(monkeypatch: pytest.MonkeyPatch, module: Any, name: str) -> Iterator[list[Any]]:
    calls: list[Any] = []
    original = getattr(module, name)

    async def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(args[1:2])
        return await original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(module, name, counted)
        yield calls


async def _two_primary_turn(client: Any, stub: Any, room: KeyRoom) -> Any:
    stub.reset()
    ms.renders_for(stub, "Bobby", ms.render(beat("say", "Is the lamp on?", intent="sincere")))
    ms.renders_for(stub, "Jenni", ms.render(beat("say", "It is.", intent="sincere")))
    answer = await respond(
        client,
        room.story_id,
        body(room.cal, "What now?", render_character_ids=[room.bobby, room.jenni]),
    )
    assert answer.status_code == 200, answer.text
    return answer.json()


# -- core.turn_memo.bound ----------------------------------------------------------------------


async def test_a_bound_read_is_shared_until_forgotten() -> None:
    reads: list[int] = []

    async def read() -> int:
        reads.append(1)
        return len(reads)

    assert await turn_memo.bound(("k",), read) == 1
    assert await turn_memo.bound(("k",), read) == 2  # no scope: read every time
    with turn_memo.scope():
        assert await turn_memo.bound(("k",), read) == 3
        assert await turn_memo.bound(("k",), read) == 3
        turn_memo.forget_bound()
        assert await turn_memo.bound(("k",), read) == 4
        turn_memo.clear()
        assert await turn_memo.bound(("k",), read) == 5


async def test_a_read_in_flight_when_forgotten_is_not_kept() -> None:
    started, release = asyncio.Event(), asyncio.Event()
    reads: list[str] = []

    async def slow() -> str:
        reads.append("slow")
        started.set()
        await release.wait()
        return "before"

    async def fresh() -> str:
        reads.append("fresh")
        return "after"

    with turn_memo.scope():
        task = asyncio.create_task(turn_memo.bound(("k",), slow))
        await started.wait()
        turn_memo.forget_bound()  # a commit or a re-capture while the read was in flight
        release.set()
        assert await task == "before"
        assert await turn_memo.bound(("k",), fresh) == "after"
        assert await turn_memo.bound(("k",), fresh) == "after"
    assert reads == ["slow", "fresh"]


# -- the guard context, once per phase of the turn ---------------------------------------------


async def test_a_turn_reads_its_guard_context_once_before_and_once_inside_the_operation(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        room = await key_room(client, engine)
        with (
            counting(monkeypatch, store, "guard_reads") as reads,
            counting(monkeypatch, store, "effective_policies") as policies,
        ):
            await _two_primary_turn(client, epistrel.models.stub, room)
    # The planner and the input gate share one; the operation's guards (before the renders,
    # each primary's output gate, the follow-up's and the composition's) share the other.
    assert [r for r in reads if r == (room.story_id,)] == [(room.story_id,)] * 2
    assert len(policies) == 2


# -- the first render's check environment, read during the render -----------------------------


async def test_the_first_check_environment_is_read_during_the_render_into_the_read_set(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefetched: list[list[Any]] = []
    original = pipeline.prefetch_env

    async def recorded(*args: Any, **kwargs: Any) -> Any:
        read_set = kwargs["read_set"]
        before = set(read_set.keys)
        found = await original(*args, **kwargs)
        prefetched.append(
            [k.model_dump(mode="json") for i, k in read_set.keys.items() if i not in before]
        )
        return found

    async with respond_client(stub_settings, engine) as (client, epistrel):
        room = await key_room(client, engine)
        with (
            monkeypatch.context() as patch,
            counting(monkeypatch, extraction, "load_env") as loads,
        ):
            patch.setattr(pipeline, "prefetch_env", recorded)
            await _two_primary_turn(client, epistrel.models.stub, room)
    # One prefetch (the first primary's); the second primary's check reads its own.
    assert len(prefetched) == 1
    assert len([c for c in loads if c]) >= 1
    async with engine.connect() as conn:
        stored = (
            await conn.scalars(
                select(operations.c.read_set).where(
                    operations.c.story_id == room.story_id, operations.c.kind == "turn"
                )
            )
        ).all()
    assert prefetched[0], "the prefetch recorded no read"
    # Every read the prefetch recorded is in the read set the commit revalidated.
    assert any(
        isinstance(found, dict) and all(key in found.get("keys", ()) for key in prefetched[0])
        for found in stored
    )
