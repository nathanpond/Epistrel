"""#1118: the ``importance_scoring`` job scores a run's memories in one call.

A run of 20 memories makes one call and writes 20 scores; a partial answer scores only the ids
it returned, and the rest are scored by a later run; ids the model invents or repeats are
ignored; a score set while the call is out (an author's) is never overwritten; and the run logs
no memory text (invariant 3). The call's own shape is in ``tests/test_importance_batch.py``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.orchestrator.jobs import queue
from epistrel.orchestrator.jobs.handlers import importance
from epistrel.orchestrator.models.access import ModelAccessLayer
from epistrel.orchestrator.models.stub import digest_score
from tests.auth_support import auth_settings
from tests.canon_support import world
from tests.event_support import execute_in_tx
from tests.memory_support import importance_jobs, memory_rows, run_importance, turn, use_structured

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("drained_embedding_jobs")]

PURPOSE = importance.IMPORTANCE
LINE = re.compile(r"^\[(m\d+)\] episodic memory: (.*)$", re.MULTILINE)
CANARY = "Zephyrine buried the brass key under the third juniper"


@pytest.fixture
def models(pg_url: str, engine: AsyncEngine) -> ModelAccessLayer:
    layer = ModelAccessLayer.from_settings(auth_settings(pg_url, model_adapter="stub"))
    layer.bind(engine)
    return layer


async def _story_with(engine: AsyncEngine, n: int) -> str:
    """A structured story whose turns wrote ``n`` episodic memories (one reply each)."""
    w = await world(engine)
    await use_structured(engine, w.story_id)
    for i in range(n):
        await turn(engine, w.story_id, say=None, reply=f"{CANARY}, said reply {i}.")
    return str(w.story_id)


async def _unscored(engine: AsyncEngine, story_id: str) -> dict[str, Any]:
    return {k: r for k, r in (await memory_rows(engine, story_id)).items() if r.importance is None}


def _labels(call: Any) -> dict[str, str]:
    """A call's label → memory text, read from its user message."""
    return dict(LINE.findall(call.messages[-1].content))


def _calls(models: ModelAccessLayer) -> list[Any]:
    return [c for c in models.stub.calls if c.purpose == PURPOSE]


async def test_a_run_of_twenty__one_call_twenty_scores(
    engine: AsyncEngine, models: ModelAccessLayer
) -> None:
    """22 unscored memories: the first run sends the oldest 20 in one call, writes 20 scores
    and queues itself again; the second sends the last 2 in one call. Complement: no memory is
    sent twice, and none is left unscored."""
    story = await _story_with(engine, 22)
    unscored = await _unscored(engine, story)
    assert len(unscored) == 22
    models.stub.calls.clear()
    outcomes = await run_importance(engine, models, story, limit=1)
    assert outcomes == [queue.CommitOutcome.COMMITTED]
    (first,) = _calls(models)
    assert len(_labels(first)) == 20
    jobs = await importance_jobs(engine, story)
    done = next(j for j in jobs if j.status == "done")
    assert done.result["scored"] == 20
    assert done.result["more"] is True
    assert done.result["calls"] == 1
    assert len(await _unscored(engine, story)) == 2

    await run_importance(engine, models, story)
    second = _calls(models)[1]
    assert len(_calls(models)) == 2
    assert len(_labels(second)) == 2
    assert set(_labels(first).values()).isdisjoint(_labels(second).values())
    assert await _unscored(engine, story) == {}
    for row in (await memory_rows(engine, story)).values():
        assert row.importance == pytest.approx(
            digest_score(f"episodic memory: {row.text}"), abs=1e-4
        )


async def test_a_partial_answer__scores_only_the_returned_ids(
    engine: AsyncEngine, models: ModelAccessLayer, caplog: pytest.LogCaptureFixture
) -> None:
    """The answer returns m1 and m3, invents m9 and repeats m2: only m1 and m3 are written, the
    others stay unscored for a later run, which scores them. Nothing the run logs carries a
    memory's text (invariant 3)."""
    story = await _story_with(engine, 4)
    models.stub.calls.clear()
    answer = {
        "scores": [
            {"id": "m1", "importance": 0.9},
            {"id": "m2", "importance": 0.4},
            {"id": "m2", "importance": 0.6},
            {"id": "m3", "importance": 0.1},
            {"id": "m9", "importance": 0.8},
        ]
    }
    models.stub.script(PURPOSE, [json.dumps(answer)])
    with caplog.at_level(logging.DEBUG):
        await run_importance(engine, models, story, limit=1)
    (call,) = _calls(models)
    labels = _labels(call)
    assert set(labels) == {"m1", "m2", "m3", "m4"}
    by_text = {r.text: r for r in (await memory_rows(engine, story)).values()}
    assert by_text[labels["m1"]].importance == pytest.approx(0.9)
    assert by_text[labels["m3"]].importance == pytest.approx(0.1)
    assert by_text[labels["m2"]].importance is None
    assert by_text[labels["m4"]].importance is None
    (job,) = await importance_jobs(engine, story)
    assert job.result["scored"] == 2
    assert job.result["ignored"] == 3
    assert job.result["unreturned"] == 2
    logged = caplog.text + "".join(str(r.args) for r in caplog.records)
    assert CANARY not in logged
    assert "said reply" not in logged

    # A later run sends only the two left, and scores them.
    async with engine.begin() as conn:
        await importance.schedule_in(conn, story)
    await run_importance(engine, models, story)
    later = _calls(models)[-1]
    assert set(_labels(later).values()) == {labels["m2"], labels["m4"]}
    assert await _unscored(engine, story) == {}


async def test_a_score_set_while_the_call_is_out__is_never_overwritten(
    engine: AsyncEngine, models: ModelAccessLayer
) -> None:
    """An author sets one memory's importance after the run read it and before it commits: the
    run's answer for it is not written (``set_importance`` writes only where none is set).
    Complement: the run's other score is written."""
    story = await _story_with(engine, 2)
    rows = await memory_rows(engine, story)
    pinned, other = list(rows)
    latch = models.stub.hold(PURPOSE)
    run = asyncio.create_task(run_importance(engine, models, story, limit=1))
    await asyncio.wait_for(latch.entered.wait(), 30)
    await execute_in_tx(
        engine,
        (
            "UPDATE memories SET importance = 0.99, importance_at = 1 "
            "WHERE story_id = :s AND id = :m",
            {"s": story, "m": pinned},
        ),
    )
    latch.release()
    await asyncio.wait_for(run, 60)
    after = await memory_rows(engine, story)
    assert after[pinned].importance == pytest.approx(0.99)
    assert after[other].importance == pytest.approx(
        digest_score(f"episodic memory: {after[other].text}"), abs=1e-4
    )
