"""The respond contract (FR-RESP-1,3,4,9; #57): the request a consumer sends and the result.

The request carries only what a consumer knows: who acts, what they say and do, who answers,
the viewpoint, the prompt parameters and the scene context. There is no field for history,
memories, guidance or anything else a consumer would have to retrieve (FR-RESP-2), and every
model is ``extra="forbid"``, so a request that tries to send one is refused.

``scene_context`` is validated and then dropped: it is never persisted, gated, or placed in a
prompt (FR-RESP-4). The result's ``message`` is the **finished** reply: under ``lite`` no claim
in it has been checked (FR-RESP-1).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StringConstraints,
    model_validator,
)

from epistrel.core.history import HistoryItem
from epistrel.core.ids import Ulid
from epistrel.core.images.story_images import PendingImage, StoryImageItem
from epistrel.core.profiles.effective import ProfileVersionRef
from epistrel.core.profiles.fingerprint import QualityStatus
from epistrel.core.settings_schema import (
    MAX_CALLS_PER_TURN,
    MAX_TURN_DEADLINE_S,
    MIN_CALLS_PER_TURN,
    MIN_DEADLINE_S,
    TIE_BREAK_PATTERN,
    GenerationSettings,
    InteractionMode,
    PlayerView,
    SequenceOrder,
)
from epistrel.core.trimmed import trim_as_sent
from epistrel.core.viewpoint import AudienceFilter
from epistrel.core.world_clock.service import TurnClock
from epistrel.orchestrator.models.metrics import ModelCall
from epistrel.orchestrator.rewrite.api import PreviewMode, ResolutionMode

MAX_INPUT_CHARS = 8_000
DIRECTIVE_MAX = 2_000
"""#241: a regeneration directive's longest text."""
MAX_RECENT_MESSAGES = 20
MAX_RECENT_MESSAGE_CHARS = 2_000
MAX_ID_CHARS = 64
MAX_RENDER_CHARACTERS = 64
MAX_ROLES = 64
"""The most characters one request's ``roles`` names (#176)."""
ParticipationRole = Literal["primary", "reactive", "silent"]


class PlayerInputBody(BaseModel):
    """The actor's ``say`` and/or ``do``; at least one, and whitespace alone counts as none.

    - ``whisper_to`` (#177, from #161): the characters the ``say`` is whispered to. Under
      ``full`` perception only they hear the words; everyone else in the room gets the envelope
      ("Wren whispers something to Marcus"). A target who is not in the room is dropped silently
      (``turn_report.perception.qualifiers_repaired``, reason ``target_absent``); every target
      dropped leaves an aside. Ignored below ``full`` (FR-TURN-2). Needs a ``say``.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    say: str | None = Field(default=None, max_length=MAX_INPUT_CHARS)
    do: str | None = Field(default=None, max_length=MAX_INPUT_CHARS)
    whisper_to: list[Ulid] = Field(
        default_factory=list, max_length=MAX_RENDER_CHARACTERS, exclude_if=lambda v: not v
    )

    @model_validator(mode="after")
    def _something_said_or_done(self) -> Self:
        if not ((self.say or "").strip() or (self.do or "").strip()):
            raise ValueError("player_input needs a non-empty say or do")
        if self.whisper_to and not (self.say or "").strip():
            raise ValueError("player_input.whisper_to needs a say to whisper")
        return self

    @property
    def say_text(self) -> str | None:
        return self.say if self.say and self.say.strip() else None

    @property
    def do_text(self) -> str | None:
        return self.do if self.do and self.do.strip() else None


class RecentMessage(BaseModel):
    """One message of the consumer's recent scene: non-authoritative, never stored."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    character_id: str | None = Field(default=None, max_length=MAX_ID_CHARS)
    text: str = Field(max_length=MAX_RECENT_MESSAGE_CHARS)


class SceneContext(BaseModel):
    """What the consumer knows about the scene (FR-RESP-4): validated, then dropped.

    ``characters_present`` must name cast members; in M2 it narrows nothing (M5 uses it)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    characters_present: list[Ulid] = Field(default_factory=list, max_length=MAX_RENDER_CHARACTERS)
    recent_messages: list[RecentMessage] = Field(
        default_factory=list, max_length=MAX_RECENT_MESSAGES
    )


class BudgetOverride(BaseModel):
    """A request's own turn budget (NFR-PERF-6; #69), within the story's: ``max_calls`` (1 to
    50, at most the story's call cap, its effective ``budgets.model_calls``) and ``deadline_s``
    (seconds, at least 0.5 and at most its turn deadline, ``budgets.deadline_ms``; #113); above
    either is 422 ``validation_error``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_calls: StrictInt | None = Field(default=None, ge=MIN_CALLS_PER_TURN, le=MAX_CALLS_PER_TURN)
    deadline_s: StrictFloat | None = Field(default=None, ge=MIN_DEADLINE_S, le=MAX_TURN_DEADLINE_S)


class RespondRequest(BaseModel):
    """``POST /stories/{id}/respond`` and ``Engine.respond``.

    - ``actor_character_id``: whose input this is. Any cast member may act, a player's own
      character or not: who acts is the consumer's call (FR-AUTH-3).
    - ``player_input``: the actor's ``say``/``do``; the turn's first beat. It is only ever the
      actor's own speech and action: there is no field for another character's words, and a
      ``say`` that quotes a render character is still the actor speaking (FR-AUTH-3 b).
    - ``render_character_ids``: who answers, voiced in this order in one combined reply
      (FR-RESP-5, FR-LITE-5). Omitted: every cast member except the actor, or the actor when
      no one else is in the cast. The actor may be listed. An explicit empty list is refused,
      and duplicates are dropped.
    - ``output_viewpoint``: ``character:<id>`` or ``omniscient``; default the actor.
    - ``prompt_params``: ``length`` (``short``/``medium``/``long`` or a token cap),
      ``temperature`` and ``top_p``, for this request only (FR-RESP-3).
    - ``scene_context``: non-authoritative; never stored or placed in a prompt.
    - ``budget``: this turn's ``max_calls``/``deadline_s``, within the story's (#69).
    - ``interaction_mode``/``sequence_order``: a structured story with per-character renders
      (#174): several ``render_character_ids`` render ``sequential``ly, in request order or the
      director's, or ``simultaneous``ly (#175), their conflicts settled by
      ``simultaneous_tie_break``.
    - ``roles``/``reactive_interjections``: a structured story with per-character renders
      (#176): this turn's participation roles of present characters over their stored ones,
      and whether reactive narration may give a reactive character a brief interjection.
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        json_schema_extra={
            "examples": [
                {
                    "actor_character_id": "01J9Z8Q4N5V6W7X8Y9Z0A1B2C3",
                    "player_input": {"say": "Who goes there?", "do": "raises the lantern"},
                    "render_character_ids": ["01J9Z8Q4N5V6W7X8Y9Z0A1B2C4"],
                    "prompt_params": {"length": "short", "temperature": 0.7},
                    "budget": {"max_calls": 9, "deadline_s": 30},
                }
            ]
        },
    )

    actor_character_id: Ulid
    player_input: PlayerInputBody
    render_character_ids: list[Ulid] | None = Field(
        default=None, min_length=1, max_length=MAX_RENDER_CHARACTERS
    )
    output_viewpoint: str | None = Field(default=None, max_length=MAX_ID_CHARS + 16)
    prompt_params: GenerationSettings | None = None
    scene_context: SceneContext | None = None
    budget: BudgetOverride | None = None
    interaction_mode: InteractionMode | None = None
    """#174: this turn's interaction mode over the story's (``sequential`` renders each
    primary seeing what the earlier ones did); needs per-character renders (409 ``module_off``
    otherwise)."""
    sequence_order: SequenceOrder | None = None
    """#174: who orders this turn's primaries over the story's setting (``request`` or
    ``director``); needs per-character renders (409 ``module_off`` otherwise)."""
    simultaneous_tie_break: str | None = Field(default=None, pattern=TIE_BREAK_PATTERN)
    """#175: how this ``simultaneous`` turn settles conflicting actions, over the story's
    setting (``request_order``, ``director`` or #188's ``state:<name>``, which falls back to
    request order with ``tie_break_state_invalid`` when it names no number State);
    needs per-character renders (409 ``module_off`` otherwise)."""
    roles: dict[Ulid, ParticipationRole] | None = Field(default=None, max_length=MAX_ROLES)
    """#176 (FR-MULTI-7): this turn's participation role per present character, over its stored
    one (a ``fixed`` role included): ``primary`` names the character to render (after
    ``render_character_ids``), ``reactive`` or ``silent`` sets how others may narrate it. A
    character the story does not have, the player's or the actor's, or a named character
    overridden down is 422; ``fixed`` is not settable per request. Needs per-character renders
    (422 otherwise)."""
    reactive_interjections: StrictBool | None = None
    """#176 (FR-MULTI-9): whether reactive narration may give a reactive character a brief
    interjection this turn, over the story's setting. Needs per-character renders (422
    otherwise)."""
    player_view: PlayerView | None = None
    """#177 (FR-RESP-13): this turn's player view over the story's ``player_view``:
    ``character`` (the output holds only what the viewing character perceived) or ``story``
    (every beat, whatever the character perceived; never a ``think`` or ``latent``). Echoed as
    ``player_view``. A no-op where perception is ``none``."""


TURN_OVERRIDES = ("interaction_mode", "sequence_order", "simultaneous_tie_break")
"""#174's per-request overrides of a story's multi-character settings."""
ROLE_OVERRIDES = ("roles", "reactive_interjections")
"""#176's per-request overrides of the turn's participation roles."""
VIEW_OVERRIDES = ("player_view",)
"""#177's per-request override of the story's player view."""


def body_of(request: RespondRequest, *exclude: str) -> dict[str, Any]:
    """``request`` as JSON, #174's and #176's overrides left out when unset (a turn that names
    none hashes, and is stored, as it did before them)."""
    unset = {
        k
        for k in (*TURN_OVERRIDES, *ROLE_OVERRIDES, *VIEW_OVERRIDES)
        if getattr(request, k) is None
    }
    return request.model_dump(mode="json", exclude={*exclude, *unset})


class RegenerateDirective(BaseModel):
    """#241: an author's direction for one regeneration."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    text: Annotated[
        str,
        StringConstraints(min_length=1, max_length=DIRECTIVE_MAX, strip_whitespace=True),
        BeforeValidator(trim_as_sent(DIRECTIVE_MAX)),
    ]


class RegenerateRequest(BaseModel):
    """``POST /stories/{id}/regenerate`` and ``Engine.regenerate`` (#66, FR-STORE-12).

    The recorded ``player_input`` of the head turn is reused, never re-sent. ``turn``, when
    given, must be the head turn (422 otherwise). ``render_character_ids``,
    ``output_viewpoint`` and ``prompt_params`` override the values the turn was played with;
    omitted, the recorded (resolved) ones are reused. ``budget`` is this call's own (#69).
    """

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        json_schema_extra={
            "examples": [
                {
                    "output_viewpoint": "character:01J9Z8Q4N5V6W7X8Y9Z0A1B2C3",
                    "prompt_params": {"temperature": 0.9},
                }
            ]
        },
    )

    turn: StrictInt | None = Field(default=None, ge=1)
    render_character_ids: list[Ulid] | None = Field(
        default=None, min_length=1, max_length=MAX_RENDER_CHARACTERS
    )
    output_viewpoint: str | None = Field(default=None, max_length=MAX_ID_CHARS + 16)
    prompt_params: GenerationSettings | None = None
    budget: BudgetOverride | None = None
    directive: RegenerateDirective | None = None
    """#241 (FR-COMMIT-12): the author directs the outcome ("the knocker is George, her ex"):
    gated like any input, parsed by ``directive_parse``; a binding of an open question is
    reconciled with recorded history before anything commits (a conflict proceeds as a
    ``directed_resolution`` amendment under ``resolution_mode`` and ``preview``). On a Lite story
    (#244, FR-LITE-8) the directive is a nudge for that regeneration only."""
    resolution_mode: ResolutionMode = "synchronous"
    preview: PreviewMode = "preview_first"


class CorrectRequest(BaseModel):
    """``POST /stories/{id}/correct`` and ``Engine.correct`` (FR-RESP-14; #598, ADR-174).

    ``turn`` must be the story's latest active turn (409 ``not_latest_turn`` otherwise) and not
    itself a correction (409 ``already_corrected``). ``player_input`` replaces the turn's input:
    the story is rewound to before the turn and the replacement played, in one operation, and
    the replaced turn becomes a dormant continuation (``swap`` restores it). The actor is the
    turn's. ``render_character_ids``, ``output_viewpoint`` and ``prompt_params`` override the
    values the turn was played with; omitted, the recorded ones are reused. ``budget`` is this
    call's own (#69)."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        json_schema_extra={
            "examples": [{"turn": 3, "player_input": {"do": "Jenni searches the desk."}}]
        },
    )

    turn: StrictInt = Field(ge=1)
    player_input: PlayerInputBody
    render_character_ids: list[Ulid] | None = Field(
        default=None, min_length=1, max_length=MAX_RENDER_CHARACTERS
    )
    output_viewpoint: str | None = Field(default=None, max_length=MAX_ID_CHARS + 16)
    prompt_params: GenerationSettings | None = None
    budget: BudgetOverride | None = None

    def regenerating(self) -> RegenerateRequest:
        """The regenerate of the latest turn this correction runs, with replacement input."""
        return RegenerateRequest(
            turn=self.turn,
            render_character_ids=self.render_character_ids,
            output_viewpoint=self.output_viewpoint,
            prompt_params=self.prompt_params,
            budget=self.budget,
        )


@dataclass(frozen=True, slots=True)
class FinishedMessage:
    """The finished reply: the ``message_rendered`` event's id and its text; for a structured
    turn (#152), how it was composed (``polished`` or ``deterministic``). ``mode`` is left out
    of the stored result when unset, so a Lite turn's stored and replayed message has exactly
    its pre-#152 shape."""

    message_id: str
    text: str
    mode: Annotated[
        Literal["polished", "deterministic"] | None, Field(exclude_if=lambda v: v is None)
    ] = None


SAFE_FALLBACK = "safe_fallback"
"""The ``degradation`` entry of a turn whose reply is the safe fallback (#68)."""
QUARANTINED_CONTEXT = "quarantined_context"
"""The ``degradation`` entry of a turn whose rejected renders quarantined context records
(FR-GUARD-5; #145): the regeneration ran without them."""
PIN_QUARANTINED = "pin_quarantined"
"""The warning naming an author pin the convergence rule quarantined (#145)."""


@dataclass(frozen=True, slots=True)
class TurnWarning:
    """Something the turn did that the consumer should know (#145: ``pin_quarantined``, an
    author pin the output gate's convergence rule quarantined, with its ``memory_id``; #174:
    ``primary_not_present``, a named primary not in the scene, with its ``character_id``)."""

    kind: str
    memory_id: str | None = None
    character_id: str | None = None


@dataclass(frozen=True, slots=True)
class GuardrailViolationItem:
    """An output policy the released reply breaks (#68)."""

    policy_id: str
    name: str
    message: str
    kind: str


@dataclass(frozen=True, slots=True)
class GuardrailReport:
    """The output gate's outcome for the released reply (#68): its violations (empty unless the
    last-resort fallback line broke a policy) and whether it is the safe fallback."""

    violations: list[GuardrailViolationItem] = field(default_factory=list)
    fallback_used: bool = False


@dataclass(frozen=True, slots=True)
class BudgetReport:
    """What the turn's budget allowed and spent (#69): the cap, the guardrail calls G it
    reserved (``guardrail_input``, ``guardrail_output``) and the calls it counted, which equal
    the entries of ``model_calls``."""

    max_calls: int | None
    reserved: dict[str, int]
    used: int


@dataclass(frozen=True, slots=True)
class DegradationStep:
    """A degradation step the turn took (NFR-PERF-7) and why: ``safe_fallback`` because the
    polish budget was spent (``retry_budget``), the call budget could not afford
    the regeneration (``call_budget``), or the deadline passed (``deadline``)."""

    step: str
    cause: str
    beat: int | None = None
    """#1014 (FR-REPAIR-5): a repair's per-beat entry: the beat's index in the turn."""
    character_id: str | None = None
    """#1014: the beat's speaker (``None``: the narrator)."""
    rung: str | None = None
    """#1014: the rung the beat ended at (``ladder.RepairResult.rung_name``)."""
    violations: tuple[str, ...] | None = None
    """#1014: the codes of what flagged the beat (``ladder.violation_codes``)."""
    kind: str | None = None
    """#1014: the beat's kind, for the viewpoint filter only (never in the API)."""

    def payload(self) -> dict[str, Any]:
        """The ``turn_report.degradation_details`` entry: ``step`` and ``cause``, and a
        repair's per-beat fields (#1014; ``character_id`` ``None`` for the narrator)."""
        if self.beat is None:
            return {"step": self.step, "cause": self.cause}
        return {
            "step": self.step,
            "cause": self.cause,
            "beat": self.beat,
            "character_id": self.character_id,
            "rung": self.rung,
            "violations": list(self.violations or ()),
            "kind": self.kind,
        }


@dataclass(frozen=True, slots=True)
class TurnIncomplete:
    """#1113 (ADR-236): why a progressive turn ended ``incomplete`` (``deadline``, ``budget``,
    ``model_unavailable``, ``timeline_changed``, ``revision_conflict``, ``interrupted``, …; a
    code, never content) and the primaries whose speaker stages committed, in order."""

    reason: str
    delivered: list[str] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class RespondResult:
    """What a Lite turn returns (FR-RESP-1): the finished message, the turn's beats for the
    resolved viewpoint, its position, the new revision, what it cost, and the configuration it
    ran under (its fingerprint, capabilities and quality status, FR-PROF-12,16)."""

    message: FinishedMessage
    beats: list[HistoryItem]
    turn: int
    variant: int
    timeline_revision: int
    output_viewpoint: str
    model_calls: list[ModelCall]
    elapsed_ms: int
    audience_filter: AudienceFilter = "none"
    degradation: list[str] = field(default_factory=list)
    guardrail: GuardrailReport = field(default_factory=GuardrailReport)
    """The output gate's outcome (#68): always present."""
    call_counts: dict[str, int] = field(default_factory=dict)
    """``model_calls`` counted by purpose (#69)."""
    budget: BudgetReport | None = None
    """The turn's budget and what it spent (#69)."""
    degradation_details: list[DegradationStep] = field(default_factory=list)
    """Each ``degradation`` step with its cause (#69)."""
    queued_ms: int | None = None
    """How long the turn waited in its story's queue before it started (#76); ``None`` when it
    was never queued."""
    first_call_offset_ms: int | None = None
    """From the turn reaching the front (a queued turn starting, else the request arriving) to
    its first model call starting (#76); ``elapsed_ms`` starts at the same moment."""
    fingerprint: str | None = None
    """The fingerprint of the configuration the turn ran under (FR-PROF-16; #109); ``None``
    only in a result stored before fingerprints existed."""
    capabilities: list[str] = field(default_factory=list)
    """The capabilities that configuration enables (#109)."""
    quality_status: QualityStatus | None = None
    """That configuration's quality status: ``uncertified`` in M3 (#109)."""
    warnings: list[TurnWarning] = field(default_factory=list)
    """What the turn did that the consumer should know (#145: ``pin_quarantined``)."""
    profile: ProfileVersionRef | None = None
    """The engine profile and the version the turn ran under (C-16, FR-PROF-6; #113): the
    configuration it captured at its start. ``None`` only in a result stored before #113."""
    config_revision: int | None = None
    """The story's configuration revision when the turn started (#113): it moves with every
    change of the story's settings, profile or overrides. ``None`` only in a result stored
    before #113."""
    replayed: bool = False
    """``True`` when an ``Idempotency-Key`` retry returned this stored result (#61)."""
    clock: TurnClock | None = None
    """The world clock before and after the turn (FR-CLOCK-13; #193); ``None`` when the story
    runs the clock off (and in a result stored before #193)."""
    order: list[str] = field(default_factory=list)
    """#174: a structured turn with several primaries, their ids in the order they rendered
    (the request's, or the director's); empty otherwise."""
    interaction_mode: str | None = None
    """#175: a structured turn under per-character renders, the mode it ran in (``sequential``
    or ``simultaneous``, as requested); ``None`` otherwise."""
    adjudications: list[dict[str, Any]] = field(default_factory=list)
    """#175: a simultaneous turn's settled conflicts, ``{object, winner, loser, rule}``."""
    roles: dict[str, dict[str, str]] = field(default_factory=dict)
    """#176: a structured turn under per-character renders, every present character's role for
    the turn, ``{cid: {role, source}}``; empty otherwise."""
    escalation_deferred: list[dict[str, Any]] = field(default_factory=list)
    """#176 (FR-MULTI-10): the reactive characters whose escalation was unavailable,
    ``{character_id, reason: fixed_role|budget, needed}``."""
    deferred_characters: list[dict[str, Any]] = field(default_factory=list)
    """#176 (NFR-PERF-7 (6)): the named primaries budget planning deferred to a later turn,
    ``{character_id, reason, fixed}``."""
    reduced_characters: list[str] = field(default_factory=list)
    """#176 (NFR-PERF-7 (6)): the named primaries budget planning turned into reactive
    narration."""
    present_character_ids: list[str] | None = None
    """#1019 (FR-MULTI-9): a structured turn's present set (the characters at the turn actor's
    place as it started; the whole cast in a story with no placements), sorted, without the
    player's character and the actor; ``None`` for a Lite turn."""
    player_view: str | None = None
    """#177 (FR-RESP-13): the player view the result was produced under (``character`` or
    ``story``); ``None`` only in a result stored before #177."""
    images: list[StoryImageItem] = field(default_factory=list)
    """#261 (FR-IMG-5): the story images positioned within the returned turn for the output
    viewpoint, in order; the REST ``beats`` hold them in place."""
    pending_images: list[PendingImage] = field(default_factory=list)
    """#265 (FR-IMG-6): the automatic images the turn queued (``illustration_mode = auto``),
    ``{job_id, position: {turn, beat}}`` in beat order; each appears in history at its position
    once its job promotes it. Empty unless the turn queued one."""
    incomplete: Annotated[TurnIncomplete | None, Field(exclude_if=lambda v: v is None)] = None
    """#1113 (ADR-236, FR-EXT-16): a progressive turn that ended after a speaker stage without
    completing: why, and the primaries whose stages committed; the result then holds what those
    stages committed (its message their deterministic assembly). Left out of every other
    result, so an ordinary turn's stored and replayed result keeps its shape."""
    reconcile: list[dict[str, Any]] = field(default_factory=list)
    """#177 (FR-MULTI-3): a structured turn's reconciled concurrent commitments, ``{proposition,
    winner_beat, loser_beat, rule}``; empty when nothing contradicted."""
    state_effects: list[dict[str, Any]] = field(default_factory=list)
    settled_effects: list[dict[str, Any]] = field(default_factory=list)
    """#217 (FR-EXT-21 (e)): the State changes late settlements committed in the inter-turn
    slots since the previous response, each as ``state_effects`` lists a change (``source:
    settlement``), a ``hidden`` State's only for ``omniscient``; empty when none."""
    reconciliation: dict[str, int] | None = None
    """#210 (FR-EXT-10): ``{count}``, how many effects the story's reconciliation status lists
    (``GET /stories/{id}/reconciliation``); ``None`` when the story has no outbox row."""
    reconciliation_required: list[dict[str, Any]] = field(default_factory=list)
    """#211 (FR-EXT-14): the claimed, ``unknown`` or confirmed external effects of the turns
    the commit took out of the active timeline (a regenerate's retired variant, a rewound tail
    written over), ``{outbox_id, provider, status, value?}``; empty when none."""
    coverage_gaps: list[dict[str, Any]] = field(default_factory=list)
    """#229 (FR-PROF-8): a structured turn's ``{capability, from_turn, to_turn}`` runs of turns
    a capability its reads use has no data for; empty when none."""
    notices: list[dict[str, Any]] = field(default_factory=list)
    """#598 (FR-RESP-14): a structured turn under ``player_authority = co_author`` and
    ``co_author_knowledge = confirm``, one ``implausible_knowledge`` notice per presupposition of
    the player's narration the narrated character had no path to, ``{id, kind, character_id,
    claim_text, turn, correctable, external_effects}``; empty when none."""
    """#187 (FR-RESP-7): the State changes a structured turn committed, ``{state, scope_key,
    old_value, new_value, reason, source, contingency, status}``, a ``hidden`` State's only for
    ``omniscient``; empty otherwise."""


@dataclass(frozen=True, slots=True)
class RegenerateResult(RespondResult):
    """What a regenerate returns: the respond result of the new variant, and the variant it
    replaced (now ``dormant``, swappable back)."""

    previous_variant: int = 0


__all__ = [
    "MAX_INPUT_CHARS",
    "PIN_QUARANTINED",
    "QUARANTINED_CONTEXT",
    "SAFE_FALLBACK",
    "TURN_OVERRIDES",
    "BudgetOverride",
    "BudgetReport",
    "CorrectRequest",
    "DegradationStep",
    "FinishedMessage",
    "GuardrailReport",
    "GuardrailViolationItem",
    "PlayerInputBody",
    "RecentMessage",
    "RegenerateDirective",
    "RegenerateRequest",
    "RegenerateResult",
    "RespondRequest",
    "RespondResult",
    "SceneContext",
    "TurnIncomplete",
    "TurnWarning",
    "body_of",
]
