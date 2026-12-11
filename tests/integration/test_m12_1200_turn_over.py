"""#1200 (#1139, #1113; FR-CONC-5,6, FR-EXT-16): a queued request whose own wait runs out while
its progressive turn is still in its later stages is answered 202 ``TurnAccepted``, never a
reference.

- ``test_m12_1200_deadline_during_held_stages``: under ``turn_concurrency = queue`` a second
  turn waits in the queue, then runs as a progressive turn and is held after its first speaker
  stage (its operation is ``committed`` from that stage on). The story's turn deadline passes
  on the waiter's clock (``queue_drainer.time``, moved by the test) while the stage is held: the
  blocking request answers 202 ``{operation_id, position}`` for its own turn, not a 200 reference
  with a null revision (``queue_drainer.RESULT_GRACE_S`` patched to 0, so a reference would be
  answered at once). ``turn_gate._turn_over`` is what keeps the turn not over. Once the stages
  are released and the turn has finished, a retry under the same key answers the turn's result.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core import turn_gate
from epistrel.core.events.operation import Operation
from epistrel.orchestrator import queue_drainer
from tests import multi_support as ms
from tests import perception_support as ps
from tests.auth_support import auth_settings
from tests.event_support import rows
from tests.idempotency_support import KEY
from tests.respond_support import body, respond, respond_client
from tests.story_support import WRITE
from tests.structured_turn_support import beat, structured_story

pytestmark = pytest.mark.integration

BOBBY = "Bobby taps the brass key against the desk."
JENNI = "Jenni says the lamp has been on all night."
DOT = "Dot says hello to everyone."
SPEAKER = "speaker"


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


class _Clock:
    """A ``time`` for ``queue_drainer`` whose ``monotonic()`` moves only when the test moves it;
    ``reads`` counts the looks at it."""

    def __init__(self) -> None:
        self.start = 1000.0
        self.now = self.start
        self.reads = 0

    def monotonic(self) -> float:
        self.reads += 1
        return self.now


async def _room(client: Any, engine: AsyncEngine) -> tuple[str, dict[str, str]]:
    """Cal (the player), Bobby, Jenni and Dot in the study, per-character renders, progressive
    delivery under ``turn_concurrency = queue``."""
    story_id, ids = await structured_story(client, "Cal", "Bobby", "Jenni", "Dot")
    await ms.per_character(engine, story_id)
    study = await ps.place_entity(engine, story_id, "study")
    for name in ("Cal", "Bobby", "Jenni", "Dot"):
        await ps.put(engine, story_id, ids[name], study)
    patched = await client.patch(
        f"/stories/{story_id}/settings",
        json={"delivery": "progressive", "turn_concurrency": "queue"},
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


async def _until(check: Any, what: str) -> None:
    for _ in range(1200):
        if await check():
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out waiting until {what}")


async def test_m12_1200_deadline_during_held_stages(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    monkeypatch.setattr(queue_drainer, "RESULT_GRACE_S", 0.0)
    clock = _Clock()
    monkeypatch.setattr(queue_drainer, "time", clock)
    held: dict[str, asyncio.Event] = {}
    reached, release = asyncio.Event(), asyncio.Event()
    original = Operation.commit

    async def commit(self: Operation, decide: Any = None) -> None:
        # Each turn's first speaker stage: the first turn's is held until the second is
        # queued, the second's (the queued turn's) until the test has its request's answer.
        await original(self, decide)
        if self.operation_id not in held and 0 in _parts(self):
            held[self.operation_id] = asyncio.Event()
            if len(held) == 2:
                reached.set()
            await (held[self.operation_id] if len(held) == 1 else release).wait()

    monkeypatch.setattr(Operation, "commit", commit)
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine)
        _script(stub)
        first = asyncio.create_task(respond(client, story, _three(ids), {KEY: "o-1"}))

        async def first_held() -> bool:
            return bool(held)

        await _until(first_held, "the first turn holds its first stage")
        second = asyncio.create_task(respond(client, story, _three(ids, "Next?"), {KEY: "o-2"}))

        async def queued() -> bool:
            found = await rows(
                engine,
                "SELECT count(*) AS n FROM operations WHERE story_id = :s AND status = 'queued'",
                s=story,
            )
            return bool(found[0].n)

        await _until(queued, "the second turn is queued")
        (first_op,) = held
        held[first_op].set()
        one = await asyncio.wait_for(first, 60)
        assert one.status_code == 200, one.text
        await asyncio.wait_for(reached.wait(), 60)
        second_op = next(o for o in held if o != first_op)
        found = await rows(
            engine,
            "SELECT status::text AS status, turn_stage::text AS turn_stage "
            "FROM operations WHERE operation_id = :o",
            o=second_op,
        )
        # The queued turn committed its first stage and is held there.
        assert (found[0].status, found[0].turn_stage) == ("committed", "intent_committed")
        seen = clock.reads

        async def polling() -> bool:
            return clock.reads > seen

        await _until(polling, "the waiting request looks at its clock again")
        assert not second.done()
        # The story's turn deadline passes on the waiter's clock while the stage is held.
        deadline_s = (await turn_gate.read_concurrency(engine, story)).turn_deadline
        clock.now = clock.start + deadline_s
        try:
            waited = await asyncio.wait_for(second, 60)
        finally:
            release.set()
        assert waited.status_code == 202, waited.text  # a reference here is #1200
        assert waited.json() == {"operation_id": second_op, "position": 0}
        await asyncio.wait_for(epistrel.drainer.idle(), 60)
        # The turn finished; a retry under the same key answers its result.
        later = await respond(client, story, _three(ids, "Next?"), {KEY: "o-2"})
    assert later.status_code == 200, later.text
    assert "reference" not in later.json()
    assert "incomplete" not in later.json()
    assert later.json()["turn"] == one.json()["turn"] + 1
    assert later.json()["timeline_revision"] == one.json()["timeline_revision"] + 5
