"""Declared salience's post-commit shadow sample (#1108, ADR-233; ``core.commit.salience_shadow``).

A ``commitment.salience = declared`` turn drawn as a sample (``Checked.salience_shadow``, at the
deployment's ``salience_shadow_sample_rate``) enqueues one ``salience_shadow`` job in its commit
(``enqueue_shadow``). The job runs after the commit, under its own budget (never the turn's):
it reads the sampled turn's observable beats (``say``, ``do``, narration; never the player's
input, a ``think`` or a ``latent``) and its report's ``commit.salience.spans`` (the spans the
turn took), calls ``detect_salience`` at ``rules_and_model`` once per render (the narrator's
beats, then the characters'), as the story's ``salience_detection`` route configures it, and
writes the sample into the turn's report (``core.commit.salience_shadow.write_sample``): the
model's salient spans the turn's spans missed. A failed call is a ``failed`` sample. A turn
truncated or erased before the job runs gets no sample. Logs carry counts only (invariant 3).
"""

from __future__ import annotations

import logging
from typing import Any, cast

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from epistrel.core.commit import salience_shadow as samples
from epistrel.core.enums import OperationKind, RecordProvenance
from epistrel.core.memory.records import beats_of_operation
from epistrel.core.profiles.effective import effective_configuration
from epistrel.core.tables import operations
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.commit.salience import (
    SALIENCE_FAILED,
    SALIENCE_KINDS,
    SALIENCE_SKIPPED,
    Beat,
    detect_salience,
    salience_bias,
)
from epistrel.orchestrator.jobs.types import JobContext, JobHandler, JobOutput
from epistrel.orchestrator.models.config import routes_of
from epistrel.orchestrator.models.registry import SceneContext

log = logging.getLogger(__name__)

SHADOW_JOB = "salience_shadow"
SHADOW_MAX_CALLS = 2
"""A sample's own budget: the narrator's render and the characters'."""


class ShadowPayload(BaseModel):
    """The job's payload: the sampled turn's operation (ids only)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    operation_id: str


async def enqueue_shadow(conn: AsyncConnection, story_id: str, operation_id: str) -> None:
    """Enqueue the sampled turn's ``salience_shadow`` job in the turn's commit; it runs after
    the commit."""
    # Imported here: ``jobs.handlers`` registers ``SHADOW_HANDLER`` and ``jobs.queue`` imports
    # ``jobs.handlers`` (as ``verify.extraction.enqueue_shadow``, #499).
    from epistrel.orchestrator.jobs import queue

    await queue.enqueue(
        conn,
        SHADOW_JOB,
        ShadowPayload(operation_id=operation_id),
        story_id=story_id,
        coalesce_key=f"{SHADOW_JOB}:{operation_id}",
    )


class ShadowUnbound(RuntimeError):
    """No Model Access Layer is bound in this process (``verify.extraction.bind``)."""


async def _run_shadow(ctx: JobContext) -> JobOutput:
    from epistrel.orchestrator.verify import extraction

    payload = cast(ShadowPayload, ctx.payload)
    story_id = ctx.job.story_id or ""
    async with ctx.snapshot() as conn:
        report = await conn.scalar(
            select(operations.c.turn_report).where(
                operations.c.operation_id == payload.operation_id,
                operations.c.story_id == story_id,
                operations.c.kind == OperationKind.TURN.value,
            )
        )
        commit = report.get("commit") if isinstance(report, dict) else None
        found = commit.get("salience") if isinstance(commit, dict) else None
        if not isinstance(found, dict) or found.get("shadow") != samples.PENDING:
            return JobOutput(result={"sampled": 0, "reason": "not_pending"})
        await ctx.declare_input(conn, f"{operations.name}:{payload.operation_id}")
        taken = samples.spans_of(found.get("spans"))
        settings = (await effective_configuration(conn, story_id, validate=False)).settings
        recorded = [
            b
            for b in await beats_of_operation(conn, payload.operation_id)
            if b.kind in SALIENCE_KINDS
            and b.provenance != RecordProvenance.PLAYER
            and b.beat is not None
        ]
    models = extraction.bound()
    if models is None:
        raise ShadowUnbound("no Model Access Layer is bound for the salience_shadow job")
    budget = TurnBudget(max_calls=SHADOW_MAX_CALLS)
    groups = [
        [b for b in recorded if b.kind == "narration"],
        [b for b in recorded if b.kind != "narration"],
    ]
    model: list[samples.Span] = []
    status = samples.SAMPLED
    for group in groups:
        if not group:
            continue
        verdict = await detect_salience(
            [Beat(int(b.beat or 0), b.kind, b.text) for b in group],
            SceneContext(),
            mode="rules_and_model",
            models=models,
            budget=budget,
            routes=routes_of(settings),
            bias=salience_bias(settings),
        )
        if SALIENCE_FAILED in verdict.degradation or SALIENCE_SKIPPED in verdict.degradation:
            status = samples.FAILED
        model += [(s.span.beat, s.span.start, s.span.end) for s in verdict.salient]
    missed = samples.missed(model, taken) if status == samples.SAMPLED else []
    log.debug("salience shadow: %d model spans, %d missed (%s)", len(model), len(missed), status)
    written: dict[str, bool] = {}

    def stage(op: Any) -> None:
        async def step(conn: AsyncConnection) -> None:
            written["written"] = await samples.write_sample(
                conn,
                story_id,
                payload.operation_id,
                status=status,
                model=model if status == samples.SAMPLED else (),
                missed_spans=missed,
            )

        op.add_commit_step(step)

    result = {"status": status, "model_salient": len(model), "missed": len(missed)}
    return JobOutput(
        stage=stage,
        result=result,
        result_of=lambda: {**result, "written": written.get("written", False)},
    )


SHADOW_HANDLER = JobHandler(kind=SHADOW_JOB, payload=ShadowPayload, run=_run_shadow, max_attempts=1)
"""The post-commit salience shadow sample (#1108): one ``maintenance`` operation per sampled
turn."""


__all__ = [
    "SHADOW_HANDLER",
    "SHADOW_JOB",
    "ShadowPayload",
    "ShadowUnbound",
    "enqueue_shadow",
]
