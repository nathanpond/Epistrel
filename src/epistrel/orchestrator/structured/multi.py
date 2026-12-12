"""Several primaries in one structured turn: ``sequential`` mode (FR-MULTI-1,2,5,6,11, FR-EPI-14
(b); docs/02 §4.4; #174).

**Who renders.** Under ``multi_character.renders = per_character`` a request may name up to
``MAX_PRIMARIES`` characters in ``render_character_ids`` when the turn's interaction mode is
``sequential``: the request's ``interaction_mode``, else the story's setting, else the scenario's
setting genesis kept inactive (``stories.settings.inactive``, capability ``multi_character``,
#122; #181 reads ``sequence_order``, ``simultaneous_tie_break``, ``reactive_interjections`` and
each role's participation from there too), else ``sequential`` (``mode_of``). Omitted, the turn
keeps #150's single first-by-ordinal primary (the roster never widens a default). Under ``combined``
(every M4 profile) two or more named are still 422 ``validation_error`` (``one_render_character``),
and a request that overrides ``interaction_mode``, ``sequence_order`` or ``simultaneous_tie_break``
is 409 ``module_off``. The player's own character is never a primary of a multi-primary turn (422
``player_cannot_render``). ``simultaneous`` (#175) renders every primary against the turn's starting
state (``orchestrator.structured.simultaneous``); its tie-break (``tie_break_of``) is the request's
``simultaneous_tie_break``, else the story's, else ``request_order``. A ``state:<name>``
tie-break (#188) needs ``<name>`` to be a numeric State of the story when the turn runs; one
that names a since-removed or non-numeric State falls back to request order with
``tie_break_state_invalid``. A request overriding ``interaction_mode`` to ``simultaneous`` on
a story whose ``delivery`` is ``progressive`` is 422 ``validation_error`` (``reason:
delivery_mode_conflict``; #1112, ADR-236).

**Order** (FR-MULTI-6, ``order_of``): request order, or under ``sequence_order = director`` the
narrator's one ordering call (``director_order``: ``generation`` with ``director_order.j2``, its
answer ``{order: [ids]}``), optional work after salience and before entailment (#156's order,
``budget.DIRECTOR_ORDER``) and never for one primary. Its answer is validated: every id a
primary, none twice; a subset is completed with the missing primaries in request order; an
unknown or repeated id, an unaffordable call or a failed model falls back to request order with
``director_order_skipped`` (never a failed turn).

**The loop** (``orchestrator.structured.pipeline``): for each primary in order its context
(#170's ``build_context``, with the verified beats the earlier primaries rendered as it perceived
them, ``core.epistemic.stage.TurnStage``) → its gated render → detection and verification
against its own beliefs and canon (#166) → its own repair (#151) → staged. A later primary sees
only staged beats, never a rejected or regenerated-away version, and never another character's
``think`` or ``latent``. Everything commits as one turn (one ``message_rendered`` naming every
primary in order); a later render that fails fails the whole turn with nothing recorded,
except one that never validates, which releases that primary's safe fallback (#1092,
``render_invalid_structure``).

**Copied lines** (#1013, FR-MULTI-8,11; ``orchestrator.structured.copies``): with several
primaries, each ``say`` and ``do`` beat is checked, after its verification and before its own
repair, against every earlier ``say`` and ``do`` beat of another speaker in the turn as staged
(an earlier primary's repaired text, the beats before it in its own render, its narrated
reactions both ways, the follow-up's against the last primary's repaired beats; in
``simultaneous`` mode the primaries earlier in request order). A sentence of 5 words or more
whose normalized form equals one of theirs is a ``copied_line``: the beat is regenerated once
with ``no_copy`` ("Do not repeat what {name} just said; respond in your own words."), else
dropped (``repair_dropped``, cause ``copied_line``), never the fallback line. A primary whose
every beat was dropped stays in ``message_rendered``'s primaries and in the order.

**Primary selection** (#1110, ADR-232; ``select_primaries``): the story's
``primary_selection`` (``requested``, the default: every requested character renders) or
``addressed`` (those the player's input names or addresses, plus the turn actor, in request
order; the first requested one when it addresses none), capped by ``max_primaries`` (default
unbounded). Deterministic, before the planner, so a demoted character is never budgeted; it
reacts through attributed reactive narration (FR-MULTI-9) and escalates as before (FR-MULTI-10).

``turn_report.multi`` = ``{mode, order, order_source, staged, accepted, regenerated_beats,
copied, deferred, not_present}`` (#175: a simultaneous turn adds ``tie_break`` and
``adjudications``; #1110: a story that selects adds ``selected`` and ``demoted``; #1112: a
progressive turn adds ``delivery`` and ``parts``; #1117: a sequential turn under ``speculate =
on`` adds ``speculation``);
``epistrel_multi_turns_total{mode}`` and ``epistrel_director_order_total{outcome}`` count them.
Log lines carry ids and counts only (invariant 3).
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict, Field

from epistrel.core.epistemic import modeling
from epistrel.core.epistemic import roles as role_rules
from epistrel.core.errors import InvalidRequest, ModuleOff
from epistrel.core.profiles.capabilities import module_on
from epistrel.core.profiles.schema import ProfileSettings
from epistrel.core.settings_schema import (
    DEFAULT_INTERACTION_MODE,
    DEFAULT_PRIMARY_SELECTION,
    DELIVERY_MODE_CONFLICT,
    MAX_PRIMARIES_LIMIT,
    PROGRESSIVE_DELIVERY,
    REQUEST_ORDER_TIE_BREAK,
    TIE_BREAK_STATE_INVALID,
    StorySettings,
    state_tie_break_name,
)
from epistrel.core.turns import CastEntry
from epistrel.observability.metrics import DIRECTOR_ORDER as DIRECTOR_ORDER_METRIC
from epistrel.observability.metrics import MULTI_TURNS
from epistrel.orchestrator.budget import DIRECTOR_ORDER, TurnBudget
from epistrel.orchestrator.models.access import ModelAccessLayer
from epistrel.orchestrator.models.adapter import ModelParams
from epistrel.orchestrator.models.errors import ModelError
from epistrel.orchestrator.models.registry import (
    GENERATION,
    DirectorCandidate,
    GenerationInputs,
    PlayerInput,
)
from epistrel.orchestrator.models.structured import Uncertain

log = logging.getLogger(__name__)

MODULE = "multi_character"
SEQUENTIAL, SIMULTANEOUS = "sequential", "simultaneous"
REQUEST, DIRECTOR = "request", "director"
DIRECTOR_FALLBACK = "director_fallback"
MAX_PRIMARIES = MAX_PRIMARIES_LIMIT
"""The most primaries one structured turn renders."""
REQUESTED, ADDRESSED = "requested", "addressed"
"""#1110: the story's ``primary_selection`` values."""
DIRECTOR_RECENT_BEATS = 5
"""How many of the latest beats the director sees."""
DIRECTOR_VARIANT = "director_order"
INACTIVE = "inactive"
OVERRIDES = ("interaction_mode", "sequence_order", "simultaneous_tie_break")
"""The request fields that override a story's multi-character settings."""

DIRECTOR_ORDER_SKIPPED = "director_order_skipped"
"""Degradation: the director's ordering call could not be made or answered nothing usable, so
the request's order stood."""
PRIMARY_NOT_PRESENT = "primary_not_present"
"""Warning: a named primary is not where the scene is; it rendered with nothing perceived."""
PRIMARIES_DEFERRED = "primaries_deferred"
"""Degradation (NFR-PERF-7, before beat replacement): the budget could not plan every named
primary, so the later ones were deferred to a later turn and only the first rendered."""


def per_character(settings: ProfileSettings) -> bool:
    """Whether the profile renders characters one by one (``multi_character = per_character``)."""
    return module_on(settings, MODULE)


def inactive_value(story: StorySettings, name: str) -> Any:
    """The value genesis kept for ``name`` under ``stories.settings.inactive`` (#122), waiting
    for per-character renders; ``None`` when it kept none. A turn that runs them takes it where
    the story has no value of its own (#181: a story created before M5 delivered the module)."""
    found = (story.model_extra or {}).get(INACTIVE)
    if not isinstance(found, Mapping):
        return None
    entry = found.get(name)
    return entry.get("value") if isinstance(entry, Mapping) else None


def _inactive(story: StorySettings, name: str) -> str | None:
    value = inactive_value(story, name)
    return value if isinstance(value, str) else None


def mode_of(story: StorySettings, request: Any = None) -> str:
    """The turn's interaction mode (see the module docstring)."""
    override = getattr(request, "interaction_mode", None)
    if override is not None:
        return str(override)
    if story.interaction_mode is not None:
        return str(story.interaction_mode)
    inactive = _inactive(story, "interaction_mode")
    if inactive in (SEQUENTIAL, SIMULTANEOUS):
        return inactive
    return DEFAULT_INTERACTION_MODE


def order_of(story: StorySettings, request: Any = None) -> str:
    """Who orders the turn's primaries: ``request`` or ``director``."""
    override = getattr(request, "sequence_order", None)
    if override is not None:
        return str(override)
    if story.sequence_order is not None:
        return str(story.sequence_order)
    inactive = _inactive(story, "sequence_order")
    return inactive if inactive in (REQUEST, DIRECTOR) else REQUEST


def primary_selection_of(story: StorySettings) -> str:
    """#1110: the story's ``primary_selection``, else the scenario's genesis kept inactive
    (#181), else ``requested``."""
    if "primary_selection" in story.model_fields_set:
        return str(story.primary_selection)
    kept = _inactive(story, "primary_selection")
    return kept if kept in (REQUESTED, ADDRESSED) else DEFAULT_PRIMARY_SELECTION


def max_primaries_of(story: StorySettings) -> int | None:
    """#1110: the story's ``max_primaries``, else the scenario's genesis kept inactive (#181),
    else ``None`` (unbounded)."""
    if story.max_primaries is not None:
        return story.max_primaries
    kept = inactive_value(story, "max_primaries")
    if isinstance(kept, int) and not isinstance(kept, bool) and 1 <= kept <= MAX_PRIMARIES:
        return kept
    return None


@dataclass(frozen=True, slots=True)
class Selection:
    """#1110: the primaries a turn renders, in request order, and the requested characters
    left to react."""

    selected: tuple[CastEntry, ...]
    demoted: tuple[str, ...]


def select_primaries(
    requested: Sequence[CastEntry],
    *,
    cast: Sequence[CastEntry],
    say: str | None,
    do: str | None,
    actor_id: str,
    selection: str,
    cap: int | None,
    keep: Collection[str] = (),
) -> Selection | None:
    """#1110 (ADR-232; FR-MULTI-9,10): which of the ``requested`` characters render as
    primaries. Pure and deterministic: no model call (the director's would cost one).

    Under ``addressed`` the primaries are the requested characters the player's input names or
    addresses (``core.epistemic.modeling.addressed``: a vocative, ``@name``, an interaction
    verb's party or the name in the text, matched over the whole cast so a name word two
    characters share is neither) plus the turn actor, in request order; the first requested
    one when the input addresses none of them. ``cap`` (``max_primaries``) then keeps the
    earliest. Never demoted, and never cut: ``keep`` (a request's ``primary`` override, a
    character the input asks something of under ``own_character``) and a character whose
    stored role is a fixed ``primary``. The rest are ``demoted``: they render nothing and react
    through attributed reactive narration like any present non-primary, escalation unchanged.

    ``None`` when the story's settings select nothing (``requested`` with no cap: the turn is
    as before #1110)."""
    if selection == REQUESTED and cap is None:
        return None
    held = set(keep) | {
        c.id
        for c in requested
        if c.participation_fixed and c.participation_role == role_rules.PRIMARY
    }
    wanted = {c.id for c in requested}
    if selection == ADDRESSED:
        entities = {
            c.id: modeling.EntityInfo(c.id, "person", c.name, character_id=c.id) for c in cast
        }
        named = set(modeling.addressed(say, do, entities, speaker=actor_id)) | {actor_id}
        if not named & wanted and requested:
            named = {requested[0].id}
        wanted = named
    chosen = [c for c in requested if c.id in wanted or c.id in held]
    if cap is not None:
        room = cap - sum(1 for c in chosen if c.id in held)
        kept: list[CastEntry] = []
        for c in chosen:
            if c.id in held:
                kept.append(c)
            elif room > 0:
                kept.append(c)
                room -= 1
        chosen = kept
    ids = {c.id for c in chosen}
    return Selection(tuple(chosen), tuple(c.id for c in requested if c.id not in ids))


def tie_break_of(
    story: StorySettings, request: Any = None, numeric_states: Collection[str] = ()
) -> tuple[str, str | None]:
    """A ``simultaneous`` turn's tie-break (FR-MULTI-8): ``request_order``, ``director`` or
    ``state:<name>`` (#188: ``<name>`` one of ``numeric_states``, the story's number States),
    and the warning when a ``state:<name>`` naming none fell back to request order
    (``tie_break_state_invalid``)."""
    found = (
        getattr(request, "simultaneous_tie_break", None)
        or story.simultaneous_tie_break
        or _inactive(story, "simultaneous_tie_break")
    )
    if found is None:
        return REQUEST_ORDER_TIE_BREAK, None
    name = state_tie_break_name(found)
    if name is not None and name not in numeric_states:
        return REQUEST_ORDER_TIE_BREAK, TIE_BREAK_STATE_INVALID
    return str(found), None


def _invalid(message: str, reason: str) -> InvalidRequest:
    return InvalidRequest(
        message,
        {
            "field": "body.render_character_ids",
            "reason": reason,
            "errors": [
                {"field": "body.render_character_ids", "message": message, "type": "value_error"}
            ],
        },
    )


def refuse_override(story_id: str, request: Any) -> None:
    """409 ``module_off``: a request overriding the interaction mode or the order of a story
    whose profile renders one combined reply."""
    if any(getattr(request, k, None) is not None for k in OVERRIDES):
        raise ModuleOff(
            "interaction_mode, sequence_order and simultaneous_tie_break need per-character "
            "renders "
            "(multi_character = per_character)",
            {"story_id": story_id, "module": MODULE},
        )


def check(
    settings: ProfileSettings,
    story_id: str,
    story: StorySettings,
    request: Any,
    named: Sequence[CastEntry],
) -> None:
    """The request's primaries under the story's profile (see the module docstring); raises."""
    if not per_character(settings):
        refuse_override(story_id, request)
        if len(named) > 1:
            raise _invalid("a structured turn renders one character", "one_render_character")
        return
    if (
        getattr(request, "interaction_mode", None) == SIMULTANEOUS
        and story.delivery == PROGRESSIVE_DELIVERY
    ):
        # #1112 (ADR-236): a progressive story's turns are sequential.
        message = "delivery 'progressive' needs interaction_mode 'sequential', not 'simultaneous'"
        raise InvalidRequest(
            message,
            {
                "field": "body.interaction_mode",
                "reason": DELIVERY_MODE_CONFLICT,
                "errors": [
                    {
                        "field": "body.interaction_mode",
                        "message": message,
                        "type": DELIVERY_MODE_CONFLICT,
                    }
                ],
            },
        )
    if len(named) <= 1:
        return
    if len(named) > MAX_PRIMARIES:
        raise _invalid(
            f"a structured turn renders at most {MAX_PRIMARIES} characters", "too_many_primaries"
        )
    if any(c.is_player for c in named):
        raise _invalid("the player's character is never rendered", "player_cannot_render")


# -- the director's order ---------------------------------------------------------------------


class DirectorOrder(BaseModel):
    """The director's answer (``response_schema``): the primaries' ids in acting order."""

    model_config = ConfigDict(extra="forbid")

    stub_script: ClassVar[str] = DIRECTOR_VARIANT
    """The stub adapter answers this schema's calls from scripts keyed ``director_order``
    (``stub.script("director_order", …)``), never from the ``generation`` queue."""

    order: list[str] = Field(default_factory=list, max_length=MAX_PRIMARIES * 2)

    @classmethod
    def stub_example(cls, digest: str, messages: Sequence[Any]) -> dict[str, Any]:
        """The stub's default: no order (the request's stands)."""
        del digest, messages
        return {"order": []}


def validated_order(answer: Sequence[str], primaries: Sequence[str]) -> list[str] | None:
    """The director's ``answer`` as an order of ``primaries``: a subset completed with the
    missing ones in request order; ``None`` for an unknown or repeated id, or nothing."""
    wanted = set(primaries)
    if not answer or any(a not in wanted for a in answer) or len(set(answer)) != len(answer):
        return None
    return [*answer, *(p for p in primaries if p not in answer)]


@dataclass(frozen=True, slots=True)
class Ordered:
    """The turn's order: the primaries' ids, who chose it, and its degradation."""

    order: tuple[str, ...]
    source: str
    degradation: tuple[tuple[str, str], ...] = ()


async def director_order(
    models: ModelAccessLayer,
    primaries: Sequence[CastEntry],
    *,
    actor: CastEntry,
    say: str | None,
    do: str | None,
    guidance: str,
    instructions: str,
    scenario_text: str,
    director_notes: str,
    scene: str,
    recent: Sequence[str],
    budget: TurnBudget,
    params: ModelParams,
) -> Ordered:
    """Ask the director who acts first (see the module docstring); never raises for the
    model."""
    ids = [p.id for p in primaries]

    def skipped(cause: str) -> Ordered:
        DIRECTOR_ORDER_METRIC.labels(outcome="skipped").inc()
        return Ordered(tuple(ids), DIRECTOR_FALLBACK, ((DIRECTOR_ORDER_SKIPPED, cause),))

    if len(ids) < 2:
        return Ordered(tuple(ids), REQUEST)
    if not budget.try_optional(DIRECTOR_ORDER, 1):
        return skipped("budget")
    held = budget.held
    inputs = GenerationInputs(
        rating_guidance=guidance,
        custom_instructions=instructions,
        scenario_text=scenario_text,
        director_notes=director_notes,
        scene=scene,
        working_memory=list(recent[-DIRECTOR_RECENT_BEATS:]),
        player_input=PlayerInput(name=actor.name, say=say, do=do),
        director_candidates=[
            DirectorCandidate(id=p.id, name=p.name, card=(p.definition or "")[:2_000])
            for p in primaries
        ],
    )
    try:
        with budget.charging(DIRECTOR_ORDER):
            found = await models.structured_call(
                GENERATION.name,
                DirectorOrder,
                inputs,
                params=params.merged(ModelParams(temperature=0.0)),
                budget=budget,
                variant=DIRECTOR_VARIANT,
            )
    except ModelError:
        return skipped("model")
    finally:
        budget.release_to(min(budget.held, max(0, held - 1)))
    if isinstance(found, Uncertain):
        return skipped("model")
    order = validated_order(found.order, ids)
    if order is None:
        return skipped("invalid_order")
    DIRECTOR_ORDER_METRIC.labels(outcome="director").inc()
    log.debug("director order: %d primaries", len(order))
    return Ordered(tuple(order), DIRECTOR)


# -- the report -------------------------------------------------------------------------------


@dataclass(slots=True)
class MultiReport:
    """``turn_report.multi``."""

    mode: str
    order: list[str]
    order_source: str = REQUEST
    staged: int = 0
    accepted: int = 0
    """The later primaries' acceptances of earlier staged beats, formed at staging."""
    regenerated_beats: list[int] = field(default_factory=list)
    deferred: list[str] = field(default_factory=list)
    not_present: list[str] = field(default_factory=list)
    tie_break: str | None = None
    """#175: the tie-break a simultaneous turn settled its conflicts by."""
    tie_break_warning: str | None = None
    """#188: ``tie_break_state_invalid`` when a ``state:<name>`` fell back."""
    adjudications: list[dict[str, Any]] = field(default_factory=list)
    """#175: ``{object, winner, loser, rule}`` per settled conflict."""
    copied: int = 0
    """#1013: the beats flagged ``copied_line`` (each counted once)."""
    selected: list[str] | None = None
    """#1110: the primaries ``primary_selection``/``max_primaries`` chose (``None``: the story
    selects nothing, and the report carries neither key, as before #1110)."""
    demoted: list[str] = field(default_factory=list)
    """#1110: the requested characters that selection left to react."""
    parts: list[dict[str, Any]] | None = None
    """#1112 (ADR-236): a progressive turn's settled parts, ``{character_id, beats}`` (beat
    numbers) per primary in settle order (``None``: a ``whole`` turn, whose report carries
    neither ``delivery`` nor ``parts``, as before #1112)."""
    speculation: dict[str, int] | None = None
    """#1117 (ADR-240): ``{started, adopted, discarded, latency_ms}`` of a sequential turn
    with several primaries under ``speculate = on`` (``None``: ``off``, whose report carries no
    ``speculation`` key, as before #1117)."""
    lead: dict[str, Any] | None = None
    """#1164 (ADR-258): ``{delivered, beats, stop}`` of a progressive turn under
    ``early_delivery = lead``: whether its first speaker's leading beats were delivered early,
    how many, and the code that ended the lead (``None``: ``off``, whose report carries no
    ``lead`` key)."""

    def report(self) -> dict[str, Any]:
        if self.mode == SIMULTANEOUS:
            return {
                **self._report(),
                "tie_break": self.tie_break or REQUEST_ORDER_TIE_BREAK,
                "adjudications": list(self.adjudications),
            }
        return self._report()

    def _report(self) -> dict[str, Any]:
        selection = (
            {}
            if self.selected is None
            else {"selected": list(self.selected), "demoted": list(self.demoted)}
        )
        return {
            "mode": self.mode,
            "order": list(self.order),
            "order_source": self.order_source,
            "staged": self.staged,
            "accepted": self.accepted,
            "regenerated_beats": sorted(set(self.regenerated_beats)),
            "copied": self.copied,
            "deferred": list(self.deferred),
            "not_present": list(self.not_present),
            **selection,
            **({} if self.parts is None else {"delivery": "progressive", "parts": self.parts}),
            **({} if self.speculation is None else {"speculation": dict(self.speculation)}),
            **({} if self.lead is None else {"lead": dict(self.lead)}),
        }


def count_turn(mode: str) -> None:
    MULTI_TURNS.labels(mode=mode).inc()


__all__ = [
    "ADDRESSED",
    "DIRECTOR",
    "DIRECTOR_FALLBACK",
    "DIRECTOR_ORDER_SKIPPED",
    "MAX_PRIMARIES",
    "MODULE",
    "PRIMARIES_DEFERRED",
    "PRIMARY_NOT_PRESENT",
    "REQUEST",
    "REQUESTED",
    "SEQUENTIAL",
    "SIMULTANEOUS",
    "TIE_BREAK_STATE_INVALID",
    "DirectorOrder",
    "MultiReport",
    "Ordered",
    "Selection",
    "check",
    "count_turn",
    "director_order",
    "max_primaries_of",
    "mode_of",
    "order_of",
    "per_character",
    "primary_selection_of",
    "refuse_override",
    "select_primaries",
    "tie_break_of",
    "validated_order",
]
