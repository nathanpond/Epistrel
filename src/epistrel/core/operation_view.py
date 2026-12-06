"""One operation as the history API returns it: ``GET /operations/{id}`` (FR-CONC-6; #61).

The view answers "what happened to my request": the operation's kind, status, position (turn
and variant), the story's revision once it committed, who asked, when, the viewpoint its result
was produced for, its revalidation attempts (#47), its origin and, for an ingested batch, every
operation the batch committed together (#58). A committed Lite turn also reports its wait in its
story's queue and its delay to the first model call (``queued_ms``, ``first_call_offset_ms``,
from its turn report; #76). A story's genesis from a scenario keeps its full creation report
(#122) on its ``genesis`` operation, returned only to a read naming the ``omniscient``
viewpoint. Within the result window the stored result of
the operation's ``Idempotency-Key`` is included — for a viewpoint-bound result (a turn) only
when the read names that same viewpoint; another named character viewpoint is 409
``idempotency_conflict``, and a read naming none, or naming ``omniscient`` (which still gets
the eval hooks and read-set keys below, #534), gets the view without the result.

**Long-running operations (FR-EXT-16's status surface, M3 subset; #128).** The view names what
an operation was for (``label``) and its ``stages`` ``[{name, status, at}]``, each ``status``
one of ``pending``, ``running``, ``done``, ``failed`` or ``skipped`` and ``at`` when the stage
reached it (null while pending); an erasure's summary regeneration can also be ``partial``:

- ``genesis`` (label ``genesis``): ``validated``, ``snapshotted`` (``skipped`` for a blank
  story) and ``materialized``, all at the commit, since a story's creation is one transaction.
- a rating change's ``control`` operation (label ``rating_check``) or a reactivation check's
  (``reactivation_check``): ``checking``, then ``applied`` (``reactivated``) or ``refused``,
  from the check's ``rating_check_jobs`` row (#118, #120).
- an offboarding's ``control`` operation (label ``offboarding``): one stage per entity type
  in the job's processing order, from its ``offboarding_jobs`` row (#117: its progress index
  and current entry; ``at`` is the row's last update).
- an erasure (label ``erasure``): ``redacted``, ``ledger_written``, ``regenerated`` and
  ``rebuilt`` from ``operations.stage_log`` (#124). A catalog erasure touches no story, so its
  ``regenerated`` and ``rebuilt`` are ``skipped``; a story erasure's later stages are
  ``pending`` until the work after its commit records them.

- a staged turn (#212, FR-EXT-16; label ``staged_turn``, ``staged: true``): ``intent``,
  ``claim``, ``outcome``, ``completion`` and ``response`` from ``operations.stage_log``, each
  with the story's ``revision`` once the stage committed (the claim and the stored response
  change no story truth, so they carry the revision they left unchanged). The stage after the
  last recorded one is ``running`` while the turn is unfinished; the rest are ``pending``. A
  turn a discard abandoned (``turn_stage = abandoned``) shows its unrecorded stages
  ``skipped``. #1113 (ADR-236): a progressive turn (a ``speaker`` entry logged) shows one
  ``speaker`` stage per committed primary, then ``completion``, ``settlement`` (#1114,
  ADR-241: its deferred settlement, ``failed`` when it ended ``settlement_incomplete``) and
  ``response`` the same way (``skipped`` once it ended ``incomplete`` or a discard abandoned it,
  but a response stored for an incomplete one, which is ``done``).

Any other operation has no label and ``stages: []``.

**The read set (#136).** An operation that captured one reports ``read_set``: ``keys_count`` (the
query keys of its structured lookups, FR-CONC-11; 0 for a Lite turn), ``retrieved_count`` (rows
read as generation context only) and, to a read naming the ``omniscient`` viewpoint only, the
keys themselves (``{subject, predicate, object, holder, window, result_hash}``: ids and hashes);
``null`` for an operation with no read set.

**Eval hooks (#155).** A committed structured turn's ``turn_report.eval_hooks`` (FR-OBS-2: the
raw render's event ids, the verification verdicts, the repair rungs, the model calls by purpose
and the latency by stage) is returned to a read naming the ``omniscient`` viewpoint only, its
verdicts expanded from the report sections it names; ``null`` otherwise.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from epistrel.core.enums import (
    PROGRESSIVE_SETTLEMENT_STAGE,
    PROGRESSIVE_SPEAKER_STAGE,
    OperationKind,
    OperationStatus,
    StagedTurnStage,
)
from epistrel.core.errors import EpistrelError, IdempotencyConflict
from epistrel.core.idempotency import StoredResult, stored_result
from epistrel.core.readset import read_set_counts, stored_keys
from epistrel.core.settings_schema import OMNISCIENT
from epistrel.core.tables import offboarding_jobs, operations, rating_check_jobs
from epistrel.core.tables.rating_checks import RatingCheckKind, RatingCheckStatus


class StageStatus(StrEnum):
    """Where one stage of a long-running operation is."""

    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"
    PARTIAL = "partial"
    """Some of the stage's work was done and the rest degraded (an erasure's summary
    regeneration that rewrote some windows only, #124)."""


@dataclass(frozen=True, slots=True)
class Stage:
    """One stage of a long-running operation: its name, status and when it got there."""

    name: str
    status: StageStatus
    at: datetime | None
    revision: int | None = None
    """#212: a staged turn's stage only, the story's revision once the stage committed."""


class OperationLabel(StrEnum):
    """What a long-running operation was for (its ``kind`` alone does not say)."""

    GENESIS = "genesis"
    RATING_CHECK = "rating_check"
    REACTIVATION_CHECK = "reactivation_check"
    OFFBOARDING = "offboarding"
    ERASURE = "erasure"
    STAGED_TURN = "staged_turn"
    """#212: a turn that commits in stages (an effect on a ``synchronous`` provider)."""


GENESIS_STAGES = ("validated", "snapshotted", "materialized")
ERASURE_STAGES = ("redacted", "ledger_written", "regenerated", "rebuilt")
STORY_ONLY_ERASURE_STAGES = frozenset({"regenerated", "rebuilt"})
TURN_STAGES = ("intent", "claim", "outcome", "completion", "response")
"""#212: a staged turn's stages, in order (``stage_log`` names)."""
PROGRESSIVE_TAIL = ("completion", PROGRESSIVE_SETTLEMENT_STAGE, "response")
"""#1113: a progressive turn's stages after its speaker stages (#1114: its settlement after its
completion)."""


class OperationNotFound(EpistrelError):
    """No operation has the id a call names."""

    code = "not_found"
    http_status = 404


@dataclass(frozen=True, slots=True)
class ReadSetView:
    """An operation's read set as the view reports it (see the module docstring)."""

    keys_count: int
    retrieved_count: int
    keys: list[dict[str, Any]] | None = None


@dataclass(frozen=True, slots=True)
class OperationView:
    id: str
    story_id: str | None
    kind: str
    status: str
    narrative_turn: int | None
    turn_variant: int | None
    timeline_revision: int | None
    principal: str
    started_at: datetime
    committed_at: datetime | None
    viewpoint: str | None
    origin: str
    batch_operation_ids: list[str] | None
    attempts: list[dict[str, Any]]
    config_revisions: dict[str, Any] | None
    idempotency_key: str | None
    result: StoredResult | None = None
    queued_ms: int | None = None
    """A committed turn's wait in its story's queue (``None``: not queued, or not a turn; #76)."""
    first_call_offset_ms: int | None = None
    """A committed turn's delay from reaching the front to its first model call (#76)."""
    creation_report: dict[str, Any] | None = None
    """A story's ``genesis`` operation from a scenario: its full creation report (#122),
    returned only to a read naming the ``omniscient`` viewpoint."""
    label: OperationLabel | None = None
    """What a long-running operation was for (see the module docstring), else ``None``."""
    stages: list[Stage] = field(default_factory=list)
    """A long-running operation's stages, in order (see the module docstring)."""
    read_set: ReadSetView | None = None
    """The operation's read set (#136), ``None`` when it captured none."""
    eval_hooks: dict[str, Any] | None = None
    """A structured turn's eval hooks (#155), its verdicts expanded, returned only to a read
    naming the ``omniscient`` viewpoint."""
    staged: bool = False
    """#212: a staged turn (``operations.turn_stage`` set)."""
    perception: dict[str, Any] | None = None
    """#607: a structured turn's ``turn_report.perception`` (its level, the beats routed, the
    qualifiers repaired and each beat's ``trace``), returned only to a read naming the
    ``omniscient`` viewpoint."""
    degradation: list[str] | None = None
    """#1114 (ADR-241): a committed turn's final degradation steps (``turn_report.degradation``;
    a progressive turn's after its settlement, ``settlement_incomplete`` when it failed);
    ``None`` until its report is written, and for any other operation."""
    model_calls: list[dict[str, Any]] | None = None
    """#1114: a committed turn's model calls (``turn_report.model_calls``), as its response
    reports them."""
    budget: dict[str, Any] | None = None
    """#1114: a committed turn's budget report (``turn_report.budget``)."""
    elapsed_ms: int | None = None
    """#1114: a committed turn's elapsed time (``turn_report.elapsed_ms``)."""
    materialization: dict[str, Any] | None = None
    """#698: the deferred genesis content the operation materialized (a backfill's, or a
    configuration change's control operation): the full report (its entries) to a read naming
    the ``omniscient`` viewpoint, its ``card`` (the counts) to any other."""
    delivered: list[Any] | None = None
    """#1115: a progressive turn's delivered parts for the read's viewpoint
    (``core.delivery.Part``), and on a long poll (``?wait=``) any turn's (``[]`` for a
    ``whole`` turn); ``None`` otherwise."""


INGESTED = "ingested"


async def read_operation(
    db: AsyncEngine, operation_id: str, *, viewpoint: str | None = None
) -> OperationView:
    """The view of ``operation_id``; see the module docstring."""
    async with db.connect() as conn:
        row = (
            await conn.execute(select(operations).where(operations.c.operation_id == operation_id))
        ).one_or_none()
        if row is None:
            raise OperationNotFound(
                f"operation {operation_id} does not exist", {"operation_id": operation_id}
            )
        batch: list[str] | None = None
        if row.origin == INGESTED and row.committed_at is not None:
            # A batch commits in one transaction: its operations share ``committed_at``.
            batch = list(
                await conn.scalars(
                    select(operations.c.operation_id)
                    .where(
                        operations.c.story_id == row.story_id,
                        operations.c.origin == INGESTED,
                        operations.c.committed_at == row.committed_at,
                    )
                    .order_by(operations.c.narrative_turn, operations.c.operation_id)
                )
            )
        result = await stored_result(conn, operation_id)
        label, stages = await _stages(conn, row)
    if result is not None and row.viewpoint is not None and viewpoint != row.viewpoint:
        # An omniscient read of another viewpoint's result omits it but keeps the eval hooks
        # and read-set keys (#534); another named viewpoint is a key conflict.
        if viewpoint is not None and not _omniscient(viewpoint):
            raise IdempotencyConflict(
                "the operation's result was produced for another output viewpoint",
                {"reason": "viewpoint"},
            )
        result = None
    return OperationView(
        id=row.operation_id,
        story_id=row.story_id,
        kind=str(row.kind),
        status=str(row.status),
        narrative_turn=row.narrative_turn,
        turn_variant=row.turn_variant,
        timeline_revision=row.timeline_revision,
        principal=row.principal,
        started_at=row.started_at,
        committed_at=row.committed_at,
        viewpoint=row.viewpoint,
        origin=row.origin,
        batch_operation_ids=batch,
        attempts=list(row.attempts or []),
        config_revisions=row.config_revisions,
        idempotency_key=row.idempotency_key,
        result=result,
        queued_ms=_report_ms(row.turn_report, "queued_ms"),
        first_call_offset_ms=_report_ms(row.turn_report, "first_call_offset_ms"),
        creation_report=_creation_report(row, viewpoint),
        label=label,
        stages=stages,
        read_set=_read_set(row.read_set, viewpoint),
        eval_hooks=expanded_eval_hooks(row.turn_report) if _omniscient(viewpoint) else None,
        staged=row.turn_stage is not None,
        perception=_perception(row.turn_report) if _omniscient(viewpoint) else None,
        materialization=_materialization(row.turn_report, viewpoint),
        **_settled(row),
    )


def _settled(row: Any) -> dict[str, Any]:
    """#1114 (ADR-241): a committed turn's final ``degradation``, ``model_calls``, ``budget`` and
    ``elapsed_ms`` from its turn report (none for another operation, or before the report);
    codes, ids and counts only."""
    report = row.turn_report
    if str(row.kind) != OperationKind.TURN.value or not isinstance(report, dict):
        return {}
    if "model_calls" not in report:
        return {}
    degradation = report.get("degradation")
    calls = report.get("model_calls")
    budget = report.get("budget")
    return {
        "degradation": [str(d) for d in degradation] if isinstance(degradation, list) else None,
        "model_calls": [dict(c) for c in calls if isinstance(c, dict)]
        if isinstance(calls, list)
        else None,
        "budget": dict(budget) if isinstance(budget, dict) else None,
        "elapsed_ms": _report_ms(report, "elapsed_ms"),
    }


def _materialization(report: Any, viewpoint: str | None) -> dict[str, Any] | None:
    """#698: an operation's materialization report, projected for ``viewpoint``."""
    from epistrel.core.genesis.deferred import card

    found = report.get("materialization") if isinstance(report, dict) else None
    if not isinstance(found, dict):
        return None
    return dict(found) if _omniscient(viewpoint) else card(found)


def _perception(report: Any) -> dict[str, Any] | None:
    """#607: a turn report's ``perception`` section, when it has one."""
    if not isinstance(report, dict):
        return None
    found = report.get("perception")
    return dict(found) if isinstance(found, dict) else None


@dataclass(frozen=True, slots=True)
class OperationSummary:
    """#681: one operation as a list shows it (``OperationView``'s summary fields)."""

    id: str
    story_id: str | None
    kind: str
    label: OperationLabel | None
    status: str
    staged: bool
    narrative_turn: int | None
    turn_variant: int | None
    principal: str
    started_at: datetime
    committed_at: datetime | None


@dataclass(frozen=True, slots=True)
class OperationPage:
    """#681: a page of a story's operations by id, and the id to continue after (``None`` on
    the last page)."""

    story_id: str
    items: list[OperationSummary]
    next_after: str | None


LIST_LIMIT_MAX = 200
LIST_LIMIT_DEFAULT = 50


async def list_operations(
    db: AsyncEngine,
    story_id: str,
    *,
    label: OperationLabel | None = None,
    kind: str | None = None,
    status: str | None = None,
    since: datetime | None = None,
    until: datetime | None = None,
    after_id: str | None = None,
    limit: int = LIST_LIMIT_DEFAULT,
) -> OperationPage:
    """#681: ``story_id``'s operations by id after ``after_id``, of ``label`` (derived as the
    by-id read derives it), ``kind`` and ``status``, started within ``[since, until)``: a page
    of ``limit``. 404 for an unknown story."""
    from epistrel.core.errors import StoryNotFound
    from epistrel.core.tables import stories

    limit = max(1, min(LIST_LIMIT_MAX, limit))
    o = operations.c
    where: list[Any] = [o.story_id == story_id]
    if kind is not None:
        where.append(o.kind == kind)
    if status is not None:
        where.append(o.status == status)
    if since is not None:
        where.append(o.started_at >= since)
    if until is not None:
        where.append(o.started_at < until)
    if label is OperationLabel.STAGED_TURN:
        where.append(o.turn_stage.is_not(None))
    elif label is OperationLabel.GENESIS:
        where.append(o.kind == OperationKind.GENESIS.value)
    elif label is not None:
        where.append(o.kind == OperationKind.CONTROL.value)
    found: list[OperationSummary] = []
    more = False
    cursor = after_id
    async with db.connect() as conn:
        if await conn.scalar(select(stories.c.id).where(stories.c.id == story_id)) is None:
            raise StoryNotFound(f"story {story_id} does not exist", {"story_id": story_id})
        while not more:
            query = select(operations).where(*where)
            if cursor is not None:
                query = query.where(o.operation_id > cursor)
            batch = list(await conn.execute(query.order_by(o.operation_id).limit(LIST_LIMIT_MAX)))
            if not batch:
                break
            for row in batch:
                cursor = row.operation_id
                labelled, _ = await _stages(conn, row)
                if label is not None and labelled is not label:
                    continue
                if len(found) == limit:
                    more = True
                    break
                found.append(
                    OperationSummary(
                        id=row.operation_id,
                        story_id=row.story_id,
                        kind=str(row.kind),
                        label=labelled,
                        status=str(row.status),
                        staged=row.turn_stage is not None,
                        narrative_turn=row.narrative_turn,
                        turn_variant=row.turn_variant,
                        principal=row.principal,
                        started_at=row.started_at,
                        committed_at=row.committed_at,
                    )
                )
            if len(batch) < LIST_LIMIT_MAX:
                break
    return OperationPage(story_id, found, found[-1].id if more and found else None)


def expanded_eval_hooks(report: Any) -> dict[str, Any] | None:
    """A turn report's ``eval_hooks`` (#155) with its ``verdicts`` expanded from the report
    sections it names (``{"sections": ["verify", ...]}``: the hooks reference the verdicts
    rather than copy them); ``None`` when the report has none."""
    if not isinstance(report, dict):
        return None
    hooks = report.get("eval_hooks")
    if not isinstance(hooks, dict):
        return None
    pointer = hooks.get("verdicts")
    sections = pointer.get("sections", []) if isinstance(pointer, dict) else []
    verdicts: list[Any] = []
    for name in sections:
        section = report.get(name)
        if isinstance(section, dict):
            verdicts += list(section.get("verdicts") or [])
    return {**hooks, "verdicts": verdicts}


def _omniscient(viewpoint: str | None) -> bool:
    return viewpoint is not None and viewpoint.strip().casefold() == OMNISCIENT


def _read_set(document: Any, viewpoint: str | None) -> ReadSetView | None:
    """Counts for every read; the keys for an omniscient one only (#136)."""
    if document is None:
        return None
    counts = read_set_counts(document)
    return ReadSetView(
        keys_count=counts["keys_count"],
        retrieved_count=counts["retrieved_count"],
        keys=[k.view() for k in stored_keys(document)] if _omniscient(viewpoint) else None,
    )


async def _stages(conn: AsyncConnection, row: Any) -> tuple[OperationLabel | None, list[Stage]]:
    """The label and stages of ``row``'s operation (see the module docstring)."""
    if row.turn_stage is not None:
        return OperationLabel.STAGED_TURN, _turn_stages(row)
    if str(row.kind) == OperationKind.GENESIS.value:
        return OperationLabel.GENESIS, _genesis_stages(row)
    if str(row.kind) != OperationKind.CONTROL.value:
        return None, []
    check = (
        await conn.execute(
            select(rating_check_jobs).where(rating_check_jobs.c.operation_id == row.operation_id)
        )
    ).first()
    if check is not None:
        return _check_stages(check)
    offboarding = (
        await conn.execute(
            select(offboarding_jobs).where(offboarding_jobs.c.operation_id == row.operation_id)
        )
    ).first()
    if offboarding is not None:
        return OperationLabel.OFFBOARDING, _offboarding_stages(offboarding)
    logged = [s for s in (row.stage_log or []) if isinstance(s, dict)]
    if any(s.get("stage") == ERASURE_STAGES[0] for s in logged):
        return OperationLabel.ERASURE, _erasure_stages(row, logged)
    return None, []


def _genesis_stages(row: Any) -> list[Stage]:
    """A story's creation is one transaction: every stage ends at its commit."""
    status = _terminal(str(row.status))
    from_scenario = isinstance(row.turn_report, dict) and "creation_report" in row.turn_report
    return [
        Stage(
            name,
            StageStatus.SKIPPED if name == "snapshotted" and not from_scenario else status,
            row.committed_at,
        )
        for name in GENESIS_STAGES
    ]


def _terminal(status: str) -> StageStatus:
    """A stage status for work that ended with its operation (``committed`` is done)."""
    if status == OperationStatus.COMMITTED.value:
        return StageStatus.DONE
    if status == OperationStatus.IN_FLIGHT.value:
        return StageStatus.RUNNING
    return StageStatus.FAILED


def _check_stages(check: Any) -> tuple[OperationLabel, list[Stage]]:
    """A rating or reactivation check: ``checking``, then its outcome (#118, #120)."""
    reactivation = str(check.kind) == RatingCheckKind.REACTIVATION.value
    label = OperationLabel.REACTIVATION_CHECK if reactivation else OperationLabel.RATING_CHECK
    passed = (
        RatingCheckStatus.REACTIVATED.value if reactivation else RatingCheckStatus.APPLIED.value
    )
    status = str(check.status)
    checking = Stage("checking", StageStatus.RUNNING, check.started_at)
    outcome = Stage(passed, StageStatus.PENDING, None)
    if status == RatingCheckStatus.FAILED.value:
        checking = Stage("checking", StageStatus.FAILED, check.finished_at)
        outcome = Stage(passed, StageStatus.SKIPPED, check.finished_at)
    elif status != RatingCheckStatus.CHECKING.value:
        checking = Stage("checking", StageStatus.DONE, check.finished_at)
        outcome = Stage(status, StageStatus.DONE, check.finished_at)
    return label, [checking, outcome]


def _offboarding_stages(job: Any) -> list[Stage]:
    """One stage per entity type, in the snapshot's processing order (#117)."""
    snapshot = [e for e in (job.snapshot or []) if isinstance(e, dict)]
    progress = job.progress if isinstance(job.progress, dict) else {}
    done = int(progress.get("index") or 0)
    status = str(job.status)
    order: dict[str, list[int]] = {}
    for index, entry in enumerate(snapshot):
        order.setdefault(str(entry.get("type")), []).append(index)
    stages: list[Stage] = []
    for name, indexes in order.items():
        if indexes[-1] < done:
            stages.append(Stage(name, StageStatus.DONE, job.updated_at))
        elif status == "failed":
            failed = indexes[0] <= done
            stages.append(
                Stage(
                    name,
                    StageStatus.FAILED if failed else StageStatus.SKIPPED,
                    job.finished_at or job.updated_at,
                )
            )
        elif indexes[0] <= done and status == "running":
            stages.append(Stage(name, StageStatus.RUNNING, job.updated_at))
        else:
            stages.append(Stage(name, StageStatus.PENDING, None))
    return stages


def _erasure_stages(row: Any, logged: list[dict[str, Any]]) -> list[Stage]:
    """An erasure's recorded stages, in their canonical order (#124)."""
    recorded = {str(s.get("stage")): s for s in logged}
    catalog = row.story_id is None
    stages: list[Stage] = []
    for name in ERASURE_STAGES:
        entry = recorded.get(name)
        if entry is not None:
            stages.append(Stage(name, _recorded(entry.get("status")), _at(entry, row)))
        elif catalog and name in STORY_ONLY_ERASURE_STAGES:
            stages.append(Stage(name, StageStatus.SKIPPED, row.committed_at))
        elif name == "ledger_written":
            # A reapply (#125) writes no new ledger entry: the ledger already holds it.
            stages.append(Stage(name, StageStatus.SKIPPED, row.committed_at))
        else:
            stages.append(Stage(name, StageStatus.PENDING, None))
    return stages


def _turn_stages(row: Any) -> list[Stage]:
    """A staged turn's recorded stages in their order (#212; see the module docstring)."""
    logged = [s for s in (row.stage_log or []) if isinstance(s, dict)]
    recorded = {
        str(s.get("stage")): s
        for s in logged
        if s.get("stage") in (*TURN_STAGES, PROGRESSIVE_SETTLEMENT_STAGE)
    }
    abandoned = str(row.turn_stage) == StagedTurnStage.ABANDONED.value
    stages: list[Stage] = []
    running = False
    names: tuple[str, ...] = TURN_STAGES
    if any(s.get("stage") == PROGRESSIVE_SPEAKER_STAGE for s in logged):
        # #1113: a progressive turn's speaker stages, then its completion and response.
        for spoke in logged:
            if spoke.get("stage") != PROGRESSIVE_SPEAKER_STAGE:
                continue
            at_revision = spoke.get("revision")
            stages.append(
                Stage(
                    PROGRESSIVE_SPEAKER_STAGE,
                    _recorded(spoke.get("status")),
                    _at(spoke, row),
                    at_revision if isinstance(at_revision, int) else None,
                )
            )
        names = PROGRESSIVE_TAIL
    for name in names:
        entry = recorded.get(name)
        if (
            entry is None
            and name == PROGRESSIVE_SETTLEMENT_STAGE
            and str(row.turn_stage) == StagedTurnStage.COMPLETED.value
        ):
            continue  # a progressive turn completed before #1114 settled in its completion
        if entry is not None:
            revision = entry.get("revision")
            stages.append(
                Stage(
                    name,
                    _recorded(entry.get("status")),
                    _at(entry, row),
                    revision if isinstance(revision, int) else None,
                )
            )
        elif abandoned:
            stages.append(Stage(name, StageStatus.SKIPPED, None))
        elif not running:
            running = True
            stages.append(Stage(name, StageStatus.RUNNING, None))
        else:
            stages.append(Stage(name, StageStatus.PENDING, None))
    return stages


def _recorded(value: Any) -> StageStatus:
    """A recorded stage's status (an unknown value reads as ``failed``)."""
    try:
        return StageStatus(str(value))
    except ValueError:
        return StageStatus.FAILED


def _at(entry: dict[str, Any], row: Any) -> datetime | None:
    """A recorded stage's time; the commit's for an entry written before stages had one."""
    value = entry.get("at")
    if isinstance(value, str):
        return datetime.fromisoformat(value)
    committed: datetime | None = row.committed_at
    return committed


def _creation_report(row: Any, viewpoint: str | None) -> dict[str, Any] | None:
    """A genesis operation's persisted creation report (#122), for an omniscient read only."""
    if str(row.kind) != OperationKind.GENESIS.value or not isinstance(row.turn_report, dict):
        return None
    if viewpoint is None or viewpoint.strip().casefold() != OMNISCIENT:
        return None
    found = row.turn_report.get("creation_report")
    return found if isinstance(found, dict) else None


def _report_ms(report: Any, name: str) -> int | None:
    """An integer field of the turn report (``operations.turn_report``), if recorded."""
    value = report.get(name) if isinstance(report, dict) else None
    return value if isinstance(value, int) else None


__all__ = [
    "ERASURE_STAGES",
    "GENESIS_STAGES",
    "LIST_LIMIT_DEFAULT",
    "LIST_LIMIT_MAX",
    "TURN_STAGES",
    "OperationLabel",
    "OperationNotFound",
    "OperationPage",
    "OperationSummary",
    "OperationView",
    "Stage",
    "StageStatus",
    "list_operations",
    "read_operation",
]
