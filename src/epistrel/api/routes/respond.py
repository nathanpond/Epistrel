"""``POST /stories/{id}/respond``: play one Lite turn (FR-RESP-1; #57). A thin handler over
``Engine.respond``: the actor's input in, one finished reply out."""

from __future__ import annotations

from typing import Any, Literal, cast

from fastapi import APIRouter, Response
from pydantic import BaseModel, Field

from epistrel.api.deps import ContextDep, EngineDep, RespondAsyncDep, StoryId
from epistrel.api.idempotency import answered
from epistrel.api.responses import MutationResponse
from epistrel.api.routes.clock import TurnClockBody
from epistrel.api.routes.history import (
    AudienceFilterValue,
    DegradationBody,
    NoticeBody,
    PlacedItem,
    StateEffectModel,
    in_place,
)
from epistrel.core.images.story_images import PendingImage
from epistrel.core.profiles.effective import ProfileVersionRef
from epistrel.core.profiles.fingerprint import QualityStatus
from epistrel.core.retrieval.coverage_marks import CoverageGap
from epistrel.orchestrator.lite.schemas import RespondRequest, RespondResult
from epistrel.orchestrator.models.metrics import ModelCall

router = APIRouter(tags=["stories"])

RESPOND_DESCRIPTION = (
    "Play one turn of a story. The request names the acting character (any character of the "
    "story; who acts as whom is your decision), what they say and/or do (`player_input`, the "
    "turn's first beat and only ever the actor's own words), who answers "
    "(`render_character_ids`: default every other character, voiced in the order given and "
    "composed into one message), the output "
    "viewpoint (`character:<id>` or `omniscient`; default the actor, then the story's default; "
    "echoed as `output_viewpoint`, and `beats` are produced for it; where perception is on, "
    "both the message and `beats` hold only what that character perceived, unless "
    "`player_view` is `story`: FR-RESP-13), prompt parameters "
    "(`length`, `temperature`, `top_p`) and optional scene context."
    "\n\nThe consumer does no retrieval or memory work: the prompt is assembled from the story's "
    "own records. Scene context is checked against the cast and then ignored: it is never "
    "stored and never placed in the model's context.\n\nThe response is the **finished** reply: "
    "under the `lite` profile it is generated in one model call (plus one `guardrail_check` "
    "per model-assisted output policy) and none of its claims is checked against the story's "
    "facts. Before it is released the reply is checked against the "
    "story's output policies: a reply that breaks one is generated again with the policy's "
    "message as a constraint, up to the story's polish budget (its configuration's "
    "`repair.polish.max_regenerations`; none with the polish pass off), and then the "
    "character's safe fallback line is returned instead (`guardrail.fallback_used`, "
    '`degradation: ["safe_fallback"]`). Rejected drafts are audit records only. '
    "Several characters are voiced in one generation, and "
    "their knowledge is kept apart only by instructions in that shared prompt."
    "\n\nEvery turn runs under a model-call budget and a deadline from the story's effective "
    "configuration (`GET /stories/{id}/effective-config`): `budgets.model_calls` (`null`, "
    "Lite's: `9 + G`, where G is one call per model-assisted input policy plus one per "
    "model-assisted output policy) and `budgets.deadline_ms`, or a smaller "
    "`budget: {max_calls, deadline_s}` in the request (above the story's is 422). A budget "
    "below one generation plus G is refused with 422 `budget_below_safety_minimum` "
    "(`details.minimum_required`) before any model call. A structured turn whose request sends "
    "`budget.deadline_s` below the time its safety-minimum calls take at the deployment's "
    "`purpose_latency_estimates` (less the time already spent on the request) is refused with "
    "422 `deadline_below_safety_minimum` (`details.estimated_minimum_s`, `deadline_s`, "
    "`spent_s`, `slots`) before any model call; a profile's own deadline is never refused. "
    "The response reports `model_calls` "
    "(every attempt, failed ones included), `call_counts` by purpose, `elapsed_ms`, `budget` "
    "`{max_calls, reserved, used}` and each `degradation` step with its cause. A failed turn "
    "carries `model_calls` and `elapsed_ms` in `details`: 503 `model_unavailable` when the "
    "provider failed, and 504 `turn_deadline_exceeded` (#1104) when the turn ran out of its "
    "deadline with nothing it may release, whose `details` also name `deadline_s` and the "
    "`stage` that was running. `queued_ms` is how long the turn waited in "
    "the story's turn queue (null when it never queued) and `first_call_offset_ms` the delay "
    "from the turn reaching the front (a queued turn starting, else the request arriving) to "
    "its first model call; `elapsed_ms` starts at that same moment."
    "\n\nThe turn captures the story's configuration when it starts and runs under it to the "
    "end: the deployment's profile defaults, then the story's engine profile at its latest "
    "version, then the story's overrides (FR-PROF-5,6). The generation settings come from it, "
    "then from the request's prompt parameters (FR-LITE-4). Every response states that "
    "configuration (FR-PROF-16): the engine `profile` (`{id, version}`) and the story's "
    "`config_revision` then, its `fingerprint` (`sha256:` over the profile version, each "
    "purpose's model and every quality-relevant setting, prompt templates included), the "
    "`capabilities` it enables, and its `quality_status` (`uncertified` until a certification "
    "matches the fingerprint, which no M3 configuration can have)."
    "\n\nOptional headers: `Idempotency-Key` (a retry returns the identical response) and "
    "`X-Epistrel-Expected-Revision` (a stale revision is refused with 409 and nothing written)."
    "\n\nWhile another turn of the story runs, a story with `turn_concurrency: reject` (the "
    "default) answers 423 `story_busy` with `Retry-After`, and one with `queue` queues the turn "
    "and plays the queued turns in order, each after the previous one finished. The request "
    "waits for its queued turn up to the story's turn deadline (`budgets.deadline_ms`), then "
    "answers 202 "
    "`{operation_id, position}` with `Location: /operations/{id}` while the turn stays queued; "
    "`Prefer: respond-async` answers 202 at once. A retry under the same `Idempotency-Key` "
    "waits for the same turn. A full queue (`turn_queue_max`) is 423."
)


class MessageBody(BaseModel):
    """The finished reply: the id of its transcript row and its text. A structured turn's says
    how it was composed (`mode`): `polished` (the polish passed the composition check) or
    `deterministic` (the checked beats assembled as they are); absent for a Lite reply. A
    structured turn's composed narrative is also `narrative` (#177, FR-MULTI-4: the same text,
    composed from exactly the returned `beats`; empty when the viewpoint perceived nothing)."""

    message_id: str
    text: str
    mode: Literal["polished", "deterministic"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    narrative: str | None = Field(default=None, exclude_if=lambda v: v is None)


class GuardrailViolationBody(BaseModel):
    """An output policy the released reply breaks."""

    policy_id: str
    name: str
    message: str
    kind: str


class GuardrailBody(BaseModel):
    """The output gate's outcome: the released reply's violations (empty unless even the
    last-resort fallback line broke a policy) and whether the reply is the safe fallback."""

    violations: list[GuardrailViolationBody]
    fallback_used: bool


class BudgetBody(BaseModel):
    """The turn's model-call budget: its cap, the guardrail calls it reserved
    (`guardrail_input`, `guardrail_output`) and the calls it made, which equal the entries of
    `model_calls`."""

    max_calls: int | None
    reserved: dict[str, int]
    used: int


class WarningBody(BaseModel):
    """Something the turn did that the consumer should know: ``pin_quarantined`` names an
    author pin the output gate's convergence rule quarantined (#145); ``primary_not_present`` a
    named primary of a sequential turn that is not in the scene (#174)."""

    kind: str
    memory_id: str | None = Field(default=None, exclude_if=lambda v: v is None)
    character_id: str | None = Field(default=None, exclude_if=lambda v: v is None)


class AdjudicationBody(BaseModel):
    """One settled conflict of a ``simultaneous`` turn (#175, FR-MULTI-8): the contested
    object's entity id, the character whose action stood, the one whose action became an
    attempt, and the rule: ``request_order``, ``director``, or ``state`` (a conflict over a State
    settled by the story's ``simultaneous_tie_break`` State, #188; #608)."""

    object: str
    winner: str
    loser: str
    rule: Literal["request_order", "director", "state"]


class ReconcileBody(BaseModel):
    """One contradictory pair of a turn's concurrent commitments (#177, FR-MULTI-3): the
    proposition key they disagreed on, the beat whose commitment stood, the beat rewritten as an
    attempt (or whose ``latent`` was dropped) and the rule: ``author`` (a narrator beat or the
    player's input), ``earlier_beat`` (a ``sequential`` turn's earlier beat) or
    ``request_order`` (a ``simultaneous`` turn's); ``dedupe`` keeps one of two identical
    commitments."""

    proposition: str
    winner_beat: int
    loser_beat: int
    rule: Literal["author", "earlier_beat", "request_order", "dedupe"]


class RoleBody(BaseModel):
    """A present character's participation role for the turn (#176, FR-MULTI-7) and where it
    came from: its stored ``default`` or ``fixed`` role, the ``request``, an ``escalated``
    reaction, or a ``reduced`` primary (budget planning)."""

    role: Literal["primary", "reactive", "silent"]
    source: Literal["default", "fixed", "request", "escalated", "reduced"]


class EscalationDeferredBody(BaseModel):
    """A reactive character whose reaction needed a primary render it could not get this turn
    (#176, FR-MULTI-10): ``fixed_role`` (its role is fixed) or ``budget``; ``needed``: what the
    reaction needed (``speech``, ``decision`` or ``effect``). Not an error: bring the character
    in on a later turn."""

    character_id: str
    reason: Literal["fixed_role", "budget"]
    needed: str | None = Field(default=None, exclude_if=lambda v: v is None)


class DeferredCharacterBody(BaseModel):
    """A named primary budget planning deferred to a later turn (#176, NFR-PERF-7 (6)): a
    ``fixed`` primary is deferred rather than narrated reactively."""

    character_id: str
    reason: Literal["budget"]
    fixed: bool


class ReconciliationCountBody(BaseModel):
    """#210: how many effects the story's reconciliation status lists."""

    count: int = Field(ge=0)


class RequiredEffectBody(BaseModel):
    """#211 (FR-EXT-14): an external effect a timeline edit could not undo, or would not
    re-send: the outbox row (the provider idempotency key), its provider and status, and the
    value it changes (absent on a row an erasure redacted). It stays in the reconciliation
    status (``GET /stories/{id}/reconciliation``) until resolved; nothing is compensated."""

    outbox_id: str
    provider: str
    status: str
    value: str | None = Field(default=None, exclude_if=lambda v: v is None)

    @classmethod
    def of(cls, effect: Any) -> RequiredEffectBody:
        return cls(
            outbox_id=effect.outbox_id,
            provider=effect.provider,
            status=effect.status,
            value=effect.value,
        )


class TurnIncompleteBody(BaseModel):
    """#1113 (ADR-236): why a progressive turn ended ``incomplete`` (a code, never content)
    and the primaries whose speaker stages committed, in order."""

    reason: str
    delivered: list[str]


class RespondResponse(MutationResponse):
    """One finished turn: the reply, the turn's beats for the resolved viewpoint, its position,
    the story's new revision, the model calls it made, where its time went, and the
    configuration it ran under: ``fingerprint``, ``capabilities`` and ``quality_status``
    (FR-PROF-16; null only on a replay of a turn stored before fingerprints existed), the engine
    ``profile`` and version it captured at its start, and the story's ``config_revision`` then
    (#113, C-16; null only on a replay of a turn stored before #113)."""

    message: MessageBody
    beats: list[PlacedItem]
    """The turn's beats for the viewpoint, with the story images positioned within the turn
    for that viewpoint in place (``kind: image``, #261)."""
    turn: int
    variant: int
    output_viewpoint: str
    audience_filter: AudienceFilterValue
    """``none`` (perception ``none``, or ``omniscient``), the perception level the beats were
    filtered at (FR-RESP-13), ``nothing_perceived`` (the viewpoint perceived none of the turn:
    an empty narrative) or ``bypassed_by_player_view`` (``player_view = story``)."""
    player_view: Literal["character", "story"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    """#177: the player view the result was produced under; absent only on a replay of a turn
    stored before #177."""
    model_calls: list[ModelCall]
    elapsed_ms: int = Field(ge=0)
    degradation: list[str]
    degradation_details: list[DegradationBody]
    guardrail: GuardrailBody
    call_counts: dict[str, int]
    budget: BudgetBody | None
    queued_ms: int | None = None
    first_call_offset_ms: int | None = None
    fingerprint: str | None
    capabilities: list[str]
    quality_status: QualityStatus | None
    profile: ProfileVersionRef | None
    config_revision: int | None
    warnings: list[WarningBody] = Field(default_factory=list, exclude_if=lambda w: not w)
    """Present only when the turn has one (#145's ``pin_quarantined``)."""
    order: list[str] = Field(default_factory=list, exclude_if=lambda o: not o)
    """A structured turn with several primaries (#174): their ids in the order they rendered
    (the request's, or the director's under ``sequence_order = director``); absent otherwise."""
    interaction_mode: Literal["sequential", "simultaneous"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    """A structured turn under per-character renders (#175): the interaction mode it ran in,
    as requested; absent otherwise."""
    adjudications: list[AdjudicationBody] = Field(default_factory=list, exclude_if=lambda a: not a)
    """A ``simultaneous`` turn's settled conflicts (#175, FR-MULTI-8): who acted on which
    object, whose action stood and by which rule; absent when nothing conflicted."""
    roles: dict[str, RoleBody] = Field(default_factory=dict, exclude_if=lambda r: not r)
    """A structured turn under per-character renders (#176, FR-MULTI-7): every present
    character's role for the turn and its source; absent otherwise."""
    escalation_deferred: list[EscalationDeferredBody] = Field(
        default_factory=list, exclude_if=lambda e: not e
    )
    """The reactive characters whose reaction needed a primary render they could not get this
    turn (#176, FR-MULTI-10), with the reason; absent when none."""
    deferred_characters: list[DeferredCharacterBody] = Field(
        default_factory=list, exclude_if=lambda d: not d
    )
    """The named primaries budget planning deferred to a later turn (#176); absent when none."""
    reduced_characters: list[str] = Field(default_factory=list, exclude_if=lambda r: not r)
    """The named primaries budget planning turned into reactive narration (#176); absent when
    none."""
    present_character_ids: list[str] | None = Field(default=None, exclude_if=lambda p: p is None)
    """A structured turn's present set (#1019, FR-MULTI-9), sorted: the characters placed at
    the turn actor's place as the turn started (the whole cast in a story where no character
    has a placement), without the player's character and the actor, a ``present``-benched
    character included. Reactions are narrated only for these; a named primary outside it still
    renders. Absent for a Lite turn."""
    reconcile: list[ReconcileBody] = Field(default_factory=list, exclude_if=lambda r: not r)
    """A structured turn's reconciled concurrent commitments (#177, FR-MULTI-3); absent when
    nothing contradicted."""
    state_effects: list[StateEffectModel] = Field(default_factory=list, exclude_if=lambda e: not e)
    """The State changes the turn committed (#187, FR-RESP-7) with their old and new values, a
    ``hidden`` State's only when the request names ``omniscient``; absent when none."""
    settled_effects: list[StateEffectModel] = Field(
        default_factory=list, exclude_if=lambda e: not e
    )
    """#217 (FR-EXT-21 (e)): the State changes late settlements committed between the previous
    turn and this one (``source: settlement``; a ``hidden`` State's only for ``omniscient``);
    absent when none."""
    reconciliation: ReconciliationCountBody | None = Field(
        default=None, exclude_if=lambda r: r is None
    )
    """#210 (FR-EXT-10): ``{count}``, how many effects the story's reconciliation status lists
    (``GET /stories/{id}/reconciliation``); absent while the story has never dispatched an
    effect to a write-capable provider."""
    reconciliation_required: list[RequiredEffectBody] = Field(
        default_factory=list, exclude_if=lambda r: not r
    )
    """#211 (FR-EXT-14): a regenerate's (or a turn written over a rewound tail's) claimed,
    ``unknown`` or confirmed external effects of the turns it took out of the active timeline;
    absent when none."""
    clock: TurnClockBody | None = Field(default=None, exclude_if=lambda c: c is None)
    """The world clock before and after the turn (FR-CLOCK-13; #193): ``{before, after}``, each
    ``{offset, display}``; absent when the story runs the clock off."""
    coverage_gaps: list[CoverageGap] = Field(default_factory=list, exclude_if=lambda g: not g)
    """#229 (FR-PROF-8): the ``{capability, from_turn, to_turn}`` runs of earlier turns that a
    capability the turn's retrieval or verification reads has no data for (an upgrade applied
    ``forward_only``, or a backfill not yet run); absent when none."""
    notices: list[NoticeBody] = Field(default_factory=list, exclude_if=lambda n: not n)
    """#598 (FR-RESP-14): one ``implausible_knowledge`` notice per presupposition of the
    ``co_author`` player's narration the narrated character could not know (under
    ``co_author_knowledge = confirm``); absent when none."""
    pending_images: list[PendingImage] = Field(default_factory=list)
    """#265 (FR-IMG-6): the automatic images the turn queued under ``illustration_mode = auto``,
    ``{job_id, position: {turn, beat}}`` in beat order. Follow each at ``GET
    /image-jobs/{job_id}``; once promoted it appears in history at its position. Empty unless
    the turn queued one. Image jobs never count against the turn's budget or deadline."""
    incomplete: TurnIncompleteBody | None = Field(default=None, exclude_if=lambda i: i is None)
    """#1113 (ADR-236, FR-EXT-16): a progressive turn (``delivery = progressive``) that ended
    after a speaker stage without completing: ``reason`` (``deadline``, ``budget``, or the
    failure's error code) and the primaries whose stages committed (``delivered``). The result
    then holds what those stages committed, its ``message`` their deterministic assembly; a
    same-key retry answers it. Absent for every other turn."""

    @classmethod
    def of(cls, result: RespondResult) -> RespondResponse:
        return cls(
            message=MessageBody(
                message_id=result.message.message_id,
                text=result.message.text,
                mode=result.message.mode,
                narrative=None if result.message.mode is None else result.message.text,
            ),
            beats=in_place(result.beats, result.images),
            turn=result.turn,
            variant=result.variant,
            timeline_revision=result.timeline_revision,
            output_viewpoint=result.output_viewpoint,
            audience_filter=result.audience_filter,
            player_view=cast(Any, result.player_view),
            model_calls=result.model_calls,
            elapsed_ms=result.elapsed_ms,
            degradation=result.degradation,
            degradation_details=[DegradationBody.of(d) for d in result.degradation_details],
            call_counts=result.call_counts,
            queued_ms=result.queued_ms,
            first_call_offset_ms=result.first_call_offset_ms,
            fingerprint=result.fingerprint,
            capabilities=list(result.capabilities),
            quality_status=result.quality_status,
            profile=result.profile,
            config_revision=result.config_revision,
            warnings=[
                WarningBody(kind=w.kind, memory_id=w.memory_id, character_id=w.character_id)
                for w in result.warnings
            ],
            order=list(result.order),
            interaction_mode=cast(Any, result.interaction_mode),
            adjudications=[AdjudicationBody(**a) for a in result.adjudications],
            roles={k: RoleBody(**cast(Any, v)) for k, v in result.roles.items()},
            escalation_deferred=[EscalationDeferredBody(**e) for e in result.escalation_deferred],
            deferred_characters=[DeferredCharacterBody(**d) for d in result.deferred_characters],
            reduced_characters=list(result.reduced_characters),
            present_character_ids=None
            if result.present_character_ids is None
            else list(result.present_character_ids),
            reconcile=[ReconcileBody(**r) for r in result.reconcile],
            state_effects=[StateEffectModel(**e) for e in result.state_effects],
            settled_effects=[StateEffectModel(**e) for e in result.settled_effects],
            clock=None if result.clock is None else TurnClockBody.of(result.clock),
            reconciliation=None
            if result.reconciliation is None
            else ReconciliationCountBody(**result.reconciliation),
            reconciliation_required=[
                RequiredEffectBody(**r) for r in result.reconciliation_required
            ],
            notices=[NoticeBody(**n) for n in result.notices],
            pending_images=list(result.pending_images),
            incomplete=None
            if result.incomplete is None
            else TurnIncompleteBody(
                reason=result.incomplete.reason, delivered=list(result.incomplete.delivered)
            ),
            coverage_gaps=[CoverageGap(**g) for g in result.coverage_gaps],
            budget=(
                None
                if result.budget is None
                else BudgetBody(
                    max_calls=result.budget.max_calls,
                    reserved=dict(result.budget.reserved),
                    used=result.budget.used,
                )
            ),
            guardrail=GuardrailBody(
                violations=[
                    GuardrailViolationBody(
                        policy_id=v.policy_id, name=v.name, message=v.message, kind=v.kind
                    )
                    for v in result.guardrail.violations
                ],
                fallback_used=result.guardrail.fallback_used,
            ),
        )


@router.post(
    "/stories/{story_id}/respond",
    response_model=RespondResponse,
    operation_id="respond",
    summary="Play one turn and return the finished reply",
    description=RESPOND_DESCRIPTION,
)
async def respond(
    story_id: StoryId,
    body: RespondRequest,
    response: Response,
    ctx: ContextDep,
    engine: EngineDep,
    respond_async: RespondAsyncDep,
) -> RespondResponse:
    result = await engine.respond(ctx, story_id, body, respond_async=respond_async)
    return answered(RespondResponse.of(result), ctx, response, replayed=result.replayed)
