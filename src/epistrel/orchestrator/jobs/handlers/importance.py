"""``importance_scoring``: score new memories' importance in the background (FR-MEM-7; #135).

**When it runs.** One coalesced job per story (``coalesce_key`` ``importance_scoring:<story>``),
enqueued inside the transaction that writes a batch of episodic memories
(``core.memory.records.MEMORY_HOOKS``: the turn's commit), so a turn never waits for a score.
The recurring task of the same name (daily) is the safety net: its run has no story and
enqueues the job of every story that still has unscored memories. Every job runs once
(``max_attempts`` 1); a failed run is retried by the next trigger.

**What a run does.** It does nothing, and calls nothing, unless the story's effective
configuration has the ``episodic`` module on (#129's ``module_on``). In one snapshot it reads
up to ``MAX_PER_RUN`` (20) of the story's active hot memories without an importance, oldest
first, declaring each one's operation as an input (``operations:<id>``, FR-CONC-8). Then,
outside the snapshot, it scores them all in **one** ``importance_scoring`` call through the
Model Access Layer (#1118: ``{memories: [{id, text, kind}]}`` →
``{scores: [{id, importance: 0..1}]}``, a structured call), under its own budget (the call and its
structured retries, ``MAX_ATTEMPTS``), never a turn's, routed by the story's effective configuration
(``models.purposes.importance_scoring``). The ids in the call are labels for that call only
(``m1``...), never the memories' own. FR-MODEL-5's deterministic step: a memory with no text
scores 0 and is not sent, and a run of only such memories calls nothing. An entry naming a
label the request did not carry, or a label answered more than once, is ignored (the result's
``ignored`` counts them); a memory the answer leaves out (``unreturned``), or every memory of an
``Uncertain`` answer, stays unscored for a later run.

**What it commits** (``queue.commit_job``): its ``consolidation`` operation and, in a commit
step, the scores (``records.set_importance``: only where no importance is set, so an
author-set value or an earlier score is never overwritten). The step is short and updates the
rows in memory-id order, so its row locks are taken in one deterministic order (#1124: a
background memory write racing retrieval's touch of the same rows). When more unscored memories
are left than one run takes, it enqueues itself again in the same transaction. If a declared
input moved meanwhile (a truncation), nothing is written and the job is queued again. Results,
logs and metrics carry ids and counts only (invariant 3).

``bind(models)`` gives the job the process's Model Access Layer (``Engine.start_workers``);
without one bound the run fails (its class name is the job's result).
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from epistrel.core.enums import OperationKind
from epistrel.core.events.operation import Operation
from epistrel.core.input_versions import input_key
from epistrel.core.memory import records
from epistrel.core.profiles.effective import effective_configuration
from epistrel.core.tables import operations, stories
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.jobs import queue
from epistrel.orchestrator.jobs.recurring import FAILED as TASK_FAILED
from epistrel.orchestrator.jobs.recurring import OK as TASK_OK
from epistrel.orchestrator.jobs.recurring import NoPayload, RecurringTask, record
from epistrel.orchestrator.jobs.types import JobContext, JobHandler, JobOutput
from epistrel.orchestrator.models.access import ModelAccessLayer, routing
from epistrel.orchestrator.models.adapter import ModelParams
from epistrel.orchestrator.models.config import routes_of
from epistrel.orchestrator.models.registry import (
    IMPORTANCE_BATCH_MAX,
    ImportanceMemory,
    ImportanceScores,
    ImportanceScoringInputs,
)
from epistrel.orchestrator.models.registry import (
    IMPORTANCE_SCORING as PURPOSE,
)
from epistrel.orchestrator.models.structured import Uncertain

logger = logging.getLogger(__name__)

IMPORTANCE = PURPOSE.name
"""The job kind, the recurring task and the model purpose share the name."""
INTERVAL = timedelta(days=1)
MAX_PER_RUN = IMPORTANCE_BATCH_MAX
"""The most memories a run scores, all in its one call (#1118)."""
BUILT_IN_PARAMS = ModelParams(temperature=0.0, max_tokens=50 + 25 * MAX_PER_RUN)
"""The scoring call's own params (room for a full batch's answer, about 15 tokens an entry);
the story's ``importance_scoring`` route's params win."""
MAX_ATTEMPTS = 1 + 10
"""A run's budget: its one call and its structured retries (``structured_retry_budget`` is at
most 10), so the setting, not the budget, bounds the retries."""

_bound: list[ModelAccessLayer] = []


class NoModels(RuntimeError):
    """No Model Access Layer is bound in this process (``bind``)."""


def bind(models: ModelAccessLayer | None) -> None:
    """Make ``models`` the layer the job calls through; ``None`` unbinds."""
    _bound.clear()
    if models is not None:
        _bound.append(models)


def bound() -> ModelAccessLayer | None:
    return _bound[0] if _bound else None


def coalesce_key(story_id: str) -> str:
    """One queued scoring job per story."""
    return f"{IMPORTANCE}:{story_id}"


# -- scheduling ---------------------------------------------------------------------------------


async def schedule_in(conn: AsyncConnection, story_id: str) -> None:
    """Enqueue the story's scoring job in ``conn``'s transaction (coalesced)."""
    await queue.enqueue(
        conn, IMPORTANCE, NoPayload(), story_id=story_id, coalesce_key=coalesce_key(story_id)
    )


async def on_memories_written(
    conn: AsyncConnection, story_id: str, memory_ids: tuple[str, ...]
) -> None:
    """``core.memory.records``' hook: a batch of new memories is scored in the background."""
    if memory_ids:
        await schedule_in(conn, story_id)


# -- the call -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class Scored:
    """A batch's answer (``score``), by position in the batch: a memory's importance, or
    ``None`` when it stays unscored (the answer left it out, or was ``Uncertain``)."""

    scores: tuple[float | None, ...]
    called: bool
    """Whether a call was made (a batch of blank texts only makes none)."""
    uncertain: bool = False
    """The call answered ``Uncertain``: every memory it carried stays unscored."""
    ignored: int = 0
    """Entries of the answer naming a label the request did not carry, or one named twice."""


def label(index: int) -> str:
    """The id of a batch's ``index``-th memory in its call (``m1``...): never the memory's own."""
    return f"m{index + 1}"


def _accepted(answer: ImportanceScores, sent: Sequence[str]) -> tuple[dict[str, float], int]:
    """The answer's scores by label, and how many entries it ignored: only a label the request
    carried, answered once, counts (a repeated label is ambiguous, so none of its entries
    does)."""
    counts = Counter(entry.id for entry in answer.scores)
    accepted = {
        entry.id: entry.importance
        for entry in answer.scores
        if entry.id in sent and counts[entry.id] == 1
    }
    return accepted, len(answer.scores) - len(accepted)


def _nothing_left() -> ImportanceScores | None:
    """The call's deterministic step (FR-MODEL-5): the blank memories, the only ones it could
    settle, were scored and taken out before the call, so it settles nothing."""
    return None


async def score(
    models: ModelAccessLayer,
    memories: Sequence[tuple[str, str]],
    *,
    params: ModelParams = BUILT_IN_PARAMS,
    budget: TurnBudget,
) -> Scored:
    """A batch of memories' (``(text, kind)``, at most ``MAX_PER_RUN``) ``importance_scoring``
    answer, exactly as the job asks for it (its inputs, params and deterministic step), in one
    call; the caller sets the routing. #157's E-04 calls it."""
    if len(memories) > MAX_PER_RUN:
        raise ValueError(f"at most {MAX_PER_RUN} memories a call")
    found: list[float | None] = [None] * len(memories)
    sent: list[ImportanceMemory] = []
    for index, (text, kind) in enumerate(memories):
        if not text.strip():
            # FR-MODEL-5's deterministic step: a memory with no text left is trivia.
            found[index] = 0.0
            continue
        sent.append(
            ImportanceMemory.model_validate({"id": label(index), "text": text, "kind": kind})
        )
    if not sent:
        return Scored(tuple(found), called=False)
    answer = await models.structured_call(
        IMPORTANCE,
        ImportanceScores,
        ImportanceScoringInputs(memories=sent),
        params=params,
        deterministic_first=_nothing_left,
        budget=budget,
    )
    if isinstance(answer, Uncertain):
        return Scored(tuple(found), called=True, uncertain=True)
    accepted, ignored = _accepted(answer, [m.id for m in sent])
    for index in range(len(memories)):
        if label(index) in accepted:
            found[index] = accepted[label(index)]
    return Scored(tuple(found), called=True, ignored=ignored)


# -- the run ------------------------------------------------------------------------------------


async def _fan_out(ctx: JobContext) -> JobOutput:
    """The recurring run: enqueue the job of every story with unscored memories."""
    async with ctx.db.connect() as conn:
        candidates = await records.stories_with_unscored(conn)
    scheduled = 0
    for story_id in candidates:
        async with ctx.db.begin() as conn:
            exists = await conn.scalar(select(stories.c.id).where(stories.c.id == story_id))
            # #784: asked inside the story's own partition, one story per transaction.
            if exists is not None and await records.has_unscored(conn, story_id):
                await schedule_in(conn, story_id)
                scheduled += 1
    return JobOutput(result={"stories": len(candidates), "scheduled": scheduled})


async def _run_story(ctx: JobContext, story_id: str) -> JobOutput:
    async with ctx.snapshot() as conn:
        if not await records.episodic_on(conn, story_id):
            return JobOutput(result={"scored": 0, "calls": 0, "module": "off"})
        found = await records.unscored(conn, story_id, MAX_PER_RUN + 1)
        batch = found[:MAX_PER_RUN]
        for memory in batch:
            await ctx.declare_input(conn, input_key(operations.name, memory.operation_id))
        routes = routes_of((await effective_configuration(conn, story_id, validate=False)).settings)
    if not batch:
        return JobOutput(result={"scored": 0, "calls": 0})
    models = bound()
    if models is None:
        raise NoModels("no Model Access Layer is bound for the importance_scoring job")
    route = routes.get(IMPORTANCE)
    params = BUILT_IN_PARAMS.merged(route.params if route is not None else None)
    budget = TurnBudget(max_calls=MAX_ATTEMPTS)
    with routing(routes):
        answer = await score(
            models, [(m.text, m.kind.value) for m in batch], params=params, budget=budget
        )
    scores = {
        memory.id: value
        for memory, value in zip(batch, answer.scores, strict=True)
        if value is not None
    }
    uncertain = sum(1 for m in batch if m.text.strip()) if answer.uncertain else 0
    unreturned = len(batch) - len(scores) - uncertain
    if answer.uncertain:
        logger.info("importance answer uncertain: %d memories left unscored", uncertain)
    if answer.ignored:
        logger.info("importance answer: %d unknown or repeated ids ignored", answer.ignored)
    more = len(found) > len(batch)
    written: dict[str, int] = {"scored": 0}

    def stage(op: Operation) -> None:
        async def step(conn: AsyncConnection) -> None:
            written["scored"] = await records.set_importance(conn, story_id, scores)
            if more:
                await schedule_in(conn, story_id)

        op.add_commit_step(step)

    return JobOutput(
        stage=stage,
        result={
            "calls": budget.used,
            "uncertain": uncertain,
            "unreturned": unreturned,
            "ignored": answer.ignored,
            "more": more,
        },
        result_of=lambda: dict(written),
    )


async def _run(ctx: JobContext) -> JobOutput:
    story_id = ctx.job.story_id
    if story_id is not None:
        return await _run_story(ctx, story_id)
    try:
        output = await _fan_out(ctx)
    except Exception as exc:
        await record(ctx, TASK_FAILED, type(exc).__name__)
        raise
    await record(ctx, TASK_OK)
    return output


IMPORTANCE_HANDLER = JobHandler(
    kind=IMPORTANCE,
    payload=NoPayload,
    run=_run,
    operation_kind=OperationKind.CONSOLIDATION,
    max_attempts=1,
)
IMPORTANCE_TASK = RecurringTask(IMPORTANCE, INTERVAL)

records.register_memory_hook(on_memories_written)


__all__ = [
    "BUILT_IN_PARAMS",
    "IMPORTANCE",
    "IMPORTANCE_HANDLER",
    "IMPORTANCE_TASK",
    "INTERVAL",
    "MAX_ATTEMPTS",
    "MAX_PER_RUN",
    "NoModels",
    "Scored",
    "bind",
    "bound",
    "coalesce_key",
    "label",
    "on_memories_written",
    "schedule_in",
    "score",
]
