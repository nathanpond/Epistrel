"""``GET /operations/{id}``: one operation through the history API (FR-CONC-6; #61).

The reference a retry gets after the idempotency result window points here. A thin handler
over ``Engine.get_operation``.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Header, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from epistrel.api.deps import ContextDep, EngineDep, OperationId, StoryId
from epistrel.api.iso import IsoDateTime
from epistrel.api.routes.history import ItemModel, item_model
from epistrel.core import delivery
from epistrel.core.enums import OperationKind, OperationStatus
from epistrel.core.genesis.models import CreationReport
from epistrel.core.ids import ULID_PATTERN
from epistrel.core.operation_view import (
    LIST_LIMIT_DEFAULT,
    LIST_LIMIT_MAX,
    OperationLabel,
    OperationPage,
    OperationSummary,
    OperationView,
    Stage,
    StageStatus,
)

router = APIRouter(prefix="/operations", tags=["operations"])

OPERATION_DESCRIPTION = (
    "An operation's kind, status (`in_flight`, `committed`, `abandoned` or `failed`), position "
    "(`narrative_turn`, `turn_variant`), the story's `timeline_revision` once it committed, the "
    "requesting principal, its timestamps, revalidation `attempts`, `config_revisions`, "
    "`origin` (`generated` or `ingested`) and, for an ingested batch, `batch_operation_ids`. "
    "A committed Lite turn reports `queued_ms` (its wait in the story's turn queue, null when "
    "it was not queued) and `first_call_offset_ms` (from reaching the front to its first model "
    "call). A story's `genesis` operation from a scenario carries its full `creation_report` "
    "(every entry, deferred item and inactive setting) to a read with `?viewpoint=omniscient` "
    "only; otherwise it is null."
    "\n\nA long-running operation names what it was for in `label` and lists its `stages`, "
    "each `{name, status, at}` with `status` one of `pending`, `running`, `done`, `failed`, "
    "`skipped` (or `partial`, for an erasure's summary regeneration that rewrote only some "
    "windows) and `at` null while pending: a story's `genesis` (`validated`, `snapshotted`, "
    "`skipped` for a blank story, `materialized`); a rating change's `rating_check` or an edit's "
    "`reactivation_check` (`checking`, then `applied`/`reactivated` or `refused`); an "
    "`offboarding` (one stage per entity type, in processing order); and an `erasure` "
    "(`redacted`, `ledger_written`, `regenerated`, `rebuilt`; a catalog erasure skips the last "
    "two). A staged turn (a turn with an effect on a `synchronous` write-capable provider, "
    "FR-EXT-16) carries `staged: true` and the label `staged_turn`, with the stages `intent`, "
    "`claim`, `outcome`, `completion` and `response`, each also carrying the story's "
    "`revision` once it committed; the stage after the last recorded one is `running` while "
    "the turn is incomplete, and a turn a discard abandoned shows the rest `skipped`. A "
    "progressive turn (`delivery: progressive`) shows one `speaker` stage per primary, then "
    "`completion` (the last delivery), `settlement` (its deferred epistemic work, after which "
    "the story's slot is free; `failed` when the turn ended `settlement_incomplete`) and "
    "`response`. Every other operation has a null `label` and no stages."
    "\n\nA committed turn reports its final `degradation` (step codes), `model_calls`, "
    "`budget` and `elapsed_ms` once its report is written (a progressive turn's after its "
    "settlement); they are null before that and for every other operation. A progressive "
    "turn whose settlement was interrupted (its process stopped) reports `degradation` "
    "with `settlement_incomplete`, and its `model_calls`, `budget` and `elapsed_ms` stay "
    "null: they were never stored."
    "\n\nAn operation that captured a read set reports `read_set`: `keys_count` (the query "
    "keys a structured turn's verdict, precondition and blocker lookups recorded, empty "
    "results included; 0 for a Lite turn), `retrieved_count` (rows read as generation context "
    "only) and, with `?viewpoint=omniscient` only, the `keys` themselves (`subject`, "
    "`predicate`, `object`, `holder`, `window`, `result_hash`); otherwise `keys` is null. "
    "`read_set` is null for an operation with no read set."
    "\n\nA committed structured turn reports `eval_hooks` to a read with "
    "`?viewpoint=omniscient` only (FR-OBS-2): `raw_render_event_ids`, the verification "
    "`verdicts`, the `repair_rungs`, `model_calls_by_purpose` and `latency_ms_by_stage`; "
    "otherwise it is null."
    "\n\nA progressive turn (`delivery: progressive`, #1115) reports `delivered`: the parts "
    "it has delivered so far, each `{character_id, beats, message_part, timeline_revision}` "
    "(a speaker stage's beats for the read's viewpoint, or a character turn's own output "
    "viewpoint when the read names none; the follow-up narrator's part, once the turn "
    "completed, has `character_id` null), the same parts `GET /operations/{id}/stream` sends. "
    "An omniscient turn's parts go only to a read naming `?viewpoint=omniscient` (FR-RESP-12: "
    "omniscient output is never a default); a read naming no viewpoint gets `delivered: []`, "
    "as it gets `result` null. With `wait` "
    f"({delivery.WAIT_MIN_S} to {delivery.WAIT_MAX_S} seconds) the read is a long poll: it "
    "answers as soon as the turn delivers a part after the `since_delivered`-th (default: as "
    "many as when the read began) or ends, or when the wait ends, with `delivered` set for "
    "any turn (`[]` for a `whole` turn). 422 `validation_error` for a `wait` outside the "
    "range; 503 `too_many_waiters` when this process already holds "
    f"{delivery.MAX_WAITERS} long polls and streams."
    "\n\nWithin the idempotency result window (default 24 hours) `result` holds the stored "
    "response (`status`, `body`) of the operation's `Idempotency-Key`. A result produced for an "
    "output viewpoint (a turn) is returned only when `?viewpoint=` names that viewpoint; another "
    "named character viewpoint is 409 `idempotency_conflict`. A read naming no viewpoint, or "
    "naming `omniscient` for a result produced for a character, gets the operation with "
    "`result` null; the omniscient read still gets `eval_hooks` and `read_set.keys`. After the "
    "window `result` is absent: the operation is the reference a retry receives. Unknown ids "
    "are 404."
)


class StoredResultBody(BaseModel):
    """The stored response of the operation's ``Idempotency-Key``: its status and body."""

    status: int
    body: Any = Field(
        description="#614: the stored library result the replay is rebuilt from (for a "
        "`respond`, its `RespondResult` as dumped: null, false and empty fields kept, "
        "`replayed` false), not the REST response body: it lacks the REST-only fields "
        "(`idempotency_key`, `message.narrative`), which the replay adds back."
    )


class StageBody(BaseModel):
    """One stage of a long-running operation: its name, where it is, and when it got there
    (null while pending)."""

    name: str
    status: StageStatus
    at: datetime | None
    revision: int | None = Field(
        default=None,
        exclude_if=lambda r: r is None,
        description="A staged turn's stage only: the story's timeline revision once the stage "
        "committed (absent otherwise).",
    )

    @classmethod
    def of(cls, stage: Stage) -> StageBody:
        return cls(name=stage.name, status=stage.status, at=stage.at, revision=stage.revision)


class QueryKeyBody(BaseModel):
    """One query key of a structured turn's read set: what the lookup asked (ids; `*` for a
    wildcard subject or object) and the hash of what it found."""

    subject: str | list[str]
    predicate: str
    object: str | dict[str, Any]
    holder: str
    window: list[int | None]
    result_hash: str


class ReadSetBody(BaseModel):
    """An operation's read set: counts, and the keys to an omniscient read only."""

    keys_count: int
    retrieved_count: int
    keys: list[QueryKeyBody] | None = None


class EvalHooksBody(BaseModel):
    """A structured turn's eval hooks (FR-OBS-2; #155): ids, codes and counts only."""

    raw_render_event_ids: list[str] = Field(
        description="The events holding the raw render: each released beat's own event, and a "
        "repaired beat's original `render_rejected` event."
    )
    verdicts: list[dict[str, Any]] = Field(
        description="The verification verdicts (`turn_report.verify` and `verify_follow_up`)."
    )
    repair_rungs: list[dict[str, Any]] = Field(
        description="Per repaired beat: `beat`, the `rung` accepted (4: the safe fallback) and "
        "whether a correction was `accepted`."
    )
    model_calls_by_purpose: dict[str, int]
    latency_ms_by_stage: dict[str, int] = Field(
        description="Wall time by stage: `plan`, `render`, `normalize`, `detection`, `verify`, "
        "`entailment`, `repair`, `composition`, `commit`."
    )


class DeliveredPartBody(BaseModel):
    """#1115 (ADR-236, ADR-242): one delivered part of a progressive turn (a
    ``speaker_delivered`` event's data): the primary whose speaker stage committed it (null: the
    follow-up narrator's part), its beats for the viewpoint (FR-RESP-13: a beat the viewpoint
    did not perceive is absent, an envelope is itself), their deterministic assembly and the
    story's timeline revision once the stage committed."""

    character_id: str | None
    beats: list[ItemModel]
    message_part: str
    timeline_revision: int | None
    continues: bool = Field(
        default=False,
        description="#1164 (ADR-258): true on a first speaker's second part, sent after its "
        "early-delivered lead (`early_delivery: lead` or `stream`): the same primary continuing, "
        "not a new speaker.",
    )

    @classmethod
    def of(cls, part: delivery.Part) -> DeliveredPartBody:
        return cls(
            character_id=part.character_id,
            beats=[item_model(b) for b in part.beats],
            message_part=part.message_part,
            timeline_revision=part.timeline_revision,
            continues=part.continues,
        )


class TurnSettledEvent(BaseModel):
    """#1115: a ``turn_settled`` event's data: the turn's final counters, from its turn report
    once its slot was given back (a counter the report lacks is ``[]`` or null)."""

    degradation: list[str]
    model_calls: list[dict[str, Any]]
    budget: dict[str, Any] | None
    elapsed_ms: int | None
    time_to_first_delivery_ms: int | None


class TurnIncompleteEvent(BaseModel):
    """#1115: a ``turn_incomplete`` event's data: why the turn ended without completing (a
    code: ``deadline``, ``budget``, ``interrupted``, ``timeline_changed``, ``abandoned``, or the
    failure's error code) and the primaries whose speaker stages committed, in order."""

    reason: str
    delivered: list[str]


class OperationBody(BaseModel):
    """One operation: kind, status, position, revision, attribution, timestamps, attempts,
    configuration revisions, origin, a turn's queue wait and first-call delay, a genesis
    operation's creation report (omniscient reads only), a long-running operation's label and
    stages and, within the result window, its stored result."""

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
    result: StoredResultBody | None = Field(
        default=None,
        description="Within the result window, the stored response of the operation's "
        "`Idempotency-Key`. Null after the window, for a read naming no viewpoint, and for an "
        "`omniscient` read of a result produced for a character viewpoint (that read still "
        "gets `eval_hooks` and `read_set.keys`).",
    )
    queued_ms: int | None = None
    first_call_offset_ms: int | None = None
    creation_report: CreationReport | None = None
    label: OperationLabel | None = None
    stages: list[StageBody] = []
    read_set: ReadSetBody | None = None
    eval_hooks: EvalHooksBody | None = None
    staged: bool = Field(
        default=False,
        exclude_if=lambda s: not s,
        description="A staged turn (#212, FR-EXT-16): `true`; absent for every other operation.",
    )
    perception: dict[str, Any] | None = Field(
        default=None,
        description="#607: a structured turn's perception, for a read naming `omniscient` "
        "only (null otherwise, and for a turn at perception `none`): its `level`, the beats "
        "`routed`, the `qualifiers_repaired`, and `trace`, each routed beat as routing "
        "decided it when the turn ran: `beat`, `kind`, `location`, its `perceivers` "
        "(`character_id`, `fidelity`: `content` or `envelope`, `channel`: `self`, `room`, "
        "`eavesdrop`, `remote` or `adjacent`, and an envelope's kind: `whisper`, `aside`, "
        "`language`, `phone`, `manner` or `sound`) and the scene's other characters "
        "`unperceived` (fidelity `none`).",
    )
    degradation: list[str] | None = Field(
        default=None,
        description="#1114: a committed turn's final degradation steps (codes; a progressive "
        "turn's once its settlement ran, `settlement_incomplete` when it failed). Null until "
        "the turn's report is written, and for any other operation.",
    )
    model_calls: list[dict[str, Any]] | None = Field(
        default=None,
        description="#1114: a committed turn's model calls, as its response reports them "
        "(`purpose`, `model`, `attempt`, `outcome`, `latency_ms`, tokens, `stage`). Null "
        "until the turn's report is written, and for any other operation.",
    )
    budget: dict[str, Any] | None = Field(
        default=None,
        description="#1114: a committed turn's budget report (`max_calls`, `reserved`, `used`, "
        "`used_by_kind`, ...). Null until the turn's report is written, and for any other "
        "operation.",
    )
    elapsed_ms: int | None = Field(
        default=None,
        description="#1114: a committed turn's elapsed time, its settlement included. Null "
        "until the turn's report is written, and for any other operation.",
    )
    delivered: list[DeliveredPartBody] | None = Field(
        default=None,
        exclude_if=lambda d: d is None,
        description="#1115: a progressive turn's delivered parts for the read's viewpoint, and "
        "on a long poll (`wait`) any turn's (`[]` for a `whole` turn); absent otherwise.",
    )
    materialization: dict[str, Any] | None = Field(
        default=None,
        exclude_if=lambda m: m is None,
        description="#698 (FR-PROF-18): the deferred genesis content the operation "
        "materialized (a backfill's operation, or a configuration change's control operation): "
        "to a read naming `omniscient`, the full report (`counts` by capability, `by_outcome`, "
        "`conflicts`, and `entries`: each item's `field_ref`, `location` and `outcomes`, a "
        "merge loser's `winner`, `loser` and `rule`); to any other read, its card (`counts`, "
        "`by_outcome`, `conflicts`). Absent for any other operation.",
    )

    @classmethod
    def of(cls, view: OperationView) -> OperationBody:
        return cls(
            id=view.id,
            story_id=view.story_id,
            kind=view.kind,
            status=view.status,
            narrative_turn=view.narrative_turn,
            turn_variant=view.turn_variant,
            timeline_revision=view.timeline_revision,
            principal=view.principal,
            started_at=view.started_at,
            committed_at=view.committed_at,
            viewpoint=view.viewpoint,
            origin=view.origin,
            batch_operation_ids=view.batch_operation_ids,
            attempts=view.attempts,
            config_revisions=view.config_revisions,
            idempotency_key=view.idempotency_key,
            queued_ms=view.queued_ms,
            first_call_offset_ms=view.first_call_offset_ms,
            creation_report=None
            if view.creation_report is None
            else CreationReport.model_validate(view.creation_report),
            label=view.label,
            stages=[StageBody.of(stage) for stage in view.stages],
            read_set=None
            if view.read_set is None
            else ReadSetBody(
                keys_count=view.read_set.keys_count,
                retrieved_count=view.read_set.retrieved_count,
                keys=None
                if view.read_set.keys is None
                else [QueryKeyBody.model_validate(k) for k in view.read_set.keys],
            ),
            eval_hooks=None
            if view.eval_hooks is None
            else EvalHooksBody.model_validate(view.eval_hooks),
            staged=view.staged,
            materialization=view.materialization,
            perception=view.perception,
            degradation=view.degradation,
            model_calls=view.model_calls,
            budget=view.budget,
            elapsed_ms=view.elapsed_ms,
            delivered=None
            if view.delivered is None
            else [DeliveredPartBody.of(p) for p in view.delivered],
            result=(
                StoredResultBody(status=view.result.status, body=view.result.body)
                if view.result is not None
                else None
            ),
        )


@router.get(
    "/{operation_id}",
    response_model=OperationBody,
    response_model_exclude_none=False,
    operation_id="get_operation",
    summary="Read one operation (the reference of an idempotent retry)",
    description=OPERATION_DESCRIPTION,
)
async def get_operation(
    operation_id: OperationId,
    ctx: ContextDep,
    engine: EngineDep,
    wait: Annotated[
        int | None,
        Query(
            description=f"#1115: seconds to wait, {delivery.WAIT_MIN_S} to "
            f"{delivery.WAIT_MAX_S}, for the turn's next delivered part or its end."
        ),
    ] = None,
    since_delivered: Annotated[
        int | None,
        Query(
            ge=0,
            description="#1115: with `wait`, answer once a part after this many has been "
            "delivered (default: as many as when the read began).",
        ),
    ] = None,
) -> OperationBody:
    return OperationBody.of(
        await engine.get_operation(ctx, operation_id, wait=wait, since_delivered=since_delivered)
    )


STREAM_DESCRIPTION = (
    "#1115 (ADR-236, ADR-242): a turn's delivery as server-sent events (`text/event-stream`). "
    "A progressive turn (`delivery: progressive`) commits each primary as a speaker stage, and "
    "each one is sent as it commits: `event: speaker_delivered`, its data a "
    "`DeliveredPartBody` (`{character_id, beats, message_part, timeline_revision}`: the "
    "stage's beats filtered for the viewpoint, FR-RESP-13, forward-only, so a later beat never "
    "re-filters an earlier part). Once the turn completed, the follow-up narrator's beats, if "
    "any, are one more part with `character_id` null. Then one ending, after which the stream "
    "closes: `event: turn_settled` (a `TurnSettledEvent`: the final `degradation`, "
    "`model_calls`, `budget`, `elapsed_ms` and `time_to_first_delivery_ms`, once the turn's "
    "slot was given back) or `event: turn_incomplete` (a `TurnIncompleteEvent`: `{reason, "
    "delivered}`, for a turn that ended without completing, or an operation that failed). A "
    "`whole` turn sends only its ending."
    "\n\nThe viewpoint is `?viewpoint=` (`omniscient` or `character:<id>` of the story's "
    "cast; 422 `viewpoint_unresolved` otherwise), else a character turn's own output "
    "viewpoint. An omniscient turn's parts are sent only when the read names "
    "`?viewpoint=omniscient` (FR-RESP-12: omniscient output is never a default); without a "
    "viewpoint its stream sends only its ending, as `GET /operations/{id}` returns `result` "
    "null to a read naming none. A part the viewpoint perceived nothing of is not sent."
    "\n\nEach event's `id` is its ordinal among the turn's committed stages (speaker stage k "
    "is k, from 1; the follow-up part n + 1 of n speaker stages; the ending n + 2). Every "
    "event is read from committed storage, so reconnecting with `Last-Event-ID` sends the "
    "events after that id and then continues live, and a stream opened after the turn ended "
    "sends every event and closes. A comment line (`: keep-alive`) is sent after "
    f"{int(delivery.KEEPALIVE_S)} quiet seconds; a stream closes after "
    f"{int(delivery.MAX_STREAM_S)} seconds (reconnect with `Last-Event-ID`). It needs the "
    "service credential (invariant 4). 404 for an unknown operation; 503 `too_many_waiters` "
    f"when this process already holds {delivery.MAX_WAITERS} streams and long polls."
)


SSE_EVENT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "One server-sent event: its `id` (an ordinal), its `event` name and its "
    "`data`, a JSON document: a `DeliveredPartBody` for `speaker_delivered`, a "
    "`TurnSettledEvent` for `turn_settled`, a `TurnIncompleteEvent` for `turn_incomplete`.",
    "required": ["id", "event", "data"],
    "properties": {
        "id": {"type": "string", "pattern": "^[0-9]+$"},
        "event": {
            "type": "string",
            "enum": ["speaker_delivered", "turn_settled", "turn_incomplete"],
        },
        "data": {"type": "string", "contentMediaType": "application/json"},
    },
}
"""#1115: the schema of each event of ``GET /operations/{id}/stream``."""


def sse_text(event: delivery.Event) -> str:
    """One event in the ``text/event-stream`` format (a keep-alive is a comment line)."""
    if event.event is None:
        return ": keep-alive\n\n"
    data: Any = event.data
    if isinstance(data, delivery.Part):
        data = DeliveredPartBody.of(data).model_dump(mode="json")
    elif event.event == delivery.TURN_SETTLED:
        data = TurnSettledEvent.model_validate(data).model_dump(mode="json")
    else:
        data = TurnIncompleteEvent.model_validate(data).model_dump(mode="json")
    body = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"id: {event.id}\nevent: {event.event}\ndata: {body}\n\n"


async def _events(found: AsyncIterator[delivery.Event]) -> AsyncIterator[str]:
    async for event in found:
        yield sse_text(event)


@router.get(
    "/{operation_id}/stream",
    operation_id="stream_operation",
    summary="Stream a turn's delivered speakers (server-sent events)",
    description=STREAM_DESCRIPTION,
    response_class=StreamingResponse,
    responses={
        200: {
            "description": "The event stream.",
            "content": {"text/event-stream": {"schema": SSE_EVENT_SCHEMA}},
        }
    },
)
async def stream_operation(
    operation_id: OperationId,
    ctx: ContextDep,
    engine: EngineDep,
    last_event_id: Annotated[
        str | None,
        Header(
            alias="Last-Event-ID",
            description="The id of the last event the client holds: the events after it are sent.",
        ),
    ] = None,
) -> StreamingResponse:
    found = await engine.stream_operation(ctx, operation_id, last_event_id=last_event_id)
    return StreamingResponse(
        _events(found),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# -- a story's operations (#681) -----------------------------------------------------------------

story_router = APIRouter(prefix="/stories", tags=["operations"])


class OperationSummaryBody(BaseModel):
    """One operation as a list shows it (#681): `OperationBody`'s summary fields."""

    operation_id: str
    kind: str
    label: OperationLabel | None
    status: str
    staged: bool
    narrative_turn: int | None
    turn_variant: int | None
    principal: str
    started_at: datetime
    committed_at: datetime | None

    @classmethod
    def of(cls, item: OperationSummary) -> OperationSummaryBody:
        return cls(
            operation_id=item.id,
            kind=item.kind,
            label=item.label,
            status=item.status,
            staged=item.staged,
            narrative_turn=item.narrative_turn,
            turn_variant=item.turn_variant,
            principal=item.principal,
            started_at=item.started_at,
            committed_at=item.committed_at,
        )


class OperationsBody(BaseModel):
    """A page of a story's operations by id, and `next_after` (the id to continue after;
    `null` on the last page)."""

    story_id: str
    operations: list[OperationSummaryBody]
    next_after: str | None

    @classmethod
    def of(cls, page: OperationPage) -> OperationsBody:
        return cls(
            story_id=page.story_id,
            operations=[OperationSummaryBody.of(i) for i in page.items],
            next_after=page.next_after,
        )


@story_router.get(
    "/{story_id}/operations",
    response_model=OperationsBody,
    operation_id="list_operations",
    summary="List a story's operations",
    description=(
        "A page of the story's operations by id (#681; `after_id` continues, `limit` at most "
        "200), each with its kind, `label` (what a long-running operation was for: "
        "`staged_turn`, `genesis`, `rating_check`, `reactivation_check`, `offboarding`, "
        "`erasure`; null otherwise), status, `staged`, narrative turn and variant, principal "
        "and times. Filter by `label`, `kind`, `status`, and `since`/`until` on `started_at`. "
        "`GET /operations/{id}` reads one in full (its stages and stored result). 404 for an "
        "unknown story."
    ),
)
async def list_operations(
    story_id: StoryId,
    ctx: ContextDep,
    engine: EngineDep,
    label: OperationLabel | None = None,
    kind: OperationKind | None = None,
    status: OperationStatus | None = None,
    since: IsoDateTime | None = None,
    until: IsoDateTime | None = None,
    after_id: Annotated[str | None, Query(pattern=ULID_PATTERN)] = None,
    limit: Annotated[int, Query(ge=1, le=LIST_LIMIT_MAX)] = LIST_LIMIT_DEFAULT,
) -> OperationsBody:
    return OperationsBody.of(
        await engine.list_operations(
            ctx,
            story_id,
            label=label,
            kind=None if kind is None else kind.value,
            status=None if status is None else status.value,
            since=since,
            until=until,
            after_id=after_id,
            limit=limit,
        )
    )
