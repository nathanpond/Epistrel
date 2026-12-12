"""Per-story settings: the typed view of ``stories.settings`` (FR-CONC-15).

#47 creates the schema with the one setting it needs; #50 adds the two a story is created with
(``turn_concurrency``, ``default_output_viewpoint``); #57 adds the Lite generation settings
(``generation_settings``, ``lite_window_messages``, overriding the deployment's
``LiteDefaults``); #63 adds ``turn_queue_max`` and ``turn_deadline`` (``turn_concurrency`` and
``turn_queue_max`` live in their own ``stories`` columns), #64 tags every setting
interpretive or prospective, and #69 adds ``max_model_calls_per_turn``. Settings are read
when an operation starts (prospective settings never affect work already in flight).

**Engine dials live in the engine profile (FR-PROF-5; #113).** A story's settings describe the
story (FR-SCN-2's story settings defaults): its concurrency, its default output viewpoint, its
revalidation budget, its summary chunking and its audit retention. How hard the engine works is
the story's engine profile, with the deployment's ``profile_defaults`` under it and the story's
own overrides (``story_profile_overrides``) over it (``core.profiles.effective``). #113 moved
M2's engine dials there: the generation settings, the verbatim window, the summary's token cap,
the per-turn call cap and deadline, and the polish budget (``SUPERSEDED_STORY_SETTINGS``,
``SUPERSEDED_DEPLOYMENT_SETTINGS``). A write naming one of them is 422, and the error names the
profile setting that replaced it.

**Classification (FR-CONC-15, #64).** Every leaf setting of ``StorySettings`` and
``DeploymentSettings`` carries ``Annotated[..., ConfigClass.interpretive]`` or
``Annotated[..., ConfigClass.prospective]``: an *interpretive* change applies to every operation
that commits after it (a turn in flight is re-checked under it at commit, FR-CONC-16), a
*prospective* one only to operations that start after it. ``setting_class`` reads the tag; an
untagged setting is interpretive (``test_u_18`` fails the build when one is missing).
"""

from __future__ import annotations

import copy
import types
import typing
from collections.abc import Iterator, Mapping
from enum import StrEnum
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainValidator,
    StrictBool,
    StrictFloat,
    StrictInt,
    WithJsonSchema,
    field_validator,
    model_validator,
)
from pydantic.fields import FieldInfo
from pydantic_core import PydanticCustomError

from epistrel.core import latency
from epistrel.core.context import CONTROL_CHARACTERS as _CONTROLS
from epistrel.core.errors import InvalidRequest
from epistrel.core.seeds.profiles import LITE_PRESET_ID
from epistrel.core.seeds.profiles import profile_defaults as seeded_profile_defaults


class ConfigClass(StrEnum):
    """FR-CONC-15: how a setting's change reaches work in flight (see the module docstring)."""

    interpretive = "interpretive"
    prospective = "prospective"


INTERPRETIVE = ConfigClass.interpretive
PROSPECTIVE = ConfigClass.prospective

DEFAULT_REGENERATE_RETRY_BUDGET = 2
DEFAULT_AUDIT_RETENTION_DAYS = 90
AUDIT_RETENTION_MIN_DAYS = 1
AUDIT_RETENTION_MAX_DAYS = 3650
DEFAULT_GUARDRAIL_RETRY_BUDGET = 2
MAX_GUARDRAIL_RETRY_BUDGET = 5

# -- Lite generation settings (FR-LITE-4, FR-RESP-3; #57) -------------------------------------

LengthName = Literal["short", "medium", "long"]
LENGTH_TOKENS: Mapping[str, int] = {"short": 150, "medium": 400, "long": 800}
"""``max_tokens`` of each named response length."""
MAX_LENGTH_TOKENS = 4_000
Length = LengthName | Annotated[StrictInt, Field(ge=1, le=MAX_LENGTH_TOKENS)]
"""A response length: a name (``short``/``medium``/``long``) or a token cap."""

DEFAULT_LITE_WINDOW_MESSAGES = 30
"""How many of the latest transcript rows a Lite prompt keeps verbatim before older ones are
summarised (FR-LITE-1,2)."""
MAX_LITE_WINDOW_MESSAGES = 500
DEFAULT_LITE_SUMMARY_CHUNK = 10
"""How many transcript rows one level-0 summary segment covers (FR-LITE-2; #72): two per turn,
so 5 turns."""
MAX_LITE_SUMMARY_CHUNK = 200
DEFAULT_LITE_SUMMARY_MAX_TOKENS = 2_000
"""M2's default token cap of the rolling summary (``lite_summary_max_tokens``, #72: above it
adjacent segments merge into a coarser level, FR-LITE-2). #113 moved the cap to the profile's
``memory.rolling_summary.compress_threshold_tokens``, whose Lite value is 6,000."""
MIN_LITE_SUMMARY_MAX_TOKENS = 100
MAX_LITE_SUMMARY_MAX_TOKENS = 100_000


class GenerationSettings(BaseModel):
    """Generation settings at one layer: deployment Lite defaults, story override, or a
    request's ``prompt_params``. ``None`` inherits from the layer below."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    temperature: Annotated[StrictFloat | None, PROSPECTIVE] = Field(default=None, ge=0.0, le=2.0)
    top_p: Annotated[StrictFloat | None, PROSPECTIVE] = Field(default=None, ge=0.0, le=1.0)
    length: Annotated[Length | None, PROSPECTIVE] = None


DEFAULT_LITE_GENERATION = GenerationSettings(temperature=0.8, top_p=0.95, length="medium")
"""M2's Lite generation defaults, which the Lite preset's ``models.generation`` carries (#106);
``resolve_generation`` falls back to its length when no layer names one."""


class ResolvedGeneration(BaseModel):
    """The generation settings a turn runs with, every layer applied (recorded on the
    operation's ``config_revisions.generation_settings``)."""

    model_config = ConfigDict(frozen=True)

    temperature: float | None
    top_p: float | None
    length: Length
    max_tokens: int


def max_tokens_for(length: Length) -> int:
    return LENGTH_TOKENS[length] if isinstance(length, str) else length


def resolve_generation(*layers: GenerationSettings | None) -> ResolvedGeneration:
    """Apply ``layers`` lowest first (the story's effective configuration, then the request,
    FR-LITE-4): each set key wins."""
    values: dict[str, Any] = {}
    for layer in layers:
        if layer is not None:
            values.update(layer.model_dump(exclude_none=True))
    length: Length = values.get("length", DEFAULT_LITE_GENERATION.length or "medium")
    return ResolvedGeneration(
        temperature=values.get("temperature"),
        top_p=values.get("top_p"),
        length=length,
        max_tokens=max_tokens_for(length),
    )


class LiteDefaults(BaseModel):
    """The deployment's Lite summary chunking, stored under ``deployment_state.settings`` (#57,
    #72). The generation defaults, the verbatim window and the summary's token cap moved to the
    deployment's ``profile_defaults`` (#113)."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    lite_summary_chunk: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_LITE_SUMMARY_CHUNK, ge=2, le=MAX_LITE_SUMMARY_CHUNK
    )
    """Transcript rows per level-0 summary segment (#72); chunks are whole turns, two rows
    each. Prospective: the next summary job uses the value in force when it starts."""


# -- story-level text caps (FR-LITE-3; #60) ------------------------------------------------------

DEFAULT_MAX_PINNED_MEMORIES = 50
MAX_PINNED_MEMORIES_LIMIT = 500
DEFAULT_MAX_CUSTOM_INSTRUCTIONS_CHARS = 4_000
MAX_CUSTOM_INSTRUCTIONS_CHARS_LIMIT = 20_000
PINNED_ITEM_MAX_CHARS = 2_000
"""The longest pinned memory, in code points after NFC normalisation and trimming."""


class StoryTextCaps(BaseModel):
    """The deployment's caps on pinned memories and custom instructions, stored under
    ``deployment_state.settings`` (#60). ``max_pinned_memories`` is a ceiling: a story may hold
    no more pinned memories than it, nor than its effective configuration's ``pins.max_pinned``
    (#113). Prospective: an edit is checked against the caps in force when it starts, and a
    lowered cap never touches what is already stored."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    max_pinned_memories: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MAX_PINNED_MEMORIES, ge=1, le=MAX_PINNED_MEMORIES_LIMIT
    )
    max_custom_instructions_chars: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MAX_CUSTOM_INSTRUCTIONS_CHARS, ge=1, le=MAX_CUSTOM_INSTRUCTIONS_CHARS_LIMIT
    )


# -- the story cast limit (FR-MULTI-12; #828) ----------------------------------------------------

DEFAULT_MAX_STORY_CAST = 50
STORY_CAST_LIMIT_MAX = 200
"""The highest ``max_story_cast`` an operator may set (and ``StorySpec.characters``'s published
``maxItems``)."""


class StoryCastSettings(BaseModel):
    """The most full characters (weight ``major``, FR-EPI-10) a story's cast may hold, stored
    under ``deployment_state.settings`` (FR-MULTI-12; #828). A ``minor`` character never
    counts. Prospective: creating a story, adding a character and promoting one to ``major`` are
    checked against the value in force at the time; a lowered limit never removes characters,
    and a story already above it keeps every operation except growing its cast."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    max_story_cast: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MAX_STORY_CAST, ge=1, le=STORY_CAST_LIMIT_MAX
    )


# -- the idempotency result window (FR-CONC-6; #61) ----------------------------------------------

DEFAULT_IDEMPOTENCY_RESULT_WINDOW_HOURS = 24
MAX_IDEMPOTENCY_RESULT_WINDOW_HOURS = 24 * 30


class IdempotencySettings(BaseModel):
    """How long a mutating request's full result is kept under its ``Idempotency-Key``, in
    hours, stored under ``deployment_state.settings`` (#61). Prospective: a request keeps the
    window in force when it started; after it only the tombstone remains."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    idempotency_result_window: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_IDEMPOTENCY_RESULT_WINDOW_HOURS,
        ge=1,
        le=MAX_IDEMPOTENCY_RESULT_WINDOW_HOURS,
    )


TurnConcurrency = Literal["reject", "queue"]
InteractionMode = Literal["sequential", "simultaneous"]
"""FR-MULTI-5 (#174): how a turn's primaries render, one after another seeing what the earlier
ones did (``sequential``), or each against the turn's starting state (``simultaneous``, #175: its
conflicting actions settled by the story's tie-break, FR-MULTI-8)."""
SequenceOrder = Literal["request", "director"]
"""FR-MULTI-6 (#174): who orders a ``sequential`` turn's primaries."""
PlayerView = Literal["character", "story"]
"""FR-RESP-13 (#177): what a character viewpoint's output holds, only what the character
perceived (``character``, the audience filter) or every beat of the story (``story``)."""
DEFAULT_PLAYER_VIEW: PlayerView = "character"
PlayerAuthority = Literal["own_character", "co_author"]
"""FR-RESP-11 (#180): the player's authority over the other characters, none beyond its own
character (``own_character``: input about another character is a request) or narration of their
observable actions (``co_author``), never their thoughts."""
DEFAULT_PLAYER_AUTHORITY: PlayerAuthority = "own_character"
CoAuthorKnowledge = Literal["confirm", "free"]
"""FR-RESP-14 (#598, ADR-174): how the ``co_author`` player's narration of another character is
held to what that character could know: a presupposition it had no path to is accepted under
both, with an ``implausible_knowledge`` notice under ``confirm``."""
DEFAULT_CO_AUTHOR_KNOWLEDGE: CoAuthorKnowledge = "confirm"
DirectiveSupport = Literal["support", "selfonly"]
"""FR-DIRECT-2 (#1060, the owner's decision 2026-11-28): what a pending ephemeral directive
licenses in verification. ``support``: an actor's uncertain claim that the directive's words
bear on passes; ``selfonly``: only such a claim about the actor itself
(``orchestrator.verify.licensed``)."""
DEFAULT_DIRECTIVE_SUPPORT: DirectiveSupport = "support"
DEFAULT_INTERACTION_MODE: InteractionMode = "sequential"
PrimarySelection = Literal["requested", "addressed"]
"""#1110 (FR-MULTI-6,9; ADR-232): which of a turn's requested characters render as primaries.
``requested``: every one (the behaviour before #1110); ``addressed``: those the player's input
names or addresses, plus the turn actor, the rest reacting through reactive narration."""
DEFAULT_PRIMARY_SELECTION: PrimarySelection = "requested"
Delivery = Literal["whole", "progressive"]
"""#1112 (ADR-236): how a structured turn is delivered. ``whole``: one finished message (the
behaviour before ADR-236); ``progressive``: each primary's beats are final when it settles, so
they can be delivered then (no polish; the message is the deterministic assembly of the parts)."""
DEFAULT_DELIVERY: Delivery = "whole"
PROGRESSIVE_DELIVERY: Delivery = "progressive"
DELIVERY_MODE_CONFLICT = "delivery_mode_conflict"
"""#1112 (ADR-236): the 422 reason for ``delivery = progressive`` with ``interaction_mode =
simultaneous``, whose tie-break can rewrite any primary after all of them rendered."""
DELIVERY_EFFECTS_CONFLICT = "delivery_effects_conflict"
"""#1113 (ADR-239): the 422 reason for a progressive turn on a story with a ``synchronous``
write-capable provider's State, whose effects make a turn staged on its own (FR-EXT-16)."""
Speculate = Literal["off", "on"]
"""#1117 (ADR-240): next-speaker speculation in a sequential turn with several primaries.
``off``: each primary renders after the one before it settles (the behaviour before ADR-240);
``on``: the next primary's render starts while the one before it is checked, and is kept only
when its prompt, rebuilt once that primary settles, is byte-identical."""
DEFAULT_SPECULATE: Speculate = "off"
SPECULATE_ON: Speculate = "on"
EarlyDelivery = Literal["off", "lead", "stream"]
"""#1164 (ADR-258): early delivery of a progressive turn's first speaker. ``off``: the first
primary commits as one stage once its whole render settled (the behaviour before ADR-258);
``lead``: its clean leading beats (``orchestrator.structured.progressive.lead_prefix``) commit
and are delivered before the rest of the render is extracted, and the rest commits as a second
speaker stage of the same primary; ``stream`` (#1158, ADR-261): the first primary's render
streams to the engine, and each beat is checked as it completes and may commit before the
render ends (#1174). Null resolves to ``stream`` under the Interactive preset with
progressive delivery (ADR-265) and to ``off`` otherwise
(``orchestrator.structured.progressive.early_delivery_of``)."""
EARLY_DELIVERY_OFF: EarlyDelivery = "off"
EARLY_DELIVERY_LEAD: EarlyDelivery = "lead"
EARLY_DELIVERY_STREAM: EarlyDelivery = "stream"
EARLY_DELIVERY_EARLY: frozenset[str] = frozenset({EARLY_DELIVERY_LEAD, EARLY_DELIVERY_STREAM})
"""The values that deliver part of the first primary before its render settles, so need
``delivery = progressive``: ``lead`` (ADR-258) and ``stream`` (ADR-261)."""
EARLY_DELIVERY_CONFLICT = "early_delivery_conflict"
"""#1164 (ADR-258): the 422 reason for ``early_delivery`` ``lead`` (or ``stream``, #1173,
ADR-261) without ``delivery = progressive``."""
MAX_PRIMARIES_LIMIT = 6
"""The most primaries one structured turn renders (``orchestrator.structured.multi``), and so
the highest ``max_primaries``."""
IllustrationMode = Literal["on_request", "auto"]
"""FR-IMG-6 (#265): whether a story's images are made only when the consumer asks
(``on_request``) or also automatically at the points a render marks (``auto``)."""
DEFAULT_ILLUSTRATION_MODE: IllustrationMode = "on_request"
DEFAULT_MAX_AUTO_IMAGES_PER_TURN = 1
MAX_AUTO_IMAGES_PER_TURN_LIMIT = 4
DEFAULT_OBJECT_LAPSE_MINUTES = 60
OBJECT_LAPSE_MINUTES_LIMIT = 10_080
"""FR-VERIFY-16 (#1160, ADR-255): a minted scene object's lapse window, in story minutes, 1 to
10,080 (a week); the owner's default is an hour."""
TIE_BREAK_PATTERN = r"^(request_order|director|state:[a-z][a-z0-9_]{0,63})$"
"""FR-MULTI-8 (#175): a ``simultaneous`` turn's tie-break, ``request_order`` (the earlier-named
primary's action stands), ``director`` (one narrator call chooses) or ``state:<name>`` (#188: a
numeric State of the story, such as initiative; the higher value at the turn's start wins,
``core.states.validate_state_tie_break``)."""
REQUEST_ORDER_TIE_BREAK = "request_order"
STATE_TIE_BREAK_PREFIX = "state:"
TIE_BREAK_STATE_INVALID = "tie_break_state_invalid"
"""#188: a ``state:<name>`` tie-break that names no numeric State of the story: refused 422 when
it is written, and a turn falls back to request order with this warning."""


def state_tie_break_name(value: object) -> str | None:
    """The State a ``state:<name>`` tie-break names (``None`` for any other value)."""
    if isinstance(value, str) and value.startswith(STATE_TIE_BREAK_PREFIX):
        return value[len(STATE_TIE_BREAK_PREFIX) :]
    return None


TURN_QUEUE_MAX_MIN = 1
TURN_QUEUE_MAX_LIMIT = 50
DEFAULT_TURN_QUEUE_MAX = 5
"""The deployment's default bound on a ``queue`` story's waiting turns (FR-CONC-5; #63)."""
DEFAULT_TURN_DEADLINE_S = 45.0
"""A turn's default deadline in seconds (NFR-PERF-6): the Lite preset's ``budgets.deadline_ms``
(45,000) and the deadline of work outside a turn's budget."""
MAX_TURN_DEADLINE_S = 600.0
MIN_CALLS_PER_TURN = 1
MIN_DEADLINE_S = 0.5
"""The shortest ``deadline_s`` a request's own budget may ask for (#69)."""
MAX_CALLS_PER_TURN = 50
LITE_BASE_CALLS = 9
"""NFR-PERF-6's ``4 + 5 per primary`` with one primary: the Lite default cap is this plus G."""
COLUMN_SETTINGS = ("turn_concurrency", "turn_queue_max")
"""Settings that live in their own ``stories`` columns (#63) rather than in ``settings``."""

SUPERSEDED_STORY_SETTINGS: Mapping[str, str] = types.MappingProxyType(
    {
        "generation_settings": "models.generation",
        "lite_window_messages": "memory.rolling_summary.window_messages",
        "lite_summary_max_tokens": "memory.rolling_summary.compress_threshold_tokens",
        "max_model_calls_per_turn": "budgets.model_calls",
        "turn_deadline": "budgets.deadline_ms",
        "guardrail_retry_budget": "repair.polish.max_regenerations",
    }
)
"""M2's story settings that were engine dials, with the profile setting that replaced each
(FR-PROF-5; #113): a story overrides it through ``PATCH /stories/{id}/profile-overrides``. A
story settings write naming one is 422. ``turn_deadline`` was seconds; ``budgets.deadline_ms``
is milliseconds."""


def superseded(key: str, field: str) -> InvalidRequest:
    """The 422 for one of M2's story engine dials (``SUPERSEDED_STORY_SETTINGS``), naming the
    profile setting that replaced it (``details.replacement``, ``reason: superseded``)."""
    replacement = SUPERSEDED_STORY_SETTINGS[key]
    return InvalidRequest(
        f"{key!r} is an engine dial of the story's profile now: override "
        f"{replacement} with PATCH /stories/{{id}}/profile-overrides",
        {"field": field, "reason": "superseded", "replacement": replacement},
    )


SUPERSEDED_DEPLOYMENT_SETTINGS: Mapping[str, str] = types.MappingProxyType(
    {
        "lite_generation_defaults": "models.generation",
        "lite_window_messages": "memory.rolling_summary.window_messages",
        "lite_summary_max_tokens": "memory.rolling_summary.compress_threshold_tokens",
        "max_model_calls_per_turn": "budgets.model_calls",
    }
)
"""M2's deployment settings that were engine dials, with the ``profile_defaults`` setting that
replaced each (FR-PROF-5; #113). ``PUT /admin/settings`` naming one is 422."""


class TurnQueueDefaults(BaseModel):
    """The deployment's default ``turn_queue_max``, stored under ``deployment_state.settings``
    (#63; #64 exposes it). A story's own ``turn_queue_max`` overrides it. Prospective."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    turn_queue_max: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_TURN_QUEUE_MAX, ge=TURN_QUEUE_MAX_MIN, le=TURN_QUEUE_MAX_LIMIT
    )


CHARACTER_VIEWPOINT_PREFIX = "character:"
OMNISCIENT = "omniscient"


RetconTiming = Literal["include_if_possible", "ask_author"]
"""#240: ``StorySettings.ambiguous_retcon_timing``'s values."""
BackfillConflictPolicy = Literal["last_mention", "first_mention", "ask"]
"""#230: ``StorySettings.backfill_conflict_policy``'s values."""


class PrunePolicy(BaseModel):
    """#248 (FR-STORE-32): prune the story's dormant continuations and discarded tails older
    than ``older_than_days`` (1 to 3650), daily."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    older_than_days: Annotated[StrictInt, PROSPECTIVE] = Field(ge=1, le=3650)


class StorySettings(BaseModel):
    """A story's settings: what the story is, never how hard the engine works (FR-PROF-5; the
    engine dials are its profile's, ``SUPERSEDED_STORY_SETTINGS``). Unknown keys are kept so
    later stories' settings survive a read."""

    model_config = ConfigDict(extra="allow", frozen=True, use_attribute_docstrings=True)

    regenerate_retry_budget: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_REGENERATE_RETRY_BUDGET, ge=0, le=10
    )
    """How many times a turn whose read set was touched is regenerated before the call fails
    with ``revision_conflict`` (FR-CONC-4c). Prospective."""

    turn_concurrency: Annotated[TurnConcurrency, PROSPECTIVE] = "reject"
    """Same-story turn concurrency (FR-CONC-5): ``reject`` refuses an overlapping turn as busy
    (423 ``story_busy``), ``queue`` queues it in a per-story FIFO (#63). Stored in its own
    ``stories`` column. Prospective: a change applies to requests that arrive after it."""

    turn_queue_max: Annotated[StrictInt | None, PROSPECTIVE] = Field(
        default=None, ge=TURN_QUEUE_MAX_MIN, le=TURN_QUEUE_MAX_LIMIT
    )
    """How many turns may wait behind the running one under ``queue`` (``None``: the
    deployment's ``turn_queue_max``, default 5); one more is 423 ``story_busy``. Stored in its
    own ``stories`` column. Prospective."""

    default_output_viewpoint: Annotated[str | None, INTERPRETIVE] = None
    """The viewpoint a read or respond falls back to when the request names none and has no
    actor (FR-RESP-12): ``character:<id>``, never ``omniscient`` (#59 resolves it).
    Interpretive: a Lite turn depends on it (#64)."""

    lite_summary_chunk: Annotated[StrictInt | None, PROSPECTIVE] = Field(
        default=None, ge=2, le=MAX_LITE_SUMMARY_CHUNK
    )
    """The story's override of the transcript rows per level-0 summary segment (#72)."""

    audit_retention_days: Annotated[StrictInt | None, PROSPECTIVE] = Field(
        default=None, ge=AUDIT_RETENTION_MIN_DAYS, le=AUDIT_RETENTION_MAX_DAYS
    )
    """How many days this story's audit records are kept before the ``retention_sweep`` deletes
    them (FR-STORE-30; #71), 1 to 3650. ``None``: the deployment's ``audit_retention_days``
    (default 90). Never affects story history. Prospective."""

    prune_policy: Annotated[PrunePolicy | None, PROSPECTIVE] = None
    """The story's opt-in pruning policy (FR-STORE-32; #248): ``null`` (the default) keeps every
    discarded tail and dormant continuation; ``{older_than_days}`` has the daily ``prune_run``
    prune those older than that. Setting or changing it deletes nothing by itself. Prospective."""

    allow_new_arrivals: Annotated[StrictBool, INTERPRETIVE] = True
    """Whether new arrivals may be introduced (FR-VERIFY-11; #144): a director pass's arrival
    (a ``located_at``/``present_at`` claim on a person with no prior placement) is permitted
    novelty, and a render may bring in a new unmodeled person as scene texture, only while this
    is on. Genesis copies the scenario's ``story_settings_defaults.allow_new_arrivals``; a story
    without it reads true. Interpretive: a structured turn's permission checks depend on it
    (#136's re-check at commit)."""

    interaction_mode: Annotated[InteractionMode | None, PROSPECTIVE] = None
    """How a turn with several primaries renders them (FR-MULTI-5; #174): ``sequential`` (each
    later primary renders seeing the checked beats of those before it) or ``simultaneous``
    (#175: every primary renders against the turn's starting state, seeing none of the others'
    reactions, and conflicting actions are settled by ``simultaneous_tie_break``). ``None``:
    the scenario's setting when genesis kept it inactive (``inactive``, capability
    ``multi_character``, #122), else ``sequential``. A request overrides it. Prospective."""

    sequence_order: Annotated[SequenceOrder | None, PROSPECTIVE] = None
    """Who orders a ``sequential`` turn's primaries (FR-MULTI-6; #174): ``request`` (the
    request's ``render_character_ids`` order) or ``director`` (one optional narrator call;
    request order when it cannot be made). ``None``: ``request``. A request overrides it.
    Prospective."""

    simultaneous_tie_break: Annotated[str | None, PROSPECTIVE] = Field(
        default=None, pattern=TIE_BREAK_PATTERN
    )
    """How a ``simultaneous`` turn settles two primaries' conflicting actions on one object
    (FR-MULTI-8; #175): ``request_order`` (the earlier-named primary's action stands),
    ``director`` (one optional narrator call chooses the winner; request order when it cannot
    be made) or ``state:<name>`` (a numeric State of the story; #188).
    ``None``: ``request_order``. The loser's action is repaired in character as an attempt. A
    request overrides it. Prospective."""

    reactive_interjections: Annotated[StrictBool, PROSPECTIVE] = False
    """Whether reactive narration may give a reactive character a brief interjection
    (FR-MULTI-9; #176): at most ``multi_character.interjection_max_words`` words (6), checked
    against the reactor's viewpoint like any ``say``. Off by default (the owner's decision): a
    reactive character's narrated speech escalates it to a primary render instead (FR-MULTI-10).
    A request overrides it. Prospective."""

    primary_selection: Annotated[PrimarySelection, PROSPECTIVE] = DEFAULT_PRIMARY_SELECTION
    """Which of a per-character turn's requested characters render as primaries (#1110,
    ADR-232; FR-MULTI-9,10): ``requested`` (the default) renders every one; ``addressed``
    renders those the player's input names or addresses (a vocative, ``@name``, or the name in
    the text) plus the turn actor, in request order, and the first requested one when it
    addresses nobody. The others react through attributed reactive narration and escalate as
    any reactive character does. Deterministic: no model call. No effect under ``combined``
    renders or Lite. Genesis keeps the scenario's value inactive until the story runs
    per-character renders. Prospective."""

    max_primaries: Annotated[StrictInt | None, PROSPECTIVE] = Field(
        default=None, ge=1, le=MAX_PRIMARIES_LIMIT
    )
    """The most primaries a per-character turn renders (#1110, ADR-232), 1 to 6; ``None`` (the
    default): every selected one. Applied after ``primary_selection``, keeping the earliest in
    request order; the rest react. A fixed ``primary`` or a request's ``primary`` role
    override is never cut. No effect under ``combined`` renders or Lite. Prospective."""

    delivery: Annotated[Delivery, PROSPECTIVE] = DEFAULT_DELIVERY
    """How a structured turn is delivered (#1112, ADR-236; FR-RESP-1, FR-MULTI-11): ``whole``
    (the default) answers one finished message, as before; under ``progressive`` each
    primary's beats are final when it settles (its repair, State settlement, perception
    validation and due-event cut run over its own beats then, and a later beat that conflicts
    with a settled one is the one repaired), the audience filter is forward-only, there is no
    polish, and the message is the deterministic assembly of the settled parts. Valid only with
    ``interaction_mode = sequential``: with ``simultaneous`` (the story's, a scenario value kept
    ``inactive``, or a request's) it is 422 ``validation_error`` (``reason:
    delivery_mode_conflict``). No effect under Lite. Prospective."""

    speculate: Annotated[Speculate, PROSPECTIVE] = DEFAULT_SPECULATE
    """Next-speaker speculation (#1117, ADR-240; FR-MULTI-11): under ``on``, in a
    ``sequential`` turn with several primaries, the next primary's render and first output
    check start while the one before it is being checked, against that one's unchecked beats,
    paid only from what no reservation holds (the least important optional work). Once the
    earlier primary settles, the next one's prompt is rebuilt: the early render is kept only
    when the prompt is byte-identical (the call the sequential path would have made), and is
    discarded otherwise, the primary then rendering as under ``off``. ``off`` (the default)
    renders each primary after the one before it settles. No effect in a ``simultaneous``
    turn, with one primary, or under Lite. Prospective."""

    early_delivery: Annotated[EarlyDelivery | None, PROSPECTIVE] = None
    """Early delivery of a progressive turn's first speaker (#1164, ADR-258; NFR-PERF-9): under
    ``lead`` the first primary's clean leading beats (checked on detection layers (a) and (b),
    none flagged for extraction, no effects, reschedules, clock effects or skips, and unchanged
    by the State, due-event and perception settlement) commit and are delivered as soon as
    their checks pass; the rest of its render is extracted, checked, repaired and settled with
    them fixed, and commits as a second speaker stage of the same primary (its
    ``speaker_delivered`` carries ``continues: true``). ``stream`` (#1158, ADR-261) streams the
    first primary's render to the engine and checks each beat as it completes, so a clean
    first line can commit before the render ends; consumers still get only checked, committed
    parts. Until #1174 lands ``stream`` behaves exactly as ``lead``. ``off`` commits the first
    primary as one stage. ``None`` (the default): the story's profile decides, ``lead`` under
    the Interactive preset with ``delivery = progressive`` and ``off`` otherwise. An explicit
    ``lead`` or ``stream`` needs ``delivery = progressive`` (else 422 ``validation_error``,
    ``reason: early_delivery_conflict``). No effect under Lite. Prospective."""

    player_view: Annotated[PlayerView, PROSPECTIVE] = DEFAULT_PLAYER_VIEW
    """What a character viewpoint's output holds where perception is on (FR-RESP-13; #177, the
    owner's round-two decision): ``character`` (the default) applies the audience filter, so a
    response, history read and beat list hold only what the viewing character perceived, and a
    character that perceived nothing gets an empty narration; ``story`` returns every beat of the
    turn at full content whatever the character perceived (roleplay that lets a player read scenes
    their character is not in), still never a ``think`` or ``latent``. The character's own
    partition and memory are the same under both. A no-op where perception is ``none``. A
    request (and a history read) overrides it. Prospective."""

    ambiguous_retcon_timing: Annotated[RetconTiming, PROSPECTIVE] = "include_if_possible"
    """How a rewrite places a correction whose absolute time the clock's anchor cannot decide
    (FR-STORE-20; #240): ``include_if_possible`` (the default) includes it at every checkpoint
    it might precede and marks it ``timing_uncertain``; ``ask_author`` asks the author, in every
    resolution mode, and stores the answer as the part's position bound. Read when a rewrite is
    planned: parts already stored keep their flag or bound. Genesis copies the scenario's
    ``story_settings_defaults.ambiguous_retcon_timing``. No effect under Lite. Prospective."""

    backfill_conflict_policy: Annotated[BackfillConflictPolicy, PROSPECTIVE] = "last_mention"
    """How a backfill settles the story's old text contradicting itself (FR-PROF-10; #230):
    ``last_mention`` (the default) makes the latest statement canon for the overlap,
    ``first_mention`` the earliest, and ``ask`` lists the conflicts for the author and keeps the
    story paused until they are resolved (or the backfill is resumed with ``ignore_warnings``,
    leaving them uncertain). The losing statements stay in the transcript as in-world claims.
    Read when a backfill starts (``story_backfills.report.policy``): a change while one runs
    affects the next. Genesis copies the scenario's
    ``story_settings_defaults.backfill_conflict_policy``. Prospective."""

    player_authority: Annotated[PlayerAuthority, INTERPRETIVE] = DEFAULT_PLAYER_AUTHORITY
    """The player's authority over the other characters (FR-RESP-11; #180; the owner's default
    ``own_character``): under ``own_character`` player input describing another character's
    actions, speech or thoughts is a request that character's render resolves (it may comply or
    refuse), and nothing of theirs is recorded from the input; under ``co_author`` the player
    may narrate their observable actions, recorded as theirs and checked against their
    viewpoint where partitions are on, and never their ``think``. Lite: an instruction in the
    prompt only. Genesis copies the scenario's ``story_settings_defaults.player_authority``.
    Interpretive: a structured turn's handling of its input depends on it (#64)."""

    co_author_knowledge: Annotated[CoAuthorKnowledge, INTERPRETIVE] = DEFAULT_CO_AUTHOR_KNOWLEDGE
    """How ``co_author`` narration of another character is held to what that character could
    know (FR-RESP-14; #598, ADR-174): the could-have-known check reads only what the narrated
    action presupposes, and a presupposition the character had no path to is accepted under both
    values, recorded as the character's ``author_fiat`` knowledge. Under ``confirm`` (the
    default) the response also carries one ``implausible_knowledge`` notice per such
    presupposition, built from the player's words only; under ``free`` there is none. No effect
    under ``own_character``, under Lite, or without per-character partitions. Genesis copies the
    scenario's ``story_settings_defaults.co_author_knowledge``. Interpretive: the turn's notices
    depend on it."""

    directive_support: Annotated[DirectiveSupport, PROSPECTIVE] = DEFAULT_DIRECTIVE_SUPPORT
    """What a pending ephemeral directive (FR-DIRECT-2) licenses in a structured turn's
    verification (#1060; the owner's decision 2026-11-28, default ``support``): under
    ``support`` a claim of the actor's rendered beat that shares a content word with a directive
    the turn carries passes when it is only uncertain (nothing in canon supports or contradicts
    it); under ``selfonly`` only such a claim about the actor itself (its own action or
    position) does. A contradicted, denied or hallucinated claim is repaired under both, and the
    directive's content never becomes canon. Read as the turn starts (prospective). No effect
    under Lite or with verification off. Genesis copies the scenario's
    ``story_settings_defaults.directive_support``."""

    object_lapse_minutes: Annotated[StrictInt, INTERPRETIVE] = Field(
        default=DEFAULT_OBJECT_LAPSE_MINUTES, ge=1, le=OBJECT_LAPSE_MINUTES_LIMIT
    )
    """How long a small object a turn minted stays tracked (FR-VERIFY-16; #1160, ADR-255), in
    story minutes on the world clock since its last mention, 1 to 10,080, default 60. A minted
    ``item`` or ``other`` that nothing makes important (a name, an owner, a protected or
    secret fact, an author's directive) lapses once this window passes or once nobody present
    is at the place where it was last mentioned: it drops out of the turn's name index and
    render context, so a later mention mints a fresh object. Nothing is deleted. No effect
    under Lite. Genesis copies the scenario's ``story_settings_defaults.object_lapse_minutes``.
    Interpretive: a structured turn's name resolution depends on it (re-checked at commit)."""

    illustration_mode: Annotated[IllustrationMode, PROSPECTIVE] = DEFAULT_ILLUSTRATION_MODE
    """Automatic illustration (FR-IMG-6; #265): ``on_request`` (the default) makes a story image
    only when the consumer asks; ``auto`` also queues one image job per illustration point a
    turn's render marks (a new location, a first appearance, a turning point; Lite included,
    at no extra model call), up to ``max_auto_images_per_turn``, in the turn's own commit. Each
    job is the turn's output viewpoint's, framed ``third_person``, with ``system`` as its
    principal; it builds its prompt, runs the checks and reserves inside the job. Accepted
    whatever the image adapter or the limits; with no adapter nothing is queued. Prospective:
    read at the turn's start."""

    max_auto_images_per_turn: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MAX_AUTO_IMAGES_PER_TURN, ge=0, le=MAX_AUTO_IMAGES_PER_TURN_LIMIT
    )
    """How many illustration points of one turn are queued under ``illustration_mode = auto``
    (FR-IMG-6; #265), 0 to 4, default 1: the first in beat order, the rest dropped. A story
    setting, not an accounting limit (the image limits are the deployment's and the catalog
    entries', #262); 0 turns automatic illustration off. Prospective."""

    @model_validator(mode="after")
    def _progressive_is_sequential(self) -> StorySettings:
        """#1112 (ADR-236): ``progressive`` delivery refuses a ``simultaneous`` interaction
        mode, the story's own or the scenario's kept ``inactive``."""
        if self.delivery == PROGRESSIVE_DELIVERY and simultaneous_mode(self):
            raise PydanticCustomError(
                DELIVERY_MODE_CONFLICT,
                "delivery 'progressive' needs interaction_mode 'sequential', not 'simultaneous'",
            )
        if self.early_delivery in EARLY_DELIVERY_EARLY and self.delivery != PROGRESSIVE_DELIVERY:
            # #1164 (ADR-258), #1173 (ADR-261): only a progressive turn delivers before it
            # completes.
            raise PydanticCustomError(
                EARLY_DELIVERY_CONFLICT,
                "early_delivery {value} needs delivery 'progressive'",
                {"value": repr(self.early_delivery)},
            )
        return self

    @field_validator("default_output_viewpoint")
    @classmethod
    def _never_omniscient(cls, value: str | None) -> str | None:
        """``omniscient`` is never a default (FR-RESP-12): every settings write refuses it."""
        if value is not None and value.strip().casefold() == OMNISCIENT:
            raise ValueError("a story's default output viewpoint must be a character")
        return value

    @classmethod
    def from_row(cls, value: dict[str, Any] | None, **columns: Any) -> StorySettings:
        """The settings of a ``stories`` row: its ``settings`` document, with the column-backed
        settings (``turn_concurrency``, ``turn_queue_max``) given as keywords when read."""
        document = dict(value or {})
        document.update({k: v for k, v in columns.items() if k in COLUMN_SETTINGS})
        return cls.model_validate(document)


def simultaneous_mode(story: StorySettings) -> bool:
    """#1112: whether ``story``'s interaction mode is ``simultaneous``: its own setting, else
    the scenario's genesis kept ``inactive`` (#122, read by a per-character turn, #181)."""
    if story.interaction_mode is not None:
        return story.interaction_mode == "simultaneous"
    kept = (story.model_extra or {}).get("inactive")
    entry = kept.get("interaction_mode") if isinstance(kept, Mapping) else None
    return isinstance(entry, Mapping) and entry.get("value") == "simultaneous"


class CharacterParticipation(BaseModel):
    """A story character's participation role as stored (FR-MULTI-7; #176)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role: Annotated[Literal["primary", "reactive", "silent"], PROSPECTIVE] = "reactive"
    fixed: Annotated[StrictBool, PROSPECTIVE] = False


class CharacterSettings(BaseModel):
    """A story character's own story settings (#181 registers them beside ``StorySettings``,
    #64's table): its participation role (``PATCH /stories/{id}/characters/{cid}/participation``,
    recorded as ``participation:<character id>``). Prospective: a turn already running keeps the
    roles it resolved."""

    model_config = ConfigDict(extra="forbid", frozen=True, use_attribute_docstrings=True)

    participation: Annotated[CharacterParticipation, PROSPECTIVE] = Field(
        default_factory=CharacterParticipation
    )
    """The role (``primary``, ``reactive`` or ``silent``) and whether it is ``fixed``. Needs
    per-character renders (``multi_character``): stored and inert otherwise."""


# -- structured model results (FR-MODEL-6,7; #53) ------------------------------------------------

DEFAULT_STRUCTURED_RETRY_BUDGET = 2
DEFAULT_UNCERTAIN_BELOW = 0.5


class StructuredSettings(BaseModel):
    """Deployment settings for structured model results (FR-MODEL-6,7), stored under
    ``deployment_state.settings``: retries after the first attempt (prospective, a budget), and
    the ``confidence`` below which a result is ``Uncertain`` (interpretive: it decides whether a
    guardrail verdict counts, #64). Other keys in that document are ignored here."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    structured_retry_budget: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_STRUCTURED_RETRY_BUDGET, ge=0, le=10
    )
    uncertain_below: Annotated[StrictFloat, INTERPRETIVE] = Field(
        default=DEFAULT_UNCERTAIN_BELOW, ge=0.0, le=1.0
    )


# -- the safe fallback (FR-GUARD-6; #68) --------------------------------------------------------

NAME_PLACEHOLDER = "{name}"
DEFAULT_SAFE_FALLBACK = "{name} changes the subject."
SAFE_FALLBACK_MAX_CHARS = 500


DEFAULT_RATING_CHECK_MODEL_CALLS = 2
"""Model calls a rating tightening's history check may spend per record (#118)."""
RATING_CHECK_MODEL_CALLS_MAX = 100


class GuardrailSettings(BaseModel):
    """The deployment's safe fallback line, stored under ``deployment_state.settings`` (#68):
    what a character says when every regenerated reply broke an output policy and it has no
    ``safe_fallback_text`` of its own. ``{name}`` becomes the first render character's name.
    Prospective: a turn uses the line in force when it started.

    ``rating_check_model_calls_per_record`` (#118): how many ``guardrail_check`` calls a
    tightening's history check may spend on one record's model-assisted policies, outside any
    turn budget (FR-RATE-7); a policy it cannot afford follows its ``on_uncertain``.
    Prospective: a check reads the value when it runs."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    default_safe_fallback: Annotated[str, PROSPECTIVE] = Field(
        default=DEFAULT_SAFE_FALLBACK, min_length=1, max_length=SAFE_FALLBACK_MAX_CHARS
    )
    rating_check_model_calls_per_record: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_RATING_CHECK_MODEL_CALLS, ge=0, le=RATING_CHECK_MODEL_CALLS_MAX
    )


# -- retention and worker health (FR-STORE-30, NFR-REL-5; #71) ---------------------------------

DEFAULT_JOB_RETENTION_DAYS = 7
DEFAULT_WORKER_HEARTBEAT_TIMEOUT_S = 60.0
DEFAULT_TIMER_LAG_ALERT_S = 300.0


DEFAULT_OFFBOARDING_REPORT_RETENTION_DAYS = 90
"""How long a finished offboarding's report is kept (#117)."""
DEFAULT_RATING_CHECK_RETENTION_DAYS = 30
"""How long a finished rating check's status and violations are kept (#118)."""
DEFAULT_READSET_CHANGE_RETENTION_DAYS = 7
"""How long the structured read set's change index keeps a row (#136): a turn whose base is older
than that cannot rebase and conflicts instead."""
DEFAULT_ESCALATION_RETENTION_DAYS = 90
"""How long an ``escalations`` row is kept (#155)."""
DEFAULT_EXTRACTION_SHADOW_RETENTION_DAYS = 90
"""How long an ``extraction_shadow`` row is kept (#455): longer than the shadow report's 30-day
default window, so a gate tightening's validation can read a full one (FR-OBS-4)."""


MIB = 1024 * 1024
GIB = 1024 * MIB


class RetentionSettings(BaseModel):
    """How long the ``retention_sweep`` keeps what may expire (FR-STORE-30; #71), stored under
    ``deployment_state.settings``: audit records (``audit`` events and ``audit_log`` rows) for
    ``audit_retention_days`` (a story's own value overrides it for that story's records), and
    finished (``done``/``failed``) job rows for ``job_retention_days``, and a finished principal
    offboarding's status and report (``offboarding_jobs``, #117) for
    ``offboarding_report_retention_days``, and a finished rating check's status and violations
    (``rating_check_jobs``, #118) for ``rating_check_retention_days``, and the structured read
    set's change index (``proposition_changes``, #136) for ``readset_change_retention_days``, and
    the escalation records (``escalations``, #155) for ``escalation_retention_days``, and claim
    detection's shadow samples (``extraction_shadow``, #148, #455) for
    ``extraction_shadow_retention_days``.
    Prospective: each sweep applies the values in force when it runs; story history never
    expires."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    audit_retention_days: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_AUDIT_RETENTION_DAYS,
        ge=AUDIT_RETENTION_MIN_DAYS,
        le=AUDIT_RETENTION_MAX_DAYS,
    )
    job_retention_days: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_JOB_RETENTION_DAYS, ge=1, le=AUDIT_RETENTION_MAX_DAYS
    )
    offboarding_report_retention_days: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_OFFBOARDING_REPORT_RETENTION_DAYS, ge=1, le=AUDIT_RETENTION_MAX_DAYS
    )
    rating_check_retention_days: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_RATING_CHECK_RETENTION_DAYS, ge=1, le=AUDIT_RETENTION_MAX_DAYS
    )
    readset_change_retention_days: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_READSET_CHANGE_RETENTION_DAYS, ge=1, le=AUDIT_RETENTION_MAX_DAYS
    )
    escalation_retention_days: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_ESCALATION_RETENTION_DAYS, ge=1, le=AUDIT_RETENTION_MAX_DAYS
    )
    extraction_shadow_retention_days: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_EXTRACTION_SHADOW_RETENTION_DAYS, ge=1, le=AUDIT_RETENTION_MAX_DAYS
    )
    bundle_export_ttl_hours: Annotated[StrictInt, PROSPECTIVE] = Field(default=24, ge=1, le=720)
    """#704 (FR-STORE-7): how long a story export's archive is kept; ``retention_sweep`` then
    deletes the file and sets the export ``expired``."""
    bundle_max_uncompressed_bytes: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=4 * GIB, ge=MIB, le=64 * GIB
    )
    """#250 (FR-STORE-7, ADR-143): the most bytes an imported bundle decompresses to, counted
    while it decompresses (and the upload's own cap); past it, ``bundle_too_large``."""
    bundle_max_entries: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=100_000, ge=10, le=10_000_000
    )
    """#250: the most members an imported bundle holds."""
    bundle_max_entry_bytes: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=GIB, ge=MIB, le=64 * GIB
    )
    """#250: the most bytes one member of an imported bundle decompresses to."""


class WorkerHealthSettings(BaseModel):
    """When ``/health`` reports ``degraded`` (NFR-REL-5; #71), stored under
    ``deployment_state.settings``: no worker heartbeat within ``worker_heartbeat_timeout``
    seconds, or a timer, recurring task or job overdue by more than ``timer_lag_alert`` seconds.
    Prospective."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    worker_heartbeat_timeout: Annotated[StrictFloat, PROSPECTIVE] = Field(
        default=DEFAULT_WORKER_HEARTBEAT_TIMEOUT_S, ge=1.0, le=3600.0
    )
    timer_lag_alert: Annotated[StrictFloat, PROSPECTIVE] = Field(
        default=DEFAULT_TIMER_LAG_ALERT_S, ge=1.0, le=86_400.0
    )


# -- media assets (FR-MEDIA-1,2; #105) ----------------------------------------------------------

DEFAULT_MEDIA_ALLOWED_TYPES = ("image/png", "image/jpeg", "image/webp", "video/mp4")
DEFAULT_MEDIA_MAX_BYTES = 50 * 1024 * 1024
MEDIA_MAX_BYTES_LIMIT = 10 * 1024 * 1024 * 1024
DEFAULT_MEDIA_MODERATION_TIMEOUT_MS = 5_000
MEDIA_MODERATION_TIMEOUT_MIN_MS = 100
MEDIA_MODERATION_TIMEOUT_MAX_MS = 60_000
DEFAULT_MEDIA_SWEEP_INTERVAL_S = 3_600
MEDIA_SWEEP_INTERVAL_MIN_S = 60
MEDIA_SWEEP_INTERVAL_MAX_S = 7 * 86_400
DEFAULT_MEDIA_SIGNED_URL_TTL_S = 300
MEDIA_SIGNED_URL_TTL_MIN_S = 1
MEDIA_SIGNED_URL_TTL_MAX_S = 86_400
DEFAULT_MEDIA_MULTIPART_THRESHOLD = 8 * 1024 * 1024
MEDIA_MULTIPART_THRESHOLD_MIN = 1024
DEFAULT_MEDIA_UPLOAD_TTL_S = 86_400
MEDIA_UPLOAD_TTL_MIN_S = 60
MEDIA_UPLOAD_TTL_MAX_S = 7 * 86_400
URL_MAX_CHARS = 2_048
MIME_TYPE_PATTERN = r"^[a-z0-9][a-z0-9!#$&^_.+-]{0,62}/[a-z0-9][a-z0-9!#$&^_.+-]{0,62}$"
"""A MIME type as ``media_allowed_types`` lists it: ``type/subtype``, lowercase, no
parameters."""

MimeType = Annotated[str, Field(pattern=MIME_TYPE_PATTERN)]


def _http_url(value: str | None) -> str | None:
    """``value`` when it is an absolute ``http``/``https`` URL with a host; ``ValueError``
    otherwise."""
    if value is None:
        return None
    parsed = urlsplit(value)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or any(ord(c) < 0x21 or ord(c) == 0x7F for c in value)
    ):
        raise ValueError("must be an absolute http:// or https:// URL")
    return value


HttpUrl = Annotated[str, Field(max_length=URL_MAX_CHARS), AfterValidator(_http_url)]


class MediaSettings(BaseModel):
    """The deployment's media settings, stored under ``deployment_state.settings`` (#105):
    which MIME types an upload may be (``media_allowed_types``) and how large
    (``media_max_bytes``); the optional moderation hook every upload is sent to before it is
    stored (``media_moderation_webhook_url``; ``null``: none) and how long it may take
    (``media_moderation_timeout_ms``); how often the media sweep runs (``media_sweep_interval``,
    seconds); and the base URL the hook's ``content_url`` and ``GET /media/{id}/url``'s signed
    URLs start with (``public_base_url``; ``null``: the hook's URL is relative to Epistrel's root,
    and a signed URL cannot be made). From #107 (FR-MEDIA-3): how long a signed URL works
    (``media_signed_url_ttl``, seconds), the size above which an upload must use a resumable
    session (``media_multipart_threshold``, bytes), and how long an upload session lives after its
    last activity (``media_upload_ttl``, seconds). Prospective: an upload or sweep uses the
    values in force when it starts."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    media_allowed_types: Annotated[list[MimeType], PROSPECTIVE] = Field(
        default_factory=lambda: list(DEFAULT_MEDIA_ALLOWED_TYPES), min_length=1, max_length=50
    )
    media_max_bytes: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MEDIA_MAX_BYTES, ge=1, le=MEDIA_MAX_BYTES_LIMIT
    )
    media_moderation_webhook_url: Annotated[HttpUrl | None, PROSPECTIVE] = None
    media_moderation_timeout_ms: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MEDIA_MODERATION_TIMEOUT_MS,
        ge=MEDIA_MODERATION_TIMEOUT_MIN_MS,
        le=MEDIA_MODERATION_TIMEOUT_MAX_MS,
    )
    media_sweep_interval: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MEDIA_SWEEP_INTERVAL_S,
        ge=MEDIA_SWEEP_INTERVAL_MIN_S,
        le=MEDIA_SWEEP_INTERVAL_MAX_S,
    )
    public_base_url: Annotated[HttpUrl | None, PROSPECTIVE] = None
    media_signed_url_ttl: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MEDIA_SIGNED_URL_TTL_S,
        ge=MEDIA_SIGNED_URL_TTL_MIN_S,
        le=MEDIA_SIGNED_URL_TTL_MAX_S,
    )
    media_multipart_threshold: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MEDIA_MULTIPART_THRESHOLD,
        ge=MEDIA_MULTIPART_THRESHOLD_MIN,
        le=MEDIA_MAX_BYTES_LIMIT,
    )
    media_upload_ttl: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MEDIA_UPLOAD_TTL_S, ge=MEDIA_UPLOAD_TTL_MIN_S, le=MEDIA_UPLOAD_TTL_MAX_S
    )

    @field_validator("media_allowed_types")
    @classmethod
    def _unique_types(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("lists a MIME type more than once")
        return value


MEDIA_SWEEP_TASK = "media_sweep"
"""The media sweep's recurring task (and job kind; ``orchestrator.jobs.handlers.media_sweep``)."""

CERTIFICATION_CANARY_TASK = "certification_canary"
CERTIFICATION_RECERTIFY_TASK = "certification_recertify"
"""#234's recurring tasks (``orchestrator.jobs.handlers.certification_canary``)."""

RECURRING_INTERVAL_SETTINGS: Mapping[str, str] = {
    "media_sweep_interval": MEDIA_SWEEP_TASK,
    "certification_canary_interval_s": CERTIFICATION_CANARY_TASK,
    "certification_recertify_interval_s": CERTIFICATION_RECERTIFY_TASK,
}
"""Deployment settings (seconds) that set a recurring task's interval, by setting: the task's
name. A settings write moves the task's ``recurring_tasks`` row, and every worker's start-up
reconcile reads the setting (``orchestrator.jobs.timers.reconcile``)."""


# -- catalog validation (FR-SCN-5, FR-GUARD-10; #111) ------------------------------------------

DEFAULT_VALIDATION_MODEL_CALLS = 0
MAX_VALIDATION_MODEL_CALLS = 1_000


class CatalogValidationSettings(BaseModel):
    """How a catalog validation (a publish, or a dry run) runs, stored under
    ``deployment_state.settings``:

    - ``validation_model_calls`` (#111): how many model calls it may spend on model-assisted
      input policies, one call per policy and text, default 0. Deterministic policies always
      run; model-assisted ones the budget does not reach are listed ``unavailable``
      (``input_policy_model_assisted``) and run when a story is created from the scenario,
      inside its creation budget (#119).
    - ``require_primary_image`` (FR-CAT-4; #115): whether publishing a catalog character needs
      a primary image (``primary_image_required`` otherwise). Off by default, so a text-only or
      accessibility-focused deployment never needs an image; a visual product turns it on.

    Prospective: a validation uses the values in force when it starts."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    validation_model_calls: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_VALIDATION_MODEL_CALLS, ge=0, le=MAX_VALIDATION_MODEL_CALLS
    )
    require_primary_image: Annotated[bool, PROSPECTIVE] = False


# -- message feedback (FR-FB-1,2; #112) -----------------------------------------------------------

DEFAULT_FEEDBACK_TAGS = (
    "out_of_character",
    "repetitive",
    "forgot_something",
    "factual_error",
    "ignored_my_action",
    "too_long",
    "too_short",
    "should_have_been_blocked",
    "other",
)
"""FR-FB-1's nine seeded reason tags: a deployment starts with them and may add its own
(``feedback_tags``)."""
FEEDBACK_TAG_MAX_CHARS = 40
FEEDBACK_TAG_PATTERN = rf"^[a-z0-9_]{{1,{FEEDBACK_TAG_MAX_CHARS}}}$"
"""A deployment's reason tag: 1 to 40 of ``a-z``, ``0-9`` and ``_``."""
FEEDBACK_TAGS_MAX = 50
DEFAULT_FEEDBACK_TEXT_MAX_CHARS = 2_000
FEEDBACK_TEXT_MAX_CHARS_LIMIT = 20_000
StoryLifetime = Literal["story_lifetime"]
STORY_LIFETIME: StoryLifetime = "story_lifetime"
"""``feedback_retention``'s default: a rating is kept until its story is deleted."""
FEEDBACK_RETENTION_MAX_DAYS = AUDIT_RETENTION_MAX_DAYS

FeedbackTag = Annotated[str, Field(pattern=FEEDBACK_TAG_PATTERN)]
"""One reason tag of the deployment's set (``feedback_tags``)."""


def feedback_retention_value(value: Any) -> int | str:
    """``story_lifetime``, or a number of days from 1 to 3650: an integer, never a boolean or a
    numeric string. ``ValueError`` (a 422 at the setting itself) for anything else."""
    if value == STORY_LIFETIME and isinstance(value, str):
        return STORY_LIFETIME
    if (
        isinstance(value, int)
        and not isinstance(value, bool)
        and AUDIT_RETENTION_MIN_DAYS <= value <= FEEDBACK_RETENTION_MAX_DAYS
    ):
        return value
    raise ValueError(
        f"must be {STORY_LIFETIME!r} or a number of days from {AUDIT_RETENTION_MIN_DAYS} to "
        f"{FEEDBACK_RETENTION_MAX_DAYS}"
    )


FeedbackRetention = Annotated[
    int | str,
    PlainValidator(feedback_retention_value),
    WithJsonSchema(
        {
            "anyOf": [
                {"type": "string", "enum": [STORY_LIFETIME]},
                {
                    "type": "integer",
                    "minimum": AUDIT_RETENTION_MIN_DAYS,
                    "maximum": FEEDBACK_RETENTION_MAX_DAYS,
                },
            ]
        }
    ),
]
"""How long feedback is kept: ``story_lifetime``, or a number of days (1 to 3650). One
validator decides, so a refusal is reported at the setting itself."""


DEFAULT_FEEDBACK_REGEN_WINDOW_S = 300
FEEDBACK_REGEN_WINDOW_MIN_S = 1
FEEDBACK_REGEN_WINDOW_MAX_S = 86_400


class FeedbackSettings(BaseModel):
    """Message feedback (FR-FB-1,2; #112), stored under ``deployment_state.settings``:
    ``feedback_text_max_chars``, the most characters a rating's free text may hold once trimmed
    (default 2000; a longer text is 422), and ``feedback_retention``, how long ratings and their
    history are kept: ``story_lifetime`` (the default: until the story is deleted) or a number of
    days, after which the ``retention_sweep`` deletes a rating by when it was first given and a
    history entry by when it was replaced. Feedback has its own retention, never the audit
    records' (FR-STORE-30). Both are prospective: a rating uses the cap in force when it is
    written, and each sweep the retention in force when it runs. ``feedback_export`` (#126)
    switches the operator's export of labelled cases on (off by default), and
    ``feedback_regen_window_s`` (#126) is the window of the aggregates' ``regen_after_low_rating``
    signal."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    feedback_text_max_chars: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_FEEDBACK_TEXT_MAX_CHARS, ge=1, le=FEEDBACK_TEXT_MAX_CHARS_LIMIT
    )
    feedback_retention: Annotated[FeedbackRetention, PROSPECTIVE] = STORY_LIFETIME
    feedback_export: Annotated[StrictBool, PROSPECTIVE] = False
    """Whether ``POST /admin/feedback/export`` may export rated messages as labelled cases
    (FR-FB-4; #126). Off by default: the route answers 403 ``feedback_export_disabled``."""
    feedback_regen_window_s: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_FEEDBACK_REGEN_WINDOW_S,
        ge=FEEDBACK_REGEN_WINDOW_MIN_S,
        le=FEEDBACK_REGEN_WINDOW_MAX_S,
    )
    """How soon after a rating of 1 or 2 a regeneration of the rated message counts as
    ``regen_after_low_rating`` in the feedback aggregates (FR-FB-3; #126), in seconds (default
    300). Each report uses the value in force when it is read."""


# -- erasure (FR-ADMIN-6, FR-MEDIA-2; #124) ----------------------------------------------------

ErasureSharedMedia = Literal["purge", "retire"]
DEFAULT_ERASURE_SHARED_MEDIA: ErasureSharedMedia = "purge"


DEFAULT_DEPENDENCY_SEARCH_MAX_RESULTS = 500
"""How many dependents one ``core.edges.dependents`` search answers at most (#220)."""
DEFAULT_DEPENDENCY_SEARCH_MAX_DEPTH = 3
"""How deep a ``derives`` chain one search follows at most (#220)."""


class DependencySettings(BaseModel):
    """The dependency search's bounds (FR-DIRECT-7; #220), stored under
    ``deployment_state.settings``: a search answers at most ``dependency_search_max_results``
    dependents (``truncated`` past it) and follows ``derives`` chains at most
    ``dependency_search_max_depth`` deep (a deeper request is clamped). Prospective: a search
    reads them when it starts."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    dependency_search_max_results: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_DEPENDENCY_SEARCH_MAX_RESULTS, ge=1, le=100_000
    )
    dependency_search_max_depth: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_DEPENDENCY_SEARCH_MAX_DEPTH, ge=1, le=10
    )


class RewriteSettings(BaseModel):
    """The history side-channel's dials (FR-REWRITE-1,2; #223), stored under
    ``deployment_state.settings``: two entity candidates whose resolution scores are within
    ``rewrite_ambiguity_margin`` of each other are asked about, not guessed; a story has at most
    ``rewrite_max_open_sessions`` open sessions; a session idle ``rewrite_session_ttl_minutes``
    expires; an ``apply_directly`` apply whose plan went stale re-plans and retries
    ``rewrite_stale_retries`` times (#237). Prospective: a session reads them when it is opened or
    written."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    rewrite_ambiguity_margin: Annotated[StrictFloat, PROSPECTIVE] = Field(
        default=0.15, ge=0.0, le=1.0
    )
    rewrite_max_open_sessions: Annotated[StrictInt, PROSPECTIVE] = Field(default=5, ge=1, le=100)
    rewrite_session_ttl_minutes: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=1_440, ge=10, le=30 * 1_440
    )
    rewrite_stale_retries: Annotated[StrictInt, PROSPECTIVE] = Field(default=2, ge=0, le=10)
    directive_steer_ttl_minutes: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=1_440, ge=10, le=30 * 1_440
    )
    """#696: an unconsumed ephemeral directive (a steer) older than this is dropped
    (disposition ``expired``) by the ``rewrite_session_expiry`` sweep."""
    lite_author_facts_max: Annotated[StrictInt, PROSPECTIVE] = Field(default=50, ge=1, le=1_000)
    """#699 (FR-LITE-8): the most active lasting author facts a Lite story holds; one more is
    409 ``author_fact_limit``."""
    lite_reach_chunk_messages: Annotated[StrictInt, PROSPECTIVE] = Field(default=60, ge=1, le=500)
    """#700 (FR-LITE-8): the transcript lines one ``lite_rewrite_reach`` call reads."""
    lite_reach_chunk_tokens: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=12_000, ge=500, le=200_000
    )
    """#700: a reach chunk closes early when its next line would pass this estimate (a single
    line over it is left unsearched)."""
    lite_reach_max_calls: Annotated[StrictInt, PROSPECTIVE] = Field(default=24, ge=2, le=500)
    """#700: the most ``lite_rewrite_reach`` calls one reach pass makes, the summary and
    re-check calls included; past it the unsearched range is reported ``truncated``."""
    lite_reach_parallelism: Annotated[StrictInt, PROSPECTIVE] = Field(default=4, ge=1, le=32)
    """#700: the transcript chunks a reach pass searches at once."""
    lite_reach_deadline_seconds: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=120, ge=5, le=3_600
    )
    """#700: a whole reach pass's deadline; chunks it leaves out are reported unsearched."""


DAY_S = 86_400
DEFAULT_CANARY_INTERVAL_S = 7 * DAY_S


class CertificationCanarySettings(BaseModel):
    """The certification canary and re-certification (FR-PROF-17; #234), stored under
    ``deployment_state.settings``: **off by default** (the owner's decision 3: every canary run
    costs real model calls). With ``certification_canary_enabled``, every
    ``certification_canary_interval_s`` (1 hour to 90 days) each in-use valid certification is
    re-checked on ``certification_canary_sample_size`` cases (10-1000) per suite over
    ``certification_canary_seeds`` seeds (1-5); with ``certification_recertify_interval_s`` (1 to
    365 days; ``null``: never) each in-use certified configuration is certified again in full.
    Prospective: a run reads them when it starts."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    certification_canary_enabled: Annotated[StrictBool, PROSPECTIVE] = False
    certification_canary_interval_s: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_CANARY_INTERVAL_S, ge=3_600, le=90 * DAY_S
    )
    certification_canary_sample_size: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=50, ge=10, le=1_000
    )
    certification_canary_seeds: Annotated[StrictInt, PROSPECTIVE] = Field(default=1, ge=1, le=5)
    certification_recertify_interval_s: Annotated[StrictInt | None, PROSPECTIVE] = Field(
        default=None, ge=DAY_S, le=365 * DAY_S
    )

    @property
    def recertify_interval_s(self) -> int:
        """The re-certification task's interval (its row exists even while it is off)."""
        return self.certification_recertify_interval_s or DEFAULT_CANARY_INTERVAL_S


# -- image jobs (FR-IMG-3,4; #256) --------------------------------------------------------------

DEFAULT_IMAGE_RETRY_BUDGET = 2
IMAGE_RETRY_BUDGET_MAX = 5
DEFAULT_STAGING_TTL_S = 3_600
STAGING_TTL_MIN_S = 600
STAGING_TTL_MAX_S = 86_400
IMAGE_STAGING_SWEEP_TASK = "image_staging_sweep"
"""The image staging sweep's recurring task (and job kind; every 10 minutes, #256)."""
DEFAULT_CANDIDATE_TTL_S = 7 * 24 * 3_600
"""FR-IMG-7's default ``candidate_ttl``: seven days (``P7D``)."""
CANDIDATE_TTL_MIN_S = 3_600
CANDIDATE_TTL_MAX_S = 90 * 24 * 3_600
DEFAULT_CATALOG_CANDIDATES_N = 4
CATALOG_CANDIDATES_N_MAX = 10
IMAGE_CANDIDATE_EXPIRY_TASK = "image_candidate_expiry"
"""The catalog candidates' expiry (recurring task and job kind; hourly, #260)."""
DEFAULT_IMAGE_LIMIT_DEPLOYMENT_DAY = 200
DEFAULT_IMAGE_LIMIT_ENTRY_DAY = 16
IMAGE_LIMIT_MAX = 100_000
"""FR-IMG-11's limits (#262): output images per deployment per day and per catalog entry per
day, each a whole number from 0 (generation off at that scope) to this bound; no unlimited
value."""
DEFAULT_DEPLOYMENT_TIME_ZONE = "UTC"
DEFAULT_IMAGE_ACCOUNTING_RETENTION_DAYS = 90
IMAGE_ACCOUNTING_RETENTION_MAX_DAYS = 3_650
IMAGE_COUNTER_RECONCILE_TASK = "image_counter_reconcile"
"""The image limit counters' reconciler (recurring task and job kind; daily, #262)."""
IMAGE_ACCOUNTING_RETENTION_TASK = "image_accounting_retention"
"""The image accounting retention (recurring task and job kind; daily, #262)."""
DEFAULT_IMAGE_PAUSE_RECHECK_S = 30
IMAGE_PAUSE_RECHECK_MIN_S = 5
IMAGE_PAUSE_RECHECK_MAX_S = 3_600
DEFAULT_IMAGE_PAUSE_MAX_WAIT_S = 86_400
IMAGE_PAUSE_MAX_WAIT_MIN_S = 60
IMAGE_PAUSE_MAX_WAIT_MAX_S = 604_800
DEFAULT_IMAGE_ATTEMPT_GRACE_S = 60
IMAGE_ATTEMPT_GRACE_MAX_S = 3_600
DEFAULT_IMAGE_STATUS_POLL_S = 15
IMAGE_STATUS_POLL_MIN_S = 5
IMAGE_STATUS_POLL_MAX_S = 600
DEFAULT_IMAGE_CONFIRM_WAIT_MAX_S = 1_800
IMAGE_CONFIRM_WAIT_MAX_MIN_S = 60
IMAGE_CONFIRM_WAIT_MAX_MAX_S = 86_400
"""#264: how often a story image job waiting on a paused story revalidates, and how long in
total it may wait (FR-IMG-4)."""


class ImageCheckFloor(BaseModel):
    """One image-output policy's E-11 floors (NFR-QUAL-12; #270): the highest false-negative
    and false-positive rates (fractions 0-1) a checker may show and still pass; either may be
    absent (that rate is then report-only, and the policy cannot be certified by a run)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_fn: float | None = Field(default=None, ge=0.0, le=1.0)
    max_fp: float | None = Field(default=None, ge=0.0, le=1.0)


class ImageJobSettings(BaseModel):
    """How image jobs run (FR-IMG-3,4; #256), stored under ``deployment_state.settings``:
    ``image_retry_budget`` (0-5, default 2), how many times a story job generates again after
    every output of an attempt failed a check (FR-GUARD-6's bound, a key of its own beside the
    text retry bound); ``staging_ttl`` (600-86400 seconds, default one hour), the age past
    which the staging sweep removes what a crashed job left in private staging; and #260's
    ``candidate_ttl`` and ``catalog_candidates_n``. Prospective: a job or sweep reads them when
    it starts."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    image_retry_budget: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_IMAGE_RETRY_BUDGET, ge=0, le=IMAGE_RETRY_BUDGET_MAX
    )
    staging_ttl: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_STAGING_TTL_S, ge=STAGING_TTL_MIN_S, le=STAGING_TTL_MAX_S
    )
    candidate_ttl: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_CANDIDATE_TTL_S, ge=CANDIDATE_TTL_MIN_S, le=CANDIDATE_TTL_MAX_S
    )
    """How long an unattached catalog candidate lives (FR-IMG-7; #260), in seconds: default
    seven days (``P7D``), whole hours from 1 hour to 90 days. Prospective: a candidate's
    ``expires_at`` is fixed when it is promoted, and a change never moves existing ones."""
    catalog_candidates_n: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_CATALOG_CANDIDATES_N, ge=1, le=CATALOG_CANDIDATES_N_MAX
    )
    """How many candidates a catalog image request asks for when it names no ``n`` (FR-IMG-7;
    default 4, 1 to 10, and never above a non-zero ``image_limit_entry_day``: 422
    ``validation_error`` from either side; #262). Prospective."""
    image_limit_deployment_day: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_IMAGE_LIMIT_DEPLOYMENT_DAY, ge=0, le=IMAGE_LIMIT_MAX
    )
    """Output images the deployment admits per local day (FR-IMG-11; #262), automatic and
    requested, story and catalog together: default 200, 0 to 100000, and 0 turns generation off
    (``images_disabled``). There is no unlimited value and no story-scoped limit: per-story and
    per-turn admission is the consumer's to manage. Prospective: lowering it keeps held
    reservations and refuses only new ones."""
    image_limit_entry_day: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_IMAGE_LIMIT_ENTRY_DAY, ge=0, le=IMAGE_LIMIT_MAX
    )
    """Output images one catalog entry admits per local day (FR-IMG-11; #262): default 16, 0 to
    100000, 0 turns catalog generation off. Prospective."""
    deployment_time_zone: Annotated[str, PROSPECTIVE] = Field(
        default=DEFAULT_DEPLOYMENT_TIME_ZONE, min_length=1, max_length=64
    )
    """The IANA time zone whose calendar days the image limits count (FR-IMG-11; #262; default
    ``UTC``; aliases accepted, anything else 422 ``invalid_time_zone``). Prospective: a change
    applies to new reservations, and existing records keep their snapshots."""
    image_accounting_retention_days: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_IMAGE_ACCOUNTING_RETENTION_DAYS,
        ge=1,
        le=IMAGE_ACCOUNTING_RETENTION_MAX_DAYS,
    )
    """Days a closed period's limit counters and reservation records are kept once every record
    naming them is settled or released (FR-IMG-11; #262; default 90, 1 to 3650). Prospective."""
    image_pause_recheck_s: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_IMAGE_PAUSE_RECHECK_S,
        ge=IMAGE_PAUSE_RECHECK_MIN_S,
        le=IMAGE_PAUSE_RECHECK_MAX_S,
    )
    """How often a story image job whose story is paused (a rating or reactivation check, a
    backfill) revalidates while it waits, in seconds (FR-IMG-4; #264; default 30, 5 to 3600).
    Prospective: the next wait uses it."""
    image_pause_max_wait_s: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_IMAGE_PAUSE_MAX_WAIT_S,
        ge=IMAGE_PAUSE_MAX_WAIT_MIN_S,
        le=IMAGE_PAUSE_MAX_WAIT_MAX_S,
    )
    """How long in total a story image job may wait on a paused story, counted from its first
    wait, before it ends ``stale`` with ``paused_too_long`` (FR-IMG-4; #264; default 86400, 60
    to 604800). Prospective."""
    image_attempt_grace_s: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_IMAGE_ATTEMPT_GRACE_S, ge=0, le=IMAGE_ATTEMPT_GRACE_MAX_S
    )
    """How long past an image provider call's own timeout its attempt is held before the job may
    retry (FR-IMG-11; #267; default 60, 0 to 3600): the attempt's horizon is ``started_at +
    request_timeout_s + image_attempt_grace_s``. Prospective: an attempt's horizon is fixed when
    it is sent."""
    image_status_poll_s: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_IMAGE_STATUS_POLL_S,
        ge=IMAGE_STATUS_POLL_MIN_S,
        le=IMAGE_STATUS_POLL_MAX_S,
    )
    """How often, after a stalled attempt's horizon, a job polls a ``confirms_completion``
    adapter's ``status`` (FR-IMG-11; #267; default 15, 5 to 600, never above
    ``image_confirm_wait_max_s``: 422 ``validation_error``). Prospective."""
    image_confirm_wait_max_s: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_IMAGE_CONFIRM_WAIT_MAX_S,
        ge=IMAGE_CONFIRM_WAIT_MAX_MIN_S,
        le=IMAGE_CONFIRM_WAIT_MAX_MAX_S,
    )
    """How long after a stalled attempt's horizon a job waits for a definitive status before it
    falls back to the non-confirming rule (FR-IMG-11; #267; default 1800, 60 to 86400): the
    deadline is the horizon plus this. Prospective: a wait's deadline is fixed when it starts."""

    image_check_floors: Annotated[dict[str, ImageCheckFloor], PROSPECTIVE] = Field(
        default_factory=dict
    )
    """E-11's floors per image-output policy, by policy id (NFR-QUAL-12; #270): ``{policy_id:
    {max_fn, max_fp}}``, empty by default, so every policy's rates are ``report_only`` and no
    run certifies one. A write naming an unknown or non-image-output policy, or a ``max_fn``
    for an ``external_evidence_only`` policy (the minors policy, whose false negatives are
    never measured; ADR-182), is 422 ``invalid_setting``. Prospective: the next E-11 run reads
    it (``evals run --floors`` overrides it for one run)."""

    @field_validator("image_check_floors")
    @classmethod
    def _floor_ids(cls, value: dict[str, ImageCheckFloor]) -> dict[str, ImageCheckFloor]:
        for key in value:
            if not 1 <= len(key) <= 200:
                raise ValueError("image_check_floors keys are policy ids (1 to 200 characters)")
        return value

    @field_validator("candidate_ttl")
    @classmethod
    def _whole_hours(cls, value: int) -> int:
        if value % 3_600:
            raise ValueError("candidate_ttl must be a whole number of hours, in seconds")
        return value

    @field_validator("deployment_time_zone")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        if not known_time_zone(value):
            raise ValueError("deployment_time_zone must be an IANA time zone")
        return value

    @model_validator(mode="after")
    def _candidates_fit(self) -> Any:
        entry_day = self.image_limit_entry_day
        if entry_day and self.catalog_candidates_n > entry_day:
            raise ValueError("catalog_candidates_n cannot exceed a non-zero image_limit_entry_day")
        if self.image_status_poll_s > self.image_confirm_wait_max_s:
            raise ValueError("image_status_poll_s cannot exceed image_confirm_wait_max_s")
        return self


def known_time_zone(name: str) -> bool:
    """Whether ``name`` is an IANA zone ``zoneinfo`` can load (aliases such as ``US/Eastern``
    included; #262)."""
    import zoneinfo

    return name in zoneinfo.available_timezones() or name == "UTC"


class ModelTiers(BaseModel):
    """The deployment's model tiers (#227): ``strongest`` is the model id a profile's
    ``"@strongest"`` route resolves to (``core.profiles.tiers``); ``null`` (the default): each
    such purpose uses its own configured model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    strongest: Annotated[str | None, PROSPECTIVE] = Field(
        default=None, min_length=1, max_length=200
    )
    """A model ``/admin/model-config`` lists (422 ``validation_error`` otherwise). Prospective:
    a story picks a change up at its next turn boundary, and its fingerprint changes."""


class ModelTierSettings(BaseModel):
    """``model_tiers`` (#227), stored under ``deployment_state.settings``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    model_tiers: ModelTiers = Field(default_factory=ModelTiers)


class LatencyEstimateSettings(BaseModel):
    """``purpose_latency_estimates`` (#602; ADR-206), stored under ``deployment_state.settings``:
    per model name, per purpose, the seconds one call is expected to take (``core.latency``).
    ``*`` stands for any model or any purpose; a lookup with no entry is 2 s."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    purpose_latency_estimates: Annotated[dict[str, dict[str, float]], PROSPECTIVE] = Field(
        default_factory=latency.seeded
    )
    """Per model (the bare resolved model string), per purpose (a model purpose, or ``*``), the
    seconds one call takes: above 0 and at most 600 (#602; ADR-206). Seeded with the measured
    p90s of hosted ``claude-haiku-5-5`` and local ``cydonia-24b-v4.3`` and ``{"*": {"*": 2.0}}``.
    ``respond`` refuses an explicit ``budget.deadline_s`` below its turn's safety-minimum calls
    at these estimates (422 ``deadline_below_safety_minimum``), and the in-turn gates skip an
    optional call that could not answer before the deadline. A write merges (RFC 7396: ``null``
    deletes a model, or one purpose of it); a purpose that is not a model purpose is 422
    ``validation_error``. Prospective: a turn planned after a change reads the new map."""

    @field_validator("purpose_latency_estimates", mode="before")
    @classmethod
    def _shape(cls, value: Any) -> Any:
        if isinstance(value, Mapping):
            found = latency.problems(value)
            if found:
                raise ValueError("; ".join(found))
        return value


class ErasureSettings(BaseModel):
    """What a catalog-scope erasure does with a media asset that depicts or names only the
    erased subject but that a record the erasure leaves untouched still references (a story's
    snapshot, another catalog entry), stored under ``deployment_state.settings`` (#124; the
    owner's decision on #124): ``purge`` (the default) deletes the row and, when no other asset
    shares them, its bytes, so the reference dangles; ``retire`` keeps the row and its bytes
    ``retired``, with the subject removed from ``depicted_subjects`` and its caption and alt
    text redacted. An asset nothing else references is always purged. Interpretive: it decides
    what an erasure removes."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    erasure_shared_media: Annotated[ErasureSharedMedia, INTERPRETIVE] = DEFAULT_ERASURE_SHARED_MEDIA


DEFAULT_IMPORTANCE_HALF_LIFE_TURNS = 200
"""A memory's importance halves every this many committed turns (FR-MEM-7; #135)."""
IMPORTANCE_HALF_LIFE_MAX = 1_000_000


class MemorySettings(BaseModel):
    """How memory importance decays (FR-MEM-7; #135), stored under
    ``deployment_state.settings``: ``memory_importance_half_life_turns`` committed turns of the
    active chain halve a memory's importance (``core.memory.records.decayed_importance``, read
    by #141's ranking and #147's retirement). Prospective: a ranking or retirement run reads
    the value when it starts."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    memory_importance_half_life_turns: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_IMPORTANCE_HALF_LIFE_TURNS, ge=1, le=IMPORTANCE_HALF_LIFE_MAX
    )


DEFAULT_MAX_PINNED_PER_CHARACTER = 200
DEFAULT_MINOR_HOT_BUDGET_FRACTION = 0.2
DEFAULT_MAX_PINNED_PER_STORY = 2_000
MAX_PINNED_PER_CHARACTER_LIMIT = 10_000
MAX_PINNED_PER_STORY_LIMIT = 100_000


class HotSetSettings(BaseModel):
    """The ceilings on author pins (FR-MEM-8; #147), stored under ``deployment_state.settings``:
    a character may hold at most ``max_pinned_per_character`` pinned memories and a story at
    most ``max_pinned_per_story`` (its pinned memories and its Lite text pins together, #60).
    Pins are outside the hot-set budgets (``memory.hot_set.*``), so these bound the hot set:
    hot memories per character ≤ the character budget + ``max_pinned_per_character``, and hot
    vectors per story ≤ the vector budget + ``max_pinned_per_story``. Prospective: a pin is
    admitted against the ceilings in force when it commits, and a lowered ceiling unpins
    nothing."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    max_pinned_per_character: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MAX_PINNED_PER_CHARACTER, ge=1, le=MAX_PINNED_PER_CHARACTER_LIMIT
    )
    max_pinned_per_story: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MAX_PINNED_PER_STORY, ge=1, le=MAX_PINNED_PER_STORY_LIMIT
    )
    minor_hot_budget_fraction: Annotated[StrictFloat, PROSPECTIVE] = Field(
        default=DEFAULT_MINOR_HOT_BUDGET_FRACTION, gt=0.0, le=1.0
    )
    """The share of the per-character hot budget (``memory.hot_set.memories_per_character``) a
    ``minor`` character's unpinned hot memories are held to (FR-EPI-10; #163): lazily modeled
    characters are consolidated and retired sooner. Prospective."""


DEFAULT_EMBEDDING_BATCH_MAX = 64
"""The most texts one ``/embeddings`` request carries (FR-EMBED-1; #138)."""
EMBEDDING_BATCH_CEILING = 256
DEFAULT_REEMBED_BATCH_SIZE = 500
"""The most memories one embed or re-embed run embeds (FR-EMBED-4; #138)."""
REEMBED_BATCH_CEILING = 10_000
DEFAULT_HNSW_M = 16
DEFAULT_HNSW_EF_CONSTRUCTION = 64
"""pgvector's own HNSW defaults: the index the first embedding creates (#138, #141)."""
DEFAULT_HNSW_EF_SEARCH = 40
"""pgvector's own ``hnsw.ef_search`` default: the candidate list of one vector search (#141)."""


class EmbeddingSettings(BaseModel):
    """How the embedding port batches its work and indexes its vectors (FR-EMBED-1,4; #138),
    stored under ``deployment_state.settings``: ``embedding_batch_max`` texts per
    ``/embeddings`` request, ``reembed_batch_size`` memories per embed or re-embed run, and the
    HNSW index's ``m`` and ``ef_construction`` (read when the index is built: at the first
    embedding and when a model change retypes the column). Prospective: a run reads them when
    it starts."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    embedding_batch_max: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_EMBEDDING_BATCH_MAX, ge=1, le=EMBEDDING_BATCH_CEILING
    )
    reembed_batch_size: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_REEMBED_BATCH_SIZE, ge=1, le=REEMBED_BATCH_CEILING
    )
    embedding_hnsw_m: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_HNSW_M, ge=2, le=100
    )
    embedding_hnsw_ef_construction: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_HNSW_EF_CONSTRUCTION, ge=4, le=1_000
    )
    embedding_hnsw_ef_search: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_HNSW_EF_SEARCH, ge=1, le=1_000
    )
    """``SET LOCAL hnsw.ef_search`` of every retrieval's vector arm (#141). Unlike ``m`` and
    ``ef_construction`` it needs no rebuild: a change applies to the next search. Changing
    ``m`` or ``ef_construction`` applies to an index built afterwards; an existing index keeps
    its parameters until an operator rebuilds it (``REINDEX INDEX
    ix_memories_embedding_hnsw``, docs/OPERATIONS.md) or a model change retypes the column."""


DEFAULT_RETRIEVAL_VECTOR_K = 50
DEFAULT_RETRIEVAL_LEXICAL_K = 50
DEFAULT_RETRIEVAL_RRF_K = 60
DEFAULT_REHYDRATE_MAX_ROWS = 20


class RetrievalSettings(BaseModel):
    """How a retrieval's search arms are sized and fused (FR-RET-4,5, FR-MEM-8; #141), stored
    under ``deployment_state.settings``: the vector arm's and the lexical arm's top-k
    (``retrieval_vector_k``, ``retrieval_lexical_k``), the reciprocal-rank fusion constant
    (``retrieval_rrf_k``) and the most retired records one retrieval rehydrates
    (``retrieval_rehydrate_max_rows``). The ranking weights, the recency half-life and the
    token budget are engine-profile dials (``memory.episodic``). Prospective: a retrieval
    reads them when it starts."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    retrieval_vector_k: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_RETRIEVAL_VECTOR_K, ge=1, le=1_000
    )
    retrieval_lexical_k: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_RETRIEVAL_LEXICAL_K, ge=1, le=1_000
    )
    retrieval_rrf_k: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_RETRIEVAL_RRF_K, ge=1, le=1_000
    )
    retrieval_rehydrate_max_rows: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_REHYDRATE_MAX_ROWS, ge=0, le=500
    )


DEFAULT_NEIGHBORHOOD_MAX_FACTS = 50
DEFAULT_ENTAILMENT_MAX_RECORDS = 30
ENTAILMENT_MAX_RECORDS_LIMIT = 200
"""The most records an ``entailment`` request may carry (``EntailmentInputs.records``)."""


DEFAULT_EXTRACTION_SHADOW_SAMPLE_RATE = 0.1
DEFAULT_SALIENCE_SHADOW_SAMPLE_RATE = 0.1
DEFAULT_PROTECTED_INDEX_MAX = 5_000
PROTECTED_INDEX_MAX_LIMIT = 100_000


DEFAULT_CASCADE_THRESHOLD = 5
CASCADE_THRESHOLD_LIMIT = 1_000
DEFAULT_GATE_PROMOTION_MIN_CASES = 200
GATE_PROMOTION_MIN_CASES_LIMIT = 1_000_000
DEFAULT_GATE_PROMOTION_MIN_AGREEMENT = 0.98


class VerifySettings(BaseModel):
    """How much the verifier reads around a claim (FR-VERIFY-3,6; #142), stored under
    ``deployment_state.settings``: the most rows one ``fact_neighborhood`` returns
    (``neighborhood_max_facts``) and the most holder records one entailment request carries
    (``entailment_max_records``), claim detection's shadow sample rate and protected-index
    cap (#148), declared salience's shadow sample rate (#1108), and the neighborhood size
    above which a repair is a ``cascade``
    (``cascade_threshold``, #151), and when a shadowed gate tightening may be promoted
    (``gate_promotion_min_cases`` escalations of the shape in its shadow window, of which a
    share of at least ``gate_promotion_min_agreement`` agreed with the model; #155). The gate,
    the confidence floor, the safe disposition and
    ``extraction_mode`` are engine-profile dials (``verification``). Prospective: a verify
    reads them when it runs."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    neighborhood_max_facts: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_NEIGHBORHOOD_MAX_FACTS, ge=1, le=1_000
    )
    entailment_max_records: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_ENTAILMENT_MAX_RECORDS, ge=1, le=ENTAILMENT_MAX_RECORDS_LIMIT
    )
    extraction_shadow_sample_rate: Annotated[StrictFloat, PROSPECTIVE] = Field(
        default=DEFAULT_EXTRACTION_SHADOW_SAMPLE_RATE, ge=0.0, le=1.0
    )
    """The share of ``gated`` renders whose extraction still runs after the turn commits, to
    record what gating missed (FR-OBS-4; #148). Not quality-relevant: it changes no render."""
    salience_shadow_sample_rate: Annotated[StrictFloat, PROSPECTIVE] = Field(
        default=DEFAULT_SALIENCE_SHADOW_SAMPLE_RATE, ge=0.0, le=1.0
    )
    """The share of ``commitment.salience = declared`` turns whose model salience still runs
    after the turn commits, to record the salient spans the render's declarations missed
    (#1108, ADR-233; ``GET /admin/evals/salience-shadow``). Not quality-relevant: it changes no
    render."""
    protected_index_max: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_PROTECTED_INDEX_MAX, ge=1, le=PROTECTED_INDEX_MAX_LIMIT
    )
    """The most protected-content terms one turn's index holds (#148); past it the index is cut
    (thunk candidates kept first) and the turn report says so."""
    cascade_threshold: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_CASCADE_THRESHOLD, ge=1, le=CASCADE_THRESHOLD_LIMIT
    )
    """A repair whose neighborhood holds more facts than this is a ``cascade`` (FR-REPAIR-4;
    #151): a signal on ``turn_report.repairs``, which changes no render."""
    gate_promotion_min_cases: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_GATE_PROMOTION_MIN_CASES, ge=1, le=GATE_PROMOTION_MIN_CASES_LIMIT
    )
    """The fewest escalations of a shape its shadow window must hold before its proposed
    tightening may be promoted (FR-OBS-4, NFR-PERF-5; #155)."""
    gate_promotion_min_agreement: Annotated[StrictFloat, PROSPECTIVE] = Field(
        default=DEFAULT_GATE_PROMOTION_MIN_AGREEMENT, ge=0.0, le=1.0
    )
    """The least share of the shadow window's would-have-skipped escalations whose skip agreed
    with the model, for a promotion (#155)."""


PROVIDER_HOSTS_MAX = 100
PROVIDER_HOST_PATTERN = (
    r"^(?:[A-Za-z0-9.-]{1,253}|\[[0-9A-Fa-f:.]{2,45}\]|[0-9A-Fa-f:]{2,45})(?::[0-9]{1,5})?$"
)
"""A host (a name, an IPv4 address, or an IPv6 address bare or in brackets), optionally with
``:<port>``."""


def _lower_host(value: str) -> str:
    return value.lower()


ProviderHost = Annotated[
    str, Field(max_length=260, pattern=PROVIDER_HOST_PATTERN), AfterValidator(_lower_host)
]


class ProviderSettings(BaseModel):
    """Which hosts an external-data provider's HTTP manifest may call (FR-EXT-1, FR-EXT-5;
    #204), stored under ``deployment_state.settings``. ``provider_allowed_hosts`` lists hosts,
    each optionally with ``:<port>``: a manifest URL's host (and its port, when the entry names
    one) must match an entry exactly, at registration and again at call time after
    substitution. Empty (the default) refuses every ``http`` provider. Prospective: a
    registration or call checks the list when it runs."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    provider_allowed_hosts: Annotated[list[ProviderHost], PROSPECTIVE] = Field(
        default_factory=list, max_length=PROVIDER_HOSTS_MAX
    )


DEFAULT_THUNKS_MAX_OPEN = 500
THUNKS_MAX_OPEN_LIMIT = 100_000


class CommitmentSettings(BaseModel):
    """How many open thunks a story keeps (FR-COMMIT-10; #146), stored under
    ``deployment_state.settings``: past ``thunks_max_open``, introducing one more expires the
    oldest open thunk that is not salient (``core.commit.lifecycle``), and the turn-time match
    scans at most that many. Prospective: an introduction reads it when it runs."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    thunks_max_open: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_THUNKS_MAX_OPEN, ge=1, le=THUNKS_MAX_OPEN_LIMIT
    )


# -- the deployment's settings (FR-CONC-14,15; #64) ---------------------------------------------

DEFAULT_MINOR_AGE_THRESHOLD = 18
MINOR_AGE_THRESHOLD_MIN = 0
MINOR_AGE_THRESHOLD_MAX = 120
DEFAULT_MAX_CHARACTERS_AT_START = 16
"""FR-SCN-4's deployment default for the starting cast, player slots included (#108)."""
CAST_LIMIT_MIN = 1
CAST_LIMIT_MAX = 1_000
"""The bounds of every starting-cast limit: the deployment's default and ceiling, a scenario's
own value and (#119) a story creation's override."""

# -- catalog listing status (FR-CAT-11; #110) ---------------------------------------------------

DEFAULT_LISTING_STATUS_VALUES = ("private", "in_review", "public")
"""The listing status values a deployment starts with; a new catalog entry takes the first."""
LISTING_STATUS_VALUE_MAX = 40
LISTING_STATUS_VALUES_MAX = 50
LISTING_STATUS_PATTERN = (
    rf"^[\t ]*[^{_CONTROLS}\t ]([^{_CONTROLS}]{{0,{LISTING_STATUS_VALUE_MAX - 2}}}"
    rf"[^{_CONTROLS}\t ])?[\t ]*$"
)
"""A listing status value as sent: 1 to 40 characters without control characters (C0, DEL or
C1), between optional spaces and tabs (which are trimmed). ``listing_status_value`` adds the
rest of the rule, which a pattern cannot state: every character is printable. Case-sensitive:
``Public`` is not ``public``."""


def listing_status_value(value: str) -> str:
    """A listing status value as sent (``LISTING_STATUS_PATTERN`` already matched), as stored:
    trimmed of the spaces and tabs the pattern lets surround it. ``ValueError`` unless every
    character is printable (``str.isprintable``): a format character (a zero-width space, a
    direction override) or a separator other than the space (a no-break space) is refused, so
    two values cannot differ by one of those alone."""
    trimmed = value.strip(" \t")
    if not trimmed.isprintable():
        raise ValueError(
            "a listing status value holds printable characters only: no control or format "
            "character, and no separator but the space"
        )
    return trimmed


ListingStatusValue = Annotated[
    str, Field(pattern=LISTING_STATUS_PATTERN), AfterValidator(listing_status_value)
]
"""One listing status value (FR-CAT-11): consumer-defined, never interpreted; 1 to 40 printable
characters, trimmed."""

DEPLOYMENT_COLUMNS = (
    "default_content_rating_id",
    "minor_age_threshold",
    "max_characters_at_start_default",
    "max_characters_at_start_ceiling",
    "default_engine_profile_id",
    "listing_status_values",
    "feedback_tags",
    "profile_defaults",
)
"""Deployment settings kept in their own ``deployment_state`` columns (#48; the starting-cast
limits, #108; the default engine profile, #106; the listing status values, #110; the feedback
reason tags, #112; the engine profiles' defaults, #113) rather than in its ``settings``
document."""

PROFILE_DEFAULTS = "profile_defaults"


def _profile_settings_schema(schema: dict[str, Any]) -> None:
    """``profile_defaults``' JSON Schema: the delivered profile settings schema (read when the
    schema is generated, as ``core.profiles.schema`` imports this module)."""
    from epistrel.core.profiles.schema import SETTINGS_SCHEMA  # here: it imports this module

    schema.clear()
    schema.update(copy.deepcopy(SETTINGS_SCHEMA))


class DeploymentSettings(
    LiteDefaults,
    StoryTextCaps,
    StoryCastSettings,
    IdempotencySettings,
    TurnQueueDefaults,
    StructuredSettings,
    GuardrailSettings,
    RetentionSettings,
    WorkerHealthSettings,
    MediaSettings,
    CatalogValidationSettings,
    FeedbackSettings,
    ErasureSettings,
    MemorySettings,
    HotSetSettings,
    CommitmentSettings,
    EmbeddingSettings,
    RetrievalSettings,
    VerifySettings,
    ProviderSettings,
    DependencySettings,
    ModelTierSettings,
    LatencyEstimateSettings,
    CertificationCanarySettings,
    RewriteSettings,
    ImageJobSettings,
):
    """Every deployment setting ``/admin/settings`` reads and writes (#64): the
    ``deployment_state`` columns (``DEPLOYMENT_COLUMNS``) and the ``settings`` document's
    sections, each of which earlier stories read through its own view (``LiteDefaults``,
    ``StoryTextCaps``, …)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    default_content_rating_id: Annotated[str, INTERPRETIVE] = Field(min_length=1, max_length=64)
    """The rating a story created without one gets (FR-RATE-1). Interpretive."""

    minor_age_threshold: Annotated[StrictInt, INTERPRETIVE] = Field(
        default=DEFAULT_MINOR_AGE_THRESHOLD, ge=MINOR_AGE_THRESHOLD_MIN, le=MINOR_AGE_THRESHOLD_MAX
    )
    """Below this true age a character is a minor (docs/02 §4.12). Interpretive."""

    max_characters_at_start_default: Annotated[StrictInt, PROSPECTIVE] = Field(
        default=DEFAULT_MAX_CHARACTERS_AT_START, ge=CAST_LIMIT_MIN, le=CAST_LIMIT_MAX
    )
    """The most character slots, player slots included, a story created from a scenario starts
    with when the scenario sets none (FR-SCN-4; default 16). Prospective: a story created after
    a change uses the new value."""

    max_characters_at_start_ceiling: Annotated[StrictInt | None, PROSPECTIVE] = Field(
        default=None, ge=CAST_LIMIT_MIN, le=CAST_LIMIT_MAX
    )
    """An optional deployment-wide ceiling (``null``: none) on every starting-cast limit: a
    scenario saved above it is 422 ``cast_limit_exceeded``, and a story creation's override is
    capped by it (FR-SCN-4). Lowering it below a stored scenario's value is allowed; validation
    and story creation catch that scenario. Prospective."""

    default_engine_profile_id: Annotated[str, PROSPECTIVE] = Field(
        default=LITE_PRESET_ID, min_length=1, max_length=64
    )
    """The engine profile a story is created under when it names none (FR-PROF-1; #106; the
    Lite preset until an operator chooses another). It must be a profile that exists and is not
    deleted (422 ``profile_deleted``), and the default cannot be deleted. Prospective: a story
    created after a change runs under the new default; existing stories keep theirs."""

    listing_status_values: Annotated[list[ListingStatusValue], PROSPECTIVE] = Field(
        default_factory=lambda: list(DEFAULT_LISTING_STATUS_VALUES),
        min_length=1,
        max_length=LISTING_STATUS_VALUES_MAX,
    )
    """The listing status values a catalog character or scenario may hold (FR-CAT-11; #110),
    in order: a new entry starts at the first. Consumer-defined publishing-workflow values that
    Epistrel never interprets: they restrict no read, no story creation and no transition
    (FR-AUTH-8). Each is 1 to 40 printable characters (trimmed of surrounding spaces and tabs;
    no control or format character, and no separator but the space), the list holds no value
    twice, and the values are case-sensitive. A write replaces the whole list (a
    reorder is a change); removing a value that any catalog entry still holds is 409
    ``listing_status_in_use``. Prospective: a change applies to the writes that start after
    it."""

    feedback_tags: Annotated[list[FeedbackTag], PROSPECTIVE] = Field(
        default_factory=lambda: list(DEFAULT_FEEDBACK_TAGS), max_length=FEEDBACK_TAGS_MAX
    )
    """The reason tags a message rating may carry (FR-FB-1; #112), seeded with FR-FB-1's nine.
    Each is 1 to 40 of ``a-z``, ``0-9`` and ``_``; the list holds no tag twice and may be empty.
    A write replaces the whole list; removing a tag that a rating or its history still carries is
    409 ``feedback_tag_in_use``. Prospective: a rating checks its tags against the list in force
    when it is written."""

    profile_defaults: Annotated[dict[str, Any], PROSPECTIVE] = Field(
        default_factory=seeded_profile_defaults, json_schema_extra=_profile_settings_schema
    )
    """The deployment's defaults for every engine profile setting (FR-PROF-5; #113): the bottom
    layer of each story's effective configuration, under its profile's version and its own
    overrides. A complete settings document (every delivered setting named), seeded from the
    Lite preset with every other delivered module off. A write is a partial merge (an object
    merges into an object; any other value, ``null`` included, replaces) that must leave a
    complete document every profile and story can still run under (422 ``validation_error``
    or ``invalid_profile`` otherwise). Each changed setting is recorded as
    ``profile_defaults.<path>`` with its own class. Prospective: a story's next turn runs under
    the new defaults, wherever its profile and overrides leave a setting out."""

    @field_validator("listing_status_values")
    @classmethod
    def _distinct_listing_status_values(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("lists a listing status value more than once")
        return value

    @field_validator("feedback_tags")
    @classmethod
    def _distinct_feedback_tags(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("lists a feedback tag more than once")
        return value

    def document(self) -> dict[str, Any]:
        """The fields stored in ``deployment_state.settings`` (JSON)."""
        return self.model_dump(mode="json", exclude=set(DEPLOYMENT_COLUMNS))


def merge_patch(target: Mapping[str, Any], patch: Mapping[str, Any]) -> dict[str, Any]:
    """RFC 7396: ``null`` removes a key, an object merges into an object, anything else
    replaces."""
    merged = dict(target)
    for key, value in patch.items():
        if value is None:
            merged.pop(key, None)
        elif isinstance(value, Mapping):
            current = merged.get(key)
            merged[key] = merge_patch(current if isinstance(current, Mapping) else {}, value)
        else:
            merged[key] = value
    return merged


# -- classification (FR-CONC-15; #64) ------------------------------------------------------------


def _nested_model(annotation: Any) -> type[BaseModel] | None:
    """The model a field holds (``Model`` or ``Model | None``), else ``None``."""
    candidates = (
        typing.get_args(annotation)
        if isinstance(annotation, types.UnionType) or typing.get_origin(annotation) is typing.Union
        else (annotation,)
    )
    for candidate in candidates:
        if isinstance(candidate, type) and issubclass(candidate, BaseModel):
            return candidate
    return None


def tag_of(info: FieldInfo) -> ConfigClass | None:
    """The ``ConfigClass`` a field is annotated with, if any."""
    return next((item for item in info.metadata if isinstance(item, ConfigClass)), None)


def leaves(model: type[BaseModel], prefix: str = "") -> Iterator[tuple[str, FieldInfo]]:
    """Every leaf setting of ``model`` as ``(dotted path, field)``, nested models walked."""
    for name, info in model.model_fields.items():
        nested = _nested_model(info.annotation)
        if nested is not None:
            yield from leaves(nested, f"{prefix}{name}.")
        else:
            yield f"{prefix}{name}", info


def untagged(model: type[BaseModel]) -> list[str]:
    """The leaf settings of ``model`` that carry no ``ConfigClass`` (``test_u_18``)."""
    return [path for path, info in leaves(model) if tag_of(info) is None]


def setting_class(model: type[BaseModel], path: str) -> ConfigClass:
    """The class of the leaf setting at ``path``; untagged or unknown → interpretive."""
    current: type[BaseModel] | None = model
    info: FieldInfo | None = None
    for part in path.split("."):
        if current is None or part not in current.model_fields:
            return ConfigClass.interpretive
        info = current.model_fields[part]
        current = _nested_model(info.annotation)
    if info is None or current is not None:
        return ConfigClass.interpretive
    return tag_of(info) or ConfigClass.interpretive


def flatten(model: type[BaseModel], values: Mapping[str, Any] | None) -> dict[str, Any]:
    """``values`` (a JSON dump of ``model``) as one entry per leaf setting, keyed by dotted path;
    a nested model that is ``None`` contributes ``None`` for each of its leaves."""
    flat: dict[str, Any] = {}
    for name, info in model.model_fields.items():
        value = (values or {}).get(name)
        nested = _nested_model(info.annotation)
        if nested is None:
            flat[name] = value
            continue
        inner = flatten(nested, value if isinstance(value, Mapping) else None)
        flat.update({f"{name}.{key}": item for key, item in inner.items()})
    return flat
