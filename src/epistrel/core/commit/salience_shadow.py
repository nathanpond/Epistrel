"""Declared salience's shadow samples and their report (#1108, ADR-233; FR-COMMIT-3,
NFR-QUAL-4).

Under ``commitment.salience = declared`` the render declares what it makes salient and the
``salience_detection`` purpose is only a gated backstop. A deployment-set share of those turns
(``salience_shadow_sample_rate``, 0.1, drawn from the operation id) is a **shadow sample**: the
turn's report marks ``turn_report.commit.salience.shadow`` ``pending`` and records the located
spans the turn's salience took (``spans``: ``[beat, start, end]``, offsets only), and after the
commit the ``salience_shadow`` job (``orchestrator.commit.salience_shadow``) runs the model
salience over the turn's observable beats under its own budget.

**A sample** (``write_sample``) is written into the **sampled turn's** report, in the job's
commit, and only while that turn is on the story's active timeline: ``shadow`` (``sampled``, or
``failed`` when the model call failed), ``shadow_model`` (the salient spans the model found) and
``shadow_missed`` (those no span the turn took covers: same beat, sharing at least half of the
shorter span, as E-05 scores a hit), with ``shadow_missed_spans`` (``[beat, start, end]``).
No new table: a sample lives and dies with its turn's report (truncation, pruning, erasure and
story deletion treat it as they treat the report).

**The report** (``report``, ``GET /admin/evals/salience-shadow``): over a window (``from``/
``to``, 30 days back by default, by the turn's commit time) and optionally one story, it sums
the active turn reports' samples (``samples``, ``failed``, ``model_salient``, ``missed``,
``miss_rate``: missed spans over the model's salient spans) and, beside them, the declarations
of every ``declared`` turn in the window (``declared``, ``unlocated``, ``backstop_beats``,
``backstop_calls``). Ids, counts and offsets only, never story text (invariant 3).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from epistrel.core import clock
from epistrel.core.enums import OperationKind
from epistrel.core.erasure.index import index_records
from epistrel.core.erasure.records import operation_record
from epistrel.core.errors import InvalidRequest
from epistrel.core.membership import active_operation
from epistrel.core.tables import operations

DEFAULT_WINDOW = timedelta(days=30)
PENDING = "pending"
SAMPLED = "sampled"
FAILED = "failed"

Span = tuple[int, int, int]
"""A located span: ``(beat, start, end)``."""


def covers(a: Span, b: Span) -> bool:
    """Whether two spans are on the same beat and share at least half of the shorter one (E-05's
    hit, ``evals.metrics.hits``)."""
    if a[0] != b[0]:
        return False
    shared = min(a[2], b[2]) - max(a[1], b[1])
    shorter = min(a[2] - a[1], b[2] - b[1])
    return shared > 0 and shorter > 0 and shared * 2 >= shorter


def missed(model: Sequence[Span], taken: Sequence[Span]) -> list[Span]:
    """The model's salient spans no span the turn took covers."""
    return [m for m in model if not any(covers(m, t) for t in taken)]


def spans_of(value: Any) -> list[Span]:
    """The ``[beat, start, end]`` triples of a report's ``spans`` (anything else skipped)."""
    found: list[Span] = []
    for item in value if isinstance(value, list) else []:
        if (
            isinstance(item, list)
            and len(item) == 3
            and all(isinstance(n, int) and not isinstance(n, bool) for n in item)
        ):
            found.append((item[0], item[1], item[2]))
    return found


def _salience_of(report: Any) -> dict[str, Any] | None:
    commit = report.get("commit") if isinstance(report, dict) else None
    found = commit.get("salience") if isinstance(commit, dict) else None
    return found if isinstance(found, dict) else None


async def write_sample(
    conn: AsyncConnection,
    story_id: str,
    operation_id: str,
    *,
    status: str,
    model: Sequence[Span] = (),
    missed_spans: Sequence[Span] = (),
) -> bool:
    """Write one sample into the turn ``operation_id``'s report (see the module docstring);
    ``False`` when that turn is not on the active timeline or has no pending sample."""
    if status not in (SAMPLED, FAILED):
        raise ValueError(f"unknown salience shadow status {status!r}")
    report = await conn.scalar(
        select(operations.c.turn_report).where(
            operations.c.operation_id == operation_id,
            operations.c.story_id == story_id,
            active_operation(operations),
        )
    )
    found = _salience_of(report)
    if found is None or found.get("shadow") != PENDING:
        return False
    assert isinstance(report, dict)  # noqa: S101 - _salience_of read it as one
    sample = {
        **found,
        "shadow": status,
        "shadow_model": len(model),
        "shadow_missed": len(missed_spans),
        "shadow_missed_spans": [list(s) for s in missed_spans],
    }
    updated = {**report, "commit": {**report["commit"], "salience": sample}}
    await conn.execute(
        update(operations)
        .where(operations.c.operation_id == operation_id)
        .values(turn_report=updated)
    )
    await index_records(
        conn,
        [
            operation_record(
                SimpleNamespace(operation_id=operation_id, story_id=story_id, turn_report=updated)
            )
        ],
    )
    return True


@dataclass(frozen=True, slots=True)
class SalienceShadowReport:
    """The report (see the module docstring)."""

    window_from: datetime
    window_to: datetime
    story_id: str | None
    samples: int
    failed: int
    pending: int
    model_salient: int
    missed: int
    miss_rate: float | None
    declared_turns: int
    declared: int
    unlocated: int
    backstop_beats: int
    backstop_calls: int


def _count(found: dict[str, Any], key: str) -> int:
    value = found.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


async def report(
    conn: AsyncConnection,
    *,
    window_from: datetime | None = None,
    window_to: datetime | None = None,
    story_id: str | None = None,
) -> SalienceShadowReport:
    """The salience shadow report over the window (see the module docstring)."""
    to = window_to or clock.now()
    start = window_from or clock.window_start(to, DEFAULT_WINDOW)
    if start > to:
        raise InvalidRequest(
            "the window's from is not after its to", {"field": "from", "reason": "after_to"}
        )
    o = operations
    salience = o.c.turn_report["commit"]["salience"]
    where = [
        o.c.kind == OperationKind.TURN.value,
        active_operation(o),
        o.c.committed_at.is_not(None),
        o.c.committed_at >= start,
        o.c.committed_at <= to,
        salience["declared"].is_not(None),
    ]
    if story_id is not None:
        where.append(o.c.story_id == story_id)
    rows = (await conn.execute(select(salience).where(*where))).scalars().all()
    samples = failed = pending = model_salient = missed_total = 0
    declared = unlocated = backstop_beats = backstop_calls = 0
    for found in rows:
        if not isinstance(found, dict):
            continue
        counts = found.get("declared")
        if isinstance(counts, dict):
            declared += _count(counts, "declared")
            unlocated += _count(counts, "unlocated")
            backstop_beats += _count(counts, "backstop_beats")
            backstop_calls += _count(counts, "backstop_calls")
        status = found.get("shadow")
        if status == SAMPLED:
            samples += 1
            model_salient += _count(found, "shadow_model")
            missed_total += _count(found, "shadow_missed")
        elif status == FAILED:
            failed += 1
        elif status == PENDING:
            pending += 1
    return SalienceShadowReport(
        window_from=start,
        window_to=to,
        story_id=story_id,
        samples=samples,
        failed=failed,
        pending=pending,
        model_salient=model_salient,
        missed=missed_total,
        miss_rate=None if not model_salient else missed_total / model_salient,
        declared_turns=len(rows),
        declared=declared,
        unlocated=unlocated,
        backstop_beats=backstop_beats,
        backstop_calls=backstop_calls,
    )


__all__ = [
    "DEFAULT_WINDOW",
    "FAILED",
    "PENDING",
    "SAMPLED",
    "SalienceShadowReport",
    "Span",
    "covers",
    "missed",
    "report",
    "spans_of",
    "write_sample",
]
