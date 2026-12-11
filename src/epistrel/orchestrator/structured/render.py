"""A structured render: the beat schema, the generation call, structure validation and the age
repair rung (FR-TURN-1,4,6, FR-CAT-12, FR-MODEL-5,6,7; #150).

**The beat schema** (``render_schema``) is a Pydantic model built for each render, so the ids it
may name are part of it: the rendering character (or the narrator), the story's cast (a
``latent`` scope), the beat kinds the render may return and ``render.max_beats`` (the beats'
``max_items``). It is the ``generation`` call's ``response_schema`` (#53's ``structured_call``:
constrained decoding where the endpoint honours it, else parse-validate-retry), and its
structural rules are validators inside it, so a violation goes back to the model with what was
wrong and is retried within the deployment's ``structured_retry_budget``:

- a character render returns ``say``, ``think``, ``do`` and ``latent`` beats and at least one
  ``say`` or ``do``; the narrator's returns ``narration`` and ``latent`` and at least one
  ``narration``; any other kind is invalid;
- every beat's text is 1 to ``BEAT_TEXT_MAX`` characters; a beat names no actor but the
  rendering character (never the player, never another character; the narrator names none);
- ``intent`` is a ``say``'s alone (``sincere``, ``deceptive``, ``joking``, ``unspecified``;
  ``unspecified`` when it is left out), ``visibility`` a ``latent``'s alone (``objective`` when
  left out; ``characters`` names cast members only); ``hidden``
  (``{noticers, observed: fact | signal}``, cast members only) and ``holder`` (``canon`` only:
  any other is ``viewpoint_cannot_assign_truth``, FR-EPI-8) a ``latent``'s alone (#169);
  #750: a cast member in ``visibility.characters`` or ``hidden.noticers`` may be named instead
  of identified (``resolve_cast``: the name case-folded, or a first name no one else shares),
  and a ``latent`` whose ``holder`` names a cast member is repaired before validation:
  ``holder`` becomes ``canon`` and the member joins ``visibility`` (an absent or ``objective``
  scope narrows to ``characters``; ``public`` is kept), counted as ``latent_holder_repairs``.
  The truth stays canon's: a viewpoint still assigns none;
- the perception qualifiers (#161) are optional and kind-bound: ``whisper_to``, ``aside`` and
  ``language`` a ``say``'s, ``addressee``, ``manner``, ``eavesdrop_by``, ``remote_channel`` and
  ``partial_text`` a ``say``'s or a ``do``'s, ``location`` a narration's; what they name is
  validated at routing (``core.epistemic.perception``), where one that cannot be honored is
  repaired, not refused;
- ``effects`` (#187, FR-TURN-11) are the beat's State effects, ``{kind, state, scope_key?,
  delta? | value?, counterparty?, reason, justification?, justified_by?, consideration?,
  silent?, contingency?, prerequisites?}``. #216's ``contingency`` (``unconditional``,
  ``reservation``, ``conditional``) and ``prerequisites`` (the States of the turn's external
  effects it waits on: each must name an externally owned State, ``TrackedState.external``)
  classify the effect in a turn that requests external effects (``core.states.contingency``);
  a time advance or a reschedule takes neither. So is an effect
  naming no State of the story (``world_clock`` included: a time advance is #194's), a
  ``delta`` on a non-number, both a ``delta`` and a ``value``, a value of the wrong type, a
  scope key on a story State or naming no cast member, a character-scoped State with no
  scope key in the narrator's render (a character's defaults to the character), a character
  render naming a ``hidden`` State (only the narrator's may), an effect on a ``think`` beat,
  and any effect while the story's ``states.level`` is not ``on`` (named by module). An
  effect with neither a delta nor a value is structurally valid: it is ``effect_unresolved``,
  repaired (``orchestrator.structured.effects``). #189's ``consideration`` names the item a
  payment is for (an entity of the story, resolved when the effect's preconditions are
  checked, ``core.states.preconditions``);
- #996 (FR-CLOCK-12): a ``change`` or ``transfer`` naming ``world_clock`` (itself, or as a
  transfer's counterparty) is refused by the clock's own rule (``core.states.model
  .clock_change_permitted``: a turn is no clock source) with one dedicated correction
  (``CLOCK_CORRECTION``, ``CLOCK_EFFECT``), listed with the beat's other effect errors. The
  correction is sent once per call: a later attempt that still carries such an effect has it
  dropped (``drop_clock_effects``; the beat and its other effects stand), counted as
  ``clock_effects_dropped`` (the turn's ``clock_effect_dropped`` degradation). The
  ``regeneration`` answer (``orchestrator.repair.ladder.RegeneratedBeat``) is checked the same
  way;
- #1059 (FR-MULTI-9): a beat of a kind the narrator's render may not return (a character's
  ``say``, ``do`` or ``think``, as when it acts out an author direction meant for a character)
  is refused with one dedicated correction (``NARRATOR_KIND_CORRECTION``, ``NARRATOR_KIND``),
  sent once per call: a later attempt that still carries one has it dropped
  (``drop_narrator_kinds``; the render's other beats stand, and its ``illustrate`` hints follow
  them), counted as ``narrator_kinds_dropped`` (the turn's ``narrator_kind_dropped``
  degradation). An answer with no other beat is still refused. A character's render keeps the
  plain refusal;
- #1092 (FR-MULTI-9): a character render's beat attributed to someone else (``actor_character_id``
  naming another cast member, the player or no one known, as when an author direction asks for
  another character's answer) is refused with one dedicated correction
  (``FOREIGN_ACTOR_CORRECTION``, ``FOREIGN_ACTOR``), sent once per call: a later attempt that
  still carries one has it dropped (``drop_foreign_beats``; its reaction and ``illustrate`` hint
  go with it), counted as ``foreign_beats_dropped`` (the turn's ``foreign_beat_dropped``
  degradation). An answer with no other beat is still refused. A beat naming the rendering
  character by name (``resolve_cast``) is its own;
- ``propositions`` are #140's text sketches (subject, relation, object, time, negated, and the
  predicate's qualifiers it names, #151);
- #1108: under ``commitment.salience = declared`` (only then: ``render_schema(declare_salience)``
  and the prompt's ``SALIENCE_INSTRUCTION``) an observable beat may declare ``salient: [{span,
  proposition_sketch}]`` (``SalientBeatDecl``) and the render ``characters``, mirroring
  ``salience_detection``'s ``SalienceResult``; the spans are located and merged by
  ``orchestrator.commit.salience`` (``declared_salience``);
- ``introduces`` names each new character a beat introduces (``{name, age?, age_range?,
  clue?}``): an age is 0 to 150, inside the range when one is given;
- ``steps`` (#168, FR-TURN-12; a character's render only, at most ``render.max_beats``) declares
  the render's causal order when its beliefs change within it: ``{index, kind: observe |
  believe | act, cites, proposition?, confidence?}``, indices ``1..n`` in order; an ``observe``
  and a ``believe`` name a proposition, an ``observe`` cites nothing, a step cites only existing
  steps other than itself (a ``believe`` never an ``act``) and records (ids), without cycles; a
  ``say`` or ``do`` names the ``act`` step that owns it (``step``); a ``think``'s record
  citations are some step's. Order (a later cite) is verified, not structural
  (``orchestrator.structured.steps``).

The stub answers a render schema with one ``think``, one ``say`` (intent ``sincere``) and one
``do`` for the rendering character (one ``narration`` for the narrator), their texts from the
request's hash (``stub_example``).

**The call** (``render_beats``): ``structured_call`` through the Model Access Layer and #325's
routing, under the story's generation settings with ``max_tokens`` four times the Lite mapping
of the response length, plus ``structured``'s ``STRUCTURED_HEADROOM_TOKENS`` on every attempt
(#735: a model's hidden reasoning spends the same cap, so the figure is a ceiling, not the
reply's length); a ``length`` finish is invalid structure. When the retries are spent the
turn fails: 503 ``model_unavailable`` with ``details.reason = invalid_structure`` and
``details.structural_errors`` (what was wrong, never the answer's text; a ``length`` finish is
``finish_reason: length``), and nothing is recorded but why (#1092: ``failure_record``, the
render, reason, attempts and ``structural_codes``, content-free, on the failed operation's
``turn_report.failure`` and one WARNING line). #1092: in a turn with several primaries, a
primary's render that never validates releases that primary's safe fallback instead
(``orchestrator.structured.pipeline``). A render the turn's call budget cannot afford before
any answer fails with ``details.reason = budget_exhausted`` instead, never
``invalid_structure``; with several primaries it too releases the safe fallback (cause
``call_budget``), with no structure failure recorded.

**The length** (#464, FR-RESP-3): ``max_tokens`` covers the JSON, not the reply, so the
character render's prompt names the requested length as a target in words (``length_line``)
and the pipeline holds each validated render to it (``hold_length``) before verification:
beats past the length, counted over the beats the output viewpoint receives, are dropped in
turn order, as if the model had answered fewer.

**The age repair** (``repair_ages``): one batched call per render for every character it
introduced without an age (``generation`` with ``age_repair.j2``, temperature 0), validated
against each clue's range (or 0 to 150); an implausible or failed answer is retried within the
same budget, then the turn fails with 503 ``model_unavailable``, ``reason = age_unrepaired``.
Each name asked about takes one answer (``match_ages``, #480): the exact case-folded name, else
the same words (case, punctuation and a leading article aside), else one name's words inside
the other's, and only when the match is unique both ways (two candidates are never guessed
between). An answer for someone not asked about is ignored. The retry's correction names the
characters asked about, the missing and ambiguous ones and the answers not asked about;
``details.structural_errors`` keeps only the counts.

Log lines carry counts only (invariant 3).
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from typing import Annotated, Any, ClassVar, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ModelWrapValidatorHandler,
    PrivateAttr,
    ValidationError,
    ValidationInfo,
    create_model,
    field_validator,
    model_validator,
)

from epistrel.core.enums import StateChangeKind, StateChangeSource
from epistrel.core.errors import without_nul
from epistrel.core.settings_schema import EARLY_DELIVERY_LEAD, EARLY_DELIVERY_STREAM
from epistrel.core.states.model import WORLD_CLOCK, clock_change_permitted
from epistrel.core.tables.characters import TRUE_AGE_MAX, TRUE_AGE_MIN
from epistrel.core.turns.beats import (
    BEAT_TEXT_MAX,
    CHARACTER_KINDS,
    NARRATOR_KINDS,
    DeclaredAdvance,
    DeclaredEffect,
    DeclaredReschedule,
)
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.images.auto import IllustrateHints
from epistrel.orchestrator.models.access import ModelAccessLayer
from epistrel.orchestrator.models.adapter import Message, ModelParams, StreamOutcome
from epistrel.orchestrator.models.errors import ModelUnavailable
from epistrel.orchestrator.models.prompts import payload_fields
from epistrel.orchestrator.models.registry import (
    GENERATION,
    SALIENCE_MAX_CHARACTERS,
    SALIENCE_QUOTE_MAX,
    GenerationInputs,
    SalienceSketch,
)
from epistrel.orchestrator.models.structured import (
    CORRECTED,
    Restart,
    Streamed,
    Uncertain,
    correct_once,
    corrected,
    feedback,
    structured_stream,
)
from epistrel.orchestrator.structured.beat_stream import BeatStream

log = logging.getLogger(__name__)

STRUCTURED = "structured"
NARRATOR = "narrator"
AGE_REPAIR = "age_repair"
INVALID_STRUCTURE = "invalid_structure"
RENDER_UNAFFORDED = "budget_exhausted"
"""#1092: the reason a render the turn's call budget could not afford fails with (never
``invalid_structure``: no answer was judged)."""
AGE_UNREPAIRED = "age_unrepaired"
RENDER_TOKEN_FACTOR = 4
"""A beat render's ``max_tokens``: this many times the Lite mapping of the response length."""
CHARS_PER_TOKEN = 4
"""The response length's token budget in characters (#464), as the composition's draft
estimate and E-06 count it."""
WORDS_PER_TOKEN = 0.75
"""The render prompt's length target in words (#464): a token is about three quarters of a
word."""
ACTION_KINDS = frozenset({"say", "do"})
NAME_MAX = 120
CLUE_MAX = 500
SKETCH_TEXT_MAX = 200
MAX_PROPOSITIONS = 20
MAX_QUALIFIERS = 10
MAX_INTRODUCTIONS = 10
DEFAULT_REPAIRED_AGE = 40
"""The stub's age-repair answer (inside a clue's range when it has one)."""

Kind = Literal["say", "think", "do", "latent", "narration"]
IntentName = Literal["sincere", "deceptive", "joking", "unspecified"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AttributionDecl(_Strict):
    """Whom a declared claim attributes its proposition to (#167): "Bobby thinks it was Marcus"
    declares ``knocker = Marcus`` with ``{holder: "Bobby"}``; ``mode = said`` for what someone
    said ("Bobby *said* it was Marcus"); ``factive`` when the speaker also asserts it ("Jenni
    knows it was George"). ``holder`` is a name or id, or ``I`` for the speaker's own belief
    ("I figured it was the delivery guy")."""

    holder: str = Field(min_length=1, max_length=SKETCH_TEXT_MAX)
    mode: Literal["believes", "said"] = "believes"
    factive: bool = False


class PropositionSketch(_Strict):
    """A claim a beat declares (#140's text sketch): normalized by the pipeline."""

    subject: str = Field(min_length=1, max_length=SKETCH_TEXT_MAX)
    relation: str = Field(min_length=1, max_length=SKETCH_TEXT_MAX)
    object: str | None = Field(default=None, max_length=SKETCH_TEXT_MAX)
    time: str | None = Field(default=None, max_length=SKETCH_TEXT_MAX)
    negated: bool = False
    qualifiers: dict[str, str] = Field(default_factory=dict, max_length=MAX_QUALIFIERS)
    """The predicate's qualifiers the claim names (a degree's ``degree_id``, a membership's
    ``role``; #151): normalization keeps only the declared ones."""
    attribution: AttributionDecl | None = None
    """#167: the claim reports someone's belief (or speech act) rather than asserting it."""


def _per_scope(schema: dict[str, Any]) -> None:
    """A scope's JSON Schema as one alternative per shape, as ``_per_kind`` does for beats: a
    ``characters`` scope names one or more ids, ``objective`` and ``public`` name none, so
    constrained decoding cannot write ids under a scope that names none (the validator still
    enforces it)."""
    properties: dict[str, Any] = schema["properties"]
    scope, characters = properties["scope"], properties["characters"]
    named = {k: v for k, v in scope.items() if k != "default"}
    schema["anyOf"] = [
        {
            "type": "object",
            "properties": {"scope": {**scope, "enum": ["objective", "public"]}},
            "additionalProperties": False,
        },
        {
            "type": "object",
            "properties": {
                "scope": {**named, "enum": ["characters"]},
                "characters": {**characters, "minItems": 1},
            },
            "required": ["scope", "characters"],
            "additionalProperties": False,
        },
    ]
    for key in ("properties", "required", "additionalProperties", "type"):
        schema.pop(key, None)


class VisibilityDecl(_Strict):
    """A ``latent`` beat's scope: ``objective``, ``public`` or ``characters`` (with ids)."""

    model_config = ConfigDict(extra="forbid", frozen=True, json_schema_extra=_per_scope)

    scope: Literal["objective", "public", "characters"] = "objective"
    characters: list[str] = Field(default_factory=list)


class HiddenDecl(_Strict):
    """A ``latent`` beat's hidden commitment (#169, FR-COMMIT-4): who noticed it (``noticers``,
    character ids; the rendering character when left out) and what they perceived: the hidden
    truth itself (``fact``) or only a signal of it (``signal``: the truth is scoped away from
    everyone, the noticer included; the signal is a ``characters`` latent of its own)."""

    noticers: list[str] = Field(default_factory=list, max_length=10)
    observed: Literal["fact", "signal"] = "fact"


_SPEECH = frozenset({"say"})
_ACTS = frozenset({"say", "do"})
_SAY_ONLY: dict[str, frozenset[str]] = {
    "intent": _SPEECH,
    "visibility": frozenset({"latent"}),
    "hidden": frozenset({"latent"}),
    "holder": frozenset({"latent"}),
    "addressee": _ACTS,
    "manner": _ACTS,
    "whisper_to": _SPEECH,
    "aside": _SPEECH,
    "eavesdrop_by": _ACTS,
    "remote_channel": _ACTS,
    "language": _SPEECH,
    "partial_text": _ACTS,
    "location": frozenset({"narration"}),
    "cites": frozenset({"think"}),
    "step": _ACTS,
    "salient": frozenset({"say", "do", "narration"}),
}
"""The beat fields only some kinds declare (``RenderedBeats._structure``): ``intent`` a
``say``'s, ``visibility`` a ``latent``'s, the perception qualifiers (#161) the kinds they
apply to: narrowing a ``say``'s, widening a ``say``'s or a ``do``'s, ``location`` a
narration's; ``cites`` a ``think``'s (#166: the cause a new belief rests on); and ``step`` a
``say``'s or a ``do``'s (#168: the ``act`` step that owns it); #1108's ``salient`` an observable
beat's (``say``, ``do``, ``narration``: what salience reads)."""
_KIND_GROUPS = (("say",), ("latent",), ("do",), ("think",), ("narration",))


def _per_kind(schema: dict[str, Any]) -> None:
    """A beat's JSON Schema as one alternative per kind group (#480): ``intent`` only on a
    ``say``, ``visibility`` only on a ``latent``, so constrained decoding cannot write the
    field a kind may not declare (the validator still enforces it). The validation is the
    model's own; only the schema the model is sent changes."""
    properties: dict[str, Any] = schema["properties"]
    variants = []
    for kinds in _KIND_GROUPS:
        fields = {
            name: spec
            for name, spec in properties.items()
            if name not in _SAY_ONLY or set(kinds) <= _SAY_ONLY[name]
        }
        fields["kind"] = {**properties["kind"], "enum": list(kinds)}
        variants.append(
            {
                "type": "object",
                "properties": fields,
                "required": list(schema.get("required", [])),
                "additionalProperties": False,
            }
        )
    for key in ("properties", "required", "additionalProperties", "type"):
        schema.pop(key, None)
    schema["anyOf"] = variants


QUALIFIER_TEXT_MAX = 200
LANGUAGE_MAX = 32
CHANNEL_ID_MAX = 64
MAX_NAMED = 10
MAX_CITES = 10
CITE_MAX = 64
MAX_STEP_INDEX = 64


class RemoteChannelDecl(_Strict):
    """A ``remote_channel`` qualifier (#161): the channel's token and, optionally, the
    participants the render names on it (character ids)."""

    channel_id: str = Field(min_length=1, max_length=CHANNEL_ID_MAX)
    participants: list[str] = Field(default_factory=list, max_length=MAX_NAMED)


EFFECT_REASON_MAX = 200
"""A declared effect's reason: at most this many characters (FR-STATE-4's reason)."""
MAX_EFFECTS = 8
"""The most effects one beat declares."""
STATE_NAME_MAX = 80
EffectKind = Literal["change", "transfer", "time_advance", "reschedule"]
TIME_ADVANCE = "time_advance"
RESCHEDULE = "reschedule"
CLOCK_EFFECTS = frozenset({TIME_ADVANCE, RESCHEDULE})
"""The effect kinds that name the world clock, not a State."""
DELIVERED_EFFECT_KINDS = frozenset({"change", "transfer", TIME_ADVANCE, RESCHEDULE})
"""The effect kinds this deployment validates (#187's ``change``, #188's ``transfer``,
#194's ``time_advance``, #198's ``reschedule``)."""
MAX_SKIP_MINUTES = 525_960 * 10
"""The longest declared time advance the schema takes (ten years; #199 caps a model-initiated
one at ``max_unprompted_skip``)."""
HHMM = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
UNDELIVERED_EFFECT_FIELDS: tuple[str, ...] = ()
"""The effect fields later stories validate: non-null is invalid until then (#189 delivered
``consideration``, #216 ``contingency`` and ``prerequisites``)."""
CONTINGENCY_FIELDS = ("contingency", "prerequisites")
"""#216: a State effect's alone (a time advance or a reschedule takes neither)."""
STATES_ON = "on"
CLOCK_EFFECT = "clock_effect"
"""#996: the error type of a ``change`` or ``transfer`` on the world clock (``correct_once``)."""
CLOCK_CORRECTION = (
    "Do not change the world clock in a turn's effects; it moves only through the clock."
)
"""#996: the correction a render's change to the world clock is sent (once per call)."""
CLOCK_EFFECT_DROPPED = "clock_effect_dropped"
"""#996 degradation: a render or regeneration still changed the world clock after its
correction, and that effect was dropped (``drop_clock_effects``)."""
NARRATOR_KIND = "narrator_kind"
"""#1059: the error type of a narrator's beat of a kind its render may not return
(``correct_once``)."""
NARRATOR_KIND_CORRECTION = (
    "The narrator's render returns only narration and latent beats; a character's say, do or"
    " think is that character's own render."
)
"""#1059 (FR-MULTI-9): the correction a narrator's beat of another kind is sent (once per
call)."""
NARRATOR_KIND_DROPPED = "narrator_kind_dropped"
"""#1059 degradation: a narrator's render still returned a beat of a kind it may not return
after its correction, and that beat was dropped (``drop_narrator_kinds``)."""
FOREIGN_ACTOR = "foreign_actor"
"""#1092: the error type of a character render's beat attributed to someone else
(``correct_once``)."""
FOREIGN_ACTOR_CORRECTION = (
    "A character's render returns only that character's own beats: another character's line,"
    " action or thought is that character's own render (leave actor_character_id out)."
)
"""#1092 (FR-MULTI-9): the correction a character render's beat of another actor is sent (once
per call)."""
FOREIGN_BEAT_DROPPED = "foreign_beat_dropped"
"""#1092 degradation: a character's render still attributed a beat to someone else after its
correction, and that beat was dropped (``drop_foreign_beats``)."""
RENDER_INVALID_STRUCTURE = "render_invalid_structure"
"""#1092 degradation: a primary's render of a turn with several primaries never validated, so
that primary released its safe fallback line instead of failing the whole turn (FR-MULTI-11,
FR-GUARD-6, FR-MODEL-6)."""


def changes_clock(kind: Any, state: Any, counterparty: Any, delta: Any) -> bool:
    """#996: whether an effect's fields (raw or validated) change the world clock against its
    rule (``clock_change_permitted``): a ``change`` or ``transfer`` naming it, or a transfer
    naming it as the counterparty. A render's effect commits with source ``turn``."""
    if kind in CLOCK_EFFECTS:
        return False
    other = counterparty.get("state") if isinstance(counterparty, Mapping) else counterparty
    if WORLD_CLOCK not in (state, other):
        return False
    change = StateChangeKind.DELTA if delta is not None else StateChangeKind.SET
    return not clock_change_permitted(change, StateChangeSource.TURN)


def clock_offence(effect: EffectDecl) -> bool:
    """#996: ``changes_clock`` of a validated effect."""
    other = None if effect.counterparty is None else effect.counterparty.state
    return changes_clock(effect.kind, effect.state, other, effect.delta)


def _raw_offence(effect: Any) -> bool:
    if not isinstance(effect, Mapping):
        return False
    return changes_clock(
        effect.get("kind", "change"),
        effect.get("state"),
        effect.get("counterparty"),
        effect.get("delta"),
    )


def drop_clock_effects(effects: Any, info: ValidationInfo) -> tuple[Any, int]:
    """#996: a raw ``effects`` list without its world-clock changes once their correction was
    sent in this call (``corrected``), and how many went; unchanged before that (the
    validators refuse them with ``CLOCK_CORRECTION``)."""
    if not isinstance(effects, list) or not corrected(info.context, CLOCK_EFFECT):
        return effects, 0
    kept = [e for e in effects if not _raw_offence(e)]
    return kept, len(effects) - len(kept)


def drop_narrator_kinds(
    data: dict[str, Any], allowed: frozenset[str], info: ValidationInfo
) -> tuple[dict[str, Any], int]:
    """#1059: a narrator's raw answer without its beats of a kind ``allowed`` leaves out, once
    their correction was sent in this call (``corrected``), and how many went; unchanged before
    that, or when no beat would be left (the validators refuse them with
    ``NARRATOR_KIND_CORRECTION``). The ``illustrate`` hints follow their beats' new indices (a
    dropped beat's hint goes with it)."""
    beats = data.get("beats")
    if not isinstance(beats, list) or not corrected(info.context, NARRATOR_KIND):
        return data, 0
    keep = [n for n, b in enumerate(beats) if not isinstance(b, dict) or b.get("kind") in allowed]
    return _kept(data, beats, keep)


def foreign_actor(beat: Any, actor_id: str | None) -> bool:
    """#1092: whether a character render's raw beat names an actor other than the rendering
    character (another cast member, the player or anyone else)."""
    if not isinstance(beat, dict):
        return False
    named = beat.get("actor_character_id")
    return named is not None and named != actor_id


def drop_foreign_beats(
    data: dict[str, Any], actor_id: str | None, info: ValidationInfo
) -> tuple[dict[str, Any], int]:
    """#1092: a character render's raw answer without its beats attributed to someone else,
    once their correction was sent in this call (``corrected``), and how many went; unchanged
    before that, or when no beat would be left (the validators refuse them with
    ``FOREIGN_ACTOR_CORRECTION``). The ``illustrate`` hints and the reactions' ``reacts_to``
    follow their beats' new indices (a dropped beat's hint or reaction goes with it)."""
    beats = data.get("beats")
    if not isinstance(beats, list) or not corrected(info.context, FOREIGN_ACTOR):
        return data, 0
    keep = [n for n, b in enumerate(beats) if not foreign_actor(b, actor_id)]
    return _kept(data, beats, keep)


def _kept(data: dict[str, Any], beats: list[Any], keep: list[int]) -> tuple[dict[str, Any], int]:
    """A raw answer with only the beats at ``keep`` (#1059, #1092), its ``illustrate`` hints
    and its reactions' ``reacts_to`` moved to the kept beats' new indices; unchanged when every
    beat or none would be kept."""
    if not keep or len(keep) == len(beats):
        return data, 0
    out = {**data, "beats": [beats[n] for n in keep]}
    moved = {old: new for new, old in enumerate(keep)}
    for key, field_ in (("illustrate", "beat_index"), ("reactions", "reacts_to")):
        items = data.get(key)
        if isinstance(items, list):
            out[key] = [
                {**h, field_: moved[h[field_]]}
                if isinstance(h, dict) and isinstance(h.get(field_), int)
                else h
                for h in items
                if not (isinstance(h, dict) and isinstance(h.get(field_), int))
                or h[field_] in moved
            ]
    return out, len(beats) - len(keep)


def clock_refusal(errors: Sequence[str], effects: Sequence[EffectDecl]) -> ValueError:
    """#996: the error a validator raises for ``errors``: ``correct_once``'s ``CLOCK_EFFECT``
    when one of ``effects`` changes the world clock (the other errors listed with it), else a
    plain ``ValueError``."""
    joined = "; ".join(errors)
    if any(clock_offence(e) for e in effects):
        return correct_once(CLOCK_EFFECT, joined)
    return ValueError(joined)


class CounterpartyDecl(_Strict):
    """A transfer's other side (#188): the State (one the story does not track is untracked)
    and its scope key, and its delta when it is not the negation of the effect's own."""

    state: str = Field(min_length=1, max_length=STATE_NAME_MAX)
    scope_key: str | None = Field(default=None, max_length=NAME_MAX)
    delta: int | float | None = None


class EffectDecl(_Strict):
    """One State effect a beat declares (#187; see the module docstring)."""

    kind: EffectKind = "change"
    state: str = Field(min_length=1, max_length=STATE_NAME_MAX)
    scope_key: str | None = Field(default=None, max_length=NAME_MAX)
    delta: int | float | None = None
    value: bool | int | float | str | None = None
    counterparty: CounterpartyDecl | None = None
    reason: str = Field(min_length=1, max_length=EFFECT_REASON_MAX)
    justification: str | None = Field(default=None, max_length=EFFECT_REASON_MAX)
    justified_by: int | None = Field(default=None, ge=0, le=64)
    consideration: str | None = Field(default=None, max_length=NAME_MAX)
    silent: bool | None = None
    contingency: Literal["unconditional", "reservation", "conditional"] | None = None
    prerequisites: list[Annotated[str, Field(max_length=CITE_MAX)]] | None = Field(
        default=None, max_length=MAX_CITES
    )
    minutes: int | None = Field(default=None, ge=0, le=MAX_SKIP_MINUTES)
    """#194: a ``time_advance``'s duration ("twenty minutes later": 20)."""
    to: str | None = Field(default=None, pattern=HHMM)
    """#194: a ``time_advance``'s target time of day (``"HH:MM"``), only when the clock's anchor
    fixes the time of day."""
    step: int | None = Field(default=None, ge=1, le=MAX_STEP_INDEX)
    """#194: the declared step a ``time_advance`` attaches to (``None``: its beat's step)."""
    event: str | None = Field(default=None, min_length=1, max_length=NAME_MAX)
    """#198: a ``reschedule``'s event, as the beat names it ("my dentist appointment")."""
    planned: str | None = Field(default=None, pattern=HHMM)
    """#198: a ``reschedule``'s new time of day (``"HH:MM"``)."""


def declared_of(effects: Sequence[EffectDecl]) -> tuple[DeclaredEffect, ...]:
    """A beat's validated State effects as Core takes them (``core.turns.beats.
    DeclaredEffect``); its time advances are ``advances_of``'s."""
    return tuple(
        DeclaredEffect(
            state=e.state,
            reason=e.reason.strip(),
            scope_key=e.scope_key,
            delta=e.delta,
            value=e.value,
            silent=bool(e.silent),
            kind=e.kind,
            counterparty=None
            if e.counterparty is None
            else (e.counterparty.state, e.counterparty.scope_key, e.counterparty.delta),
            justification=None if e.justification is None else e.justification.strip(),
            justified_by=e.justified_by,
            consideration=None if e.consideration is None else e.consideration.strip() or None,
            contingency=e.contingency,
            prerequisites=tuple(p.strip() for p in e.prerequisites or () if p.strip()),
        )
        for e in effects
        if e.kind not in CLOCK_EFFECTS
    )


def reschedules_of(effects: Sequence[EffectDecl]) -> tuple[DeclaredReschedule, ...]:
    """A beat's validated ``reschedule`` effects (#198; ``core.turns.beats
    .DeclaredReschedule``)."""
    return tuple(
        DeclaredReschedule(event=e.event or "", planned=e.planned or "", reason=e.reason.strip())
        for e in effects
        if e.kind == RESCHEDULE
    )


def advances_of(effects: Sequence[EffectDecl]) -> tuple[DeclaredAdvance, ...]:
    """A beat's validated ``time_advance`` effects (#194; ``core.turns.beats.
    DeclaredAdvance``)."""
    return tuple(
        DeclaredAdvance(reason=e.reason.strip(), minutes=e.minutes, to=e.to, step=e.step)
        for e in effects
        if e.kind == TIME_ADVANCE
    )


@dataclass(frozen=True, slots=True)
class TrackedState:
    """What a render's schema knows of one of the story's States (#187): its type, scope and
    visibility (``core.states.StateDefinition``'s); ``external`` whether an external provider
    owns it (#216: what a contingent effect's ``prerequisites`` may name)."""

    type: str
    scope: str
    visibility: str
    external: bool = False


def _value_fits(state_type: str, value: Any) -> bool:
    if state_type == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if state_type == "boolean":
        return isinstance(value, bool)
    return isinstance(value, str)


_ADVANCE_FIELDS = ("minutes", "to", "step")
"""A ``time_advance``'s own fields (#194): never a ``change``'s."""
_RESCHEDULE_FIELDS = ("event", "planned")
"""A ``reschedule``'s own fields (#198): never another kind's."""


def reschedule_errors(at: str, effect: EffectDecl, *, clock: str | None) -> list[str]:
    """The structural errors of one ``reschedule`` effect (#198, FR-CLOCK-19): it names the
    ``world_clock``, the ``event`` and its new ``planned`` time of day (``"HH:MM"``), with a
    reason, and nothing a ``change`` or a ``time_advance`` gives; the story must run the clock.
    Whether the speaker may change the event is the beat's statement's classification
    (``core.world_clock.schedule_statements``), not a structural error."""
    if clock is None:
        return [f"{at}: module clock is off: a render declares no reschedule"]
    errors: list[str] = []
    if effect.state != WORLD_CLOCK:
        errors.append(f"{at}.state: a reschedule names the world_clock")
    if effect.event is None:
        errors.append(f"{at}.event: a reschedule names the event")
    if effect.planned is None:
        errors.append(f"{at}.planned: a reschedule gives the new time of day")
    for name in (*_ADVANCE_FIELDS, "scope_key", "delta", "value", "counterparty", "silent"):
        if getattr(effect, name) is not None:
            errors.append(f"{at}.{name}: not a reschedule's")
    return errors


def advance_errors(
    at: str, effect: EffectDecl, *, clock: str | None, clock_fixed: bool
) -> list[str]:
    """The structural errors of one ``time_advance`` effect (#194, FR-CLOCK-7): it names the
    ``world_clock`` and gives ``minutes`` or a ``to`` (``"HH:MM"``, only when the clock's anchor
    fixes the time of day: else ``clock_unanchored``, and the render is asked for minutes),
    with a reason, and nothing a ``change`` gives; the story must run the clock."""
    if clock is None:
        return [f"{at}: module clock is off: a render declares no time advance"]
    errors: list[str] = []
    if effect.state != WORLD_CLOCK:
        errors.append(f"{at}.state: a time advance moves the world_clock")
    if (effect.minutes is None) == (effect.to is None):
        errors.append(f"{at}: a time advance gives minutes or a to time, one of them")
    if effect.to is not None and not clock_fixed:
        errors.append(
            f"{at}.to: clock_unanchored: the story has not fixed the time of day; give minutes"
        )
    for name in ("scope_key", "delta", "value", "counterparty", "silent", *_RESCHEDULE_FIELDS):
        if getattr(effect, name) is not None:
            errors.append(f"{at}.{name}: not a time advance's")
    return errors


def effect_errors(
    where: str,
    kind: str,
    effects: Sequence[EffectDecl],
    *,
    narrator: bool,
    states: Mapping[str, TrackedState],
    level: str | None,
    cast_ids: frozenset[str],
    clock: str | None = None,
    clock_fixed: bool = False,
    items: Callable[[str], bool] | None = None,
) -> list[str]:
    """The structural errors of one beat's ``effects`` (see the module docstring): codes and
    indices, never a State's name or a value (``details.structural_errors``). A
    ``time_advance`` is checked by ``advance_errors`` (#194) under the clock's level
    (``clock``); every other effect needs ``states.level`` ``on``."""
    if not effects:
        return []
    changes = [(m, e) for m, e in enumerate(effects) if e.kind not in CLOCK_EFFECTS]
    if changes and level != STATES_ON:
        return [
            f"{where}.effects: module states is {level or 'off'}: a render declares no State effect"
        ]
    if kind == "think":
        return [f"{where}.effects: a think changes nothing"]
    errors: list[str] = []
    for m, effect in enumerate(effects):
        if effect.kind == TIME_ADVANCE:
            for name in (*UNDELIVERED_EFFECT_FIELDS, *CONTINGENCY_FIELDS):
                if getattr(effect, name) is not None:
                    errors.append(f"{where}.effects.{m}.{name}: not a time advance's")
            errors += advance_errors(
                f"{where}.effects.{m}", effect, clock=clock, clock_fixed=clock_fixed
            )
        elif effect.kind == RESCHEDULE:
            for name in (*UNDELIVERED_EFFECT_FIELDS, *CONTINGENCY_FIELDS):
                if getattr(effect, name) is not None:
                    errors.append(f"{where}.effects.{m}.{name}: not a reschedule's")
            errors += reschedule_errors(f"{where}.effects.{m}", effect, clock=clock)
    for m, effect in changes:
        at = f"{where}.effects.{m}"
        for name in (*_ADVANCE_FIELDS, *_RESCHEDULE_FIELDS):
            if getattr(effect, name) is not None:
                errors.append(f"{at}.{name}: only a time advance's")
        if effect.kind not in DELIVERED_EFFECT_KINDS:
            errors.append(f"{at}.kind: only a change or a transfer is delivered")
        for name in UNDELIVERED_EFFECT_FIELDS:
            if getattr(effect, name) is not None:
                errors.append(f"{at}.{name}: not delivered yet")
        if not effect.reason.strip():
            errors.append(f"{at}.reason: empty")
        if clock_offence(effect):
            # #996: a time advance is how a render moves the clock (``clock_contract.j2``).
            errors.append(f"{at}.state: {CLOCK_CORRECTION} Declare a time_advance instead.")
            continue
        target = states.get(effect.state)
        if target is None:
            errors.append(f"{at}.state: not one of the story's States")
            continue
        if not narrator and target.visibility == "hidden":
            errors.append(f"{at}.state: a hidden State changes only through the narrator")
        if effect.delta is not None and effect.value is not None:
            errors.append(f"{at}: a delta or a value, not both")
        if effect.delta is not None and (target.type != "number" or isinstance(effect.delta, bool)):
            errors.append(f"{at}.delta: a delta applies to a number State")
        if effect.value is not None and not _value_fits(target.type, effect.value):
            errors.append(f"{at}.value: not a {target.type} value")
        if target.scope == "story" and effect.scope_key is not None:
            errors.append(f"{at}.scope_key: the State belongs to the story")
        if target.scope == "character":
            if effect.scope_key is None and narrator:
                errors.append(f"{at}.scope_key: name the character whose State it is")
            if effect.scope_key is not None and effect.scope_key not in cast_ids:
                errors.append(f"{at}.scope_key: not one of the story's characters")
        errors += _transfer_errors(at, effect, target, states=states, cast_ids=cast_ids)
        if (
            effect.consideration is not None
            and items is not None
            and not items(effect.consideration)
        ):
            # #630: an item the story has no entity for is a cheap structural retry, not a
            # refusal at the dry-run (``effect_unresolved``) that costs a repair.
            errors.append(f"{at}.consideration: names no item of the story")
        for n, cited in enumerate(effect.prerequisites or ()):
            found = states.get(cited.strip())
            if found is None or not found.external:
                errors.append(f"{at}.prerequisites.{n}: names no external value of the story")
    return errors


def _transfer_errors(
    at: str,
    effect: EffectDecl,
    target: TrackedState,
    *,
    states: Mapping[str, TrackedState],
    cast_ids: frozenset[str],
) -> list[str]:
    """#188 (FR-STATE-12): a transfer moves a number by a delta to or from its counterparty;
    a change names none. A counterparty the story tracks follows its State's scope."""
    other = effect.counterparty
    if effect.kind != "transfer":
        return [f"{at}.counterparty: only a transfer names a counterparty"] if other else []
    errors: list[str] = []
    if target.type != "number" or effect.delta is None:
        errors.append(f"{at}: a transfer moves a number State by a delta")
    if other is None:
        return [*errors, f"{at}.counterparty: a transfer names its counterparty"]
    if other.state == WORLD_CLOCK:
        return [*errors, f"{at}.counterparty.state: {CLOCK_CORRECTION}"]
    if isinstance(other.delta, bool):
        errors.append(f"{at}.counterparty.delta: a number")
    found = states.get(other.state)
    if found is None:
        return errors  # untracked: the State's authorization decides whether it may be named
    if found.type != "number":
        errors.append(f"{at}.counterparty.state: a transfer moves a number State")
    if found.scope == "story" and other.scope_key is not None:
        errors.append(f"{at}.counterparty.scope_key: the State belongs to the story")
    if found.scope == "character" and (other.scope_key is None or other.scope_key not in cast_ids):
        errors.append(f"{at}.counterparty.scope_key: name one of the story's characters")
    if other.state == effect.state and other.scope_key == effect.scope_key:
        errors.append(f"{at}.counterparty: a transfer moves value between two parties")
    return errors


class BeatDecl(_Strict):
    """One beat as a render returns it. The perception qualifiers (#161) are optional and
    explicit: ``addressee`` and ``manner`` (who it is visibly addressed to, how),
    ``whisper_to``/``aside`` (narrowing a ``say``), ``eavesdrop_by``/``remote_channel``
    (widening a ``say`` or a ``do``; ``partial_text`` the words an eavesdropper caught when
    the render limits them), ``language`` (a ``say``'s language code) and ``location`` (where
    a narration happens: a place's id or name). Character ids name the story's cast; one that
    does not, or a widening with no plausible path, is repaired at routing, not refused here."""

    model_config = ConfigDict(extra="forbid", frozen=True, json_schema_extra=_per_kind)

    kind: Kind
    text: str = Field(max_length=BEAT_TEXT_MAX)
    actor_character_id: str | None = None
    intent: IntentName | None = None
    propositions: list[PropositionSketch] = Field(default_factory=list, max_length=MAX_PROPOSITIONS)
    effects: list[EffectDecl] = Field(default_factory=list, max_length=MAX_EFFECTS)
    """#187 (FR-TURN-11): the beat's State effects (``EffectDecl``)."""
    visibility: VisibilityDecl | None = None
    hidden: HiddenDecl | None = None
    """#169: a ``latent``'s hidden commitment (``HiddenDecl``)."""
    holder: str | None = Field(default=None, max_length=NAME_MAX)
    """#169: a ``latent``'s canon is ``canon``'s; any other holder is refused (FR-EPI-8:
    ``viewpoint_cannot_assign_truth``)."""
    addressee: str | None = Field(default=None, max_length=NAME_MAX)
    manner: str | None = Field(default=None, max_length=QUALIFIER_TEXT_MAX)
    whisper_to: list[str] = Field(default_factory=list, max_length=MAX_NAMED)
    aside: bool = False
    eavesdrop_by: list[str] = Field(default_factory=list, max_length=MAX_NAMED)
    remote_channel: RemoteChannelDecl | None = None
    language: str | None = Field(default=None, min_length=1, max_length=LANGUAGE_MAX)
    partial_text: str | None = Field(default=None, max_length=BEAT_TEXT_MAX)
    location: str | None = Field(default=None, max_length=NAME_MAX)
    cites: list[Annotated[str, Field(min_length=1, max_length=CITE_MAX)]] = Field(
        default_factory=list, max_length=MAX_CITES
    )
    """A ``think``'s citations (#166, FR-TURN-8): the ids of the records (an event, a fact) a
    new belief it reasons from rests on. Checked, never trusted: a citation is confirmed only
    when it names the antecedent the engine's own search finds."""

    @field_validator("cites", mode="before")
    @classmethod
    def _cites_are_text(cls, value: Any) -> Any:
        """#528: a step number in a ``think``'s ``cites`` (the shape most of hosted Haiku's
        think-cite failures took) is named in the correction the retry sends, not left to the
        bare type error."""
        if isinstance(value, list) and any(
            isinstance(c, int) and not isinstance(c, bool) for c in value
        ):
            raise ValueError(
                "a think cites the text entries its steps cite, never a step number"
                " (copy those entries, or leave `cites` out)"
            )
        return value

    step: int | None = Field(default=None, ge=1, le=MAX_STEP_INDEX)
    """The ``act`` (or #194's ``time``) step that owns this ``say`` or ``do`` (#168,
    FR-TURN-12; ``None``: none)."""
    flashback: bool = False
    """#194 (FR-CLOCK-17): the beat recalls an earlier time. Its time expressions are not
    checked against the present, it gets no pacing increment and moves nothing."""

    def qualifiers_declared(self) -> list[str]:
        """The perception qualifiers this beat declares (#161)."""
        return [name for name in _QUALIFIER_FIELDS if getattr(self, name) not in (None, [], False)]


_QUALIFIER_FIELDS = (
    "addressee",
    "manner",
    "whisper_to",
    "aside",
    "eavesdrop_by",
    "remote_channel",
    "language",
    "partial_text",
    "location",
)


MAX_DECLARED_SALIENT = 5
"""The most salient spans one beat may declare (#1108)."""


class SalientDecl(_Strict):
    """A span a beat declares salient (#1108, ``commitment.salience = declared``), as
    ``salience_detection`` names one (``SalientQuote``, without the beat: it is the beat's own):
    the span's exact words, located in the beat's text by search, and the proposition it
    raises."""

    span: str = Field(min_length=1, max_length=SALIENCE_QUOTE_MAX)
    proposition_sketch: SalienceSketch


class SalientBeatDecl(BeatDecl):
    """A beat of a render that declares its salience (#1108): ``BeatDecl`` with the optional
    ``salient`` spans (an observable beat's; one on a ``think`` or a ``latent`` is ignored)."""

    salient: list[SalientDecl] = Field(default_factory=list, max_length=MAX_DECLARED_SALIENT)


SALIENCE_INSTRUCTION = (
    "Salience: when a `say`, `do` or `narration` beat draws attention to something the story "
    "must settle later (an unexplained event, an object singled out, something out of place, a "
    "threat, a clue, a question left hanging, an arrangement announced for later), list it in "
    "that beat's `salient` as `{span, proposition_sketch}`: `span` the beat's exact words that "
    "draw the attention, copied verbatim, and `proposition_sketch` the proposition it raises "
    '(`subject`, `relation`, `object`; "someone" or "something" for what is left unknown). '
    "Background texture (the room, the weather, small talk, routine actions) is never salient: "
    "leave `salient` out when nothing is. List in `characters` each figure the render singles "
    "out as a person who will matter (named or described, not among those present), by the "
    "words that name them."
)
"""#1108: the render's salience instruction (after the beat rules), sent only when the story's
``commitment.salience`` is ``declared`` (the schema then has the ``salient`` and ``characters``
fields)."""

OPENER_INSTRUCTION = (
    "Begin with one short, plain `say` or `do` that answers what was just said or done. Leave "
    "first mentions of anyone not in the scene, of who has or hands over what, and of amounts "
    "and times to the beats after it; this is about order only, so drop nothing and add nothing."
)
"""#1167 (ADR-259; NFR-PERF-9): the opener steer (after the beat rules), sent only in the first
primary's render of a progressive turn whose ``early_delivery`` resolves to ``lead``, the one
render whose clean leading beats commit before its extraction (ADR-258). Generation steering,
not a check: the lead rule, detection and verification are unchanged."""


def opener_for(first: bool, early: str | None) -> str:
    """#1167 (ADR-259), #1201: the opener steer a primary's render takes: ``OPENER_INSTRUCTION``
    only where a lead can be delivered early, the turn's first primary under ``early_delivery``
    ``lead`` (ADR-258) or ``stream`` (ADR-261: the same prompt); else none. A named function so
    ``MODEL_CALL_REVISION``'s guard hashes the gate with the steer."""
    if first and early in (EARLY_DELIVERY_LEAD, EARLY_DELIVERY_STREAM):
        return OPENER_INSTRUCTION
    return ""


StepKind = Literal["observe", "believe", "act", "time"]
ConfidenceName = Literal["unknown", "suspected", "believed", "known"]


_STEP_FIELDS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "observe": (("index", "kind", "proposition"), ("proposition",)),
    "believe": (("index", "kind", "cites", "proposition", "confidence"), ("proposition",)),
    "act": (("index", "kind", "cites", "proposition"), ()),
    "time": (("index", "kind"), ()),
}
"""#612: each step kind's fields and the ones it requires, ``_steps_structure``'s rules: only a
``believe`` declares a ``confidence``, an ``observe`` and a ``time`` cite nothing, a ``time``
names no proposition, an ``observe`` and a ``believe`` name one."""


def _per_step_kind(schema: dict[str, Any]) -> None:
    """A step's JSON Schema as one alternative per kind (#612, as ``_per_kind`` does for beats,
    #480), so constrained decoding cannot write the field a step kind may not declare (the
    validator still enforces it)."""
    properties: dict[str, Any] = schema["properties"]
    schema["anyOf"] = [
        {
            "type": "object",
            "properties": {
                **{name: properties[name] for name in fields},
                "kind": {**properties["kind"], "enum": [kind]},
            },
            "required": ["index", "kind", *required],
            "additionalProperties": False,
        }
        for kind, (fields, required) in _STEP_FIELDS.items()
    ]
    for key in ("properties", "required", "additionalProperties", "type"):
        schema.pop(key, None)


class StepDecl(_Strict):
    """One declared causal step of a character's render (#168, FR-TURN-12): ``observe`` (what
    the character perceives: a ``proposition``), ``believe`` (what it concludes: a
    ``proposition`` and ``cites``, the earlier steps (indices) or records (ids) it rests on),
    ``act`` (what it does: the ``say``/``do`` beats naming its index) or ``time`` (#194,
    FR-CLOCK-17: a step for timing alone, which cites nothing, writes no belief and owns the
    beats naming it like an ``act``; a time advance attaches to it). ``confidence`` is a
    ``believe``'s (``believed`` when left out)."""

    model_config = ConfigDict(extra="forbid", frozen=True, json_schema_extra=_per_step_kind)

    index: int = Field(ge=1, le=MAX_STEP_INDEX)
    kind: StepKind
    cites: list[int | Annotated[str, Field(min_length=1, max_length=CITE_MAX)]] = Field(
        default_factory=list, max_length=MAX_CITES
    )
    proposition: PropositionSketch | None = None
    confidence: ConfidenceName | None = None

    def step_cites(self) -> list[int]:
        """The earlier steps this step cites (indices)."""
        return [c for c in self.cites if isinstance(c, int)]

    def record_cites(self) -> list[str]:
        """The records this step cites (ids)."""
        return [c for c in self.cites if isinstance(c, str)]


_OWNING = frozenset({"act", "time"})
"""The step kinds that own beats (#168's ``act``, #194's ``time``)."""

_NO_STEPS_REMEDY = " (leave `step` out, or declare the `steps` it names)"
"""#612: every step refusal names its remedy in parentheses, so the correction a retry is sent
(a ``schema_error`` retry, at the call's own params since #685) can be acted on instead of
repeated."""


def _steps_structure(steps: Sequence[StepDecl], beats: Sequence[BeatDecl]) -> None:
    """The declared steps' structural rules (#168; see the module docstring): indices ``1..n``
    in order, a ``believe`` and an ``observe`` name a proposition, a step cites existing steps
    other than itself and never an ``act``, the step citations are acyclic, every beat's
    ``step`` names an ``act`` step, and a ``think``'s record citations are some step's."""
    if not steps:
        for n, beat in enumerate(beats):
            if beat.step is not None:
                raise ValueError(f"beats.{n}.step: the render declares no steps{_NO_STEPS_REMEDY}")
            for m, effect in enumerate(beat.effects):
                if effect.kind == TIME_ADVANCE and effect.step is not None:
                    where = f"beats.{n}.effects.{m}.step"
                    raise ValueError(f"{where}: the render declares no steps{_NO_STEPS_REMEDY}")
        return
    indices = [s.index for s in steps]
    if indices != list(range(1, len(steps) + 1)):
        raise ValueError(
            "steps: indices run 1..n in order, each once (number them 1, 2, 3 as listed)"
        )
    kinds = {s.index: s.kind for s in steps}
    for n, step in enumerate(steps):
        where = f"steps.{n}"
        if step.kind in ("observe", "believe") and step.proposition is None:
            raise ValueError(
                f"{where}.proposition: an {step.kind} step names its proposition"
                " (add `proposition`)"
            )
        if step.kind != "believe" and step.confidence is not None:
            raise ValueError(
                f"{where}.confidence: only a believe step declares a confidence"
                f" (leave it out of the {step.kind} step)"
            )
        if step.kind == "observe" and step.cites:
            raise ValueError(f"{where}.cites: an observe step cites nothing (leave `cites` out)")
        if step.kind == "time" and (step.cites or step.proposition is not None):
            raise ValueError(
                f"{where}: a time step cites nothing and names no proposition"
                " (leave `cites` and `proposition` out)"
            )
        for cited in step.step_cites():
            if cited == step.index:
                raise ValueError(
                    f"{where}.cites: a step cannot cite itself (cite only earlier steps)"
                )
            if cited not in kinds:
                raise ValueError(f"{where}.cites: no step {cited} (cite only declared steps)")
            if step.kind == "believe" and kinds[cited] in _OWNING:
                raise ValueError(
                    f"{where}.cites: a believe step never cites an act"
                    " (cite observe or believe steps, or record ids)"
                )
    graph = {s.index: s.step_cites() for s in steps}
    state: dict[int, int] = {}

    def visit(node: int) -> None:
        state[node] = 1
        for nxt in graph.get(node, []):
            if state.get(nxt) == 1:
                raise ValueError(
                    "steps.cites: the step citations form a cycle (cite only earlier steps)"
                )
            if state.get(nxt) is None:
                visit(nxt)
        state[node] = 2

    for node in graph:
        if state.get(node) is None:
            visit(node)
    for n, beat in enumerate(beats):
        if beat.step is not None and kinds.get(beat.step) not in _OWNING:
            named = kinds.get(beat.step)
            found = f"step {beat.step} is an {named} step" if named else f"no step {beat.step}"
            raise ValueError(
                f"beats.{n}.step: names no act step ({found}: declare the `act` step this beat"
                " carries out and name its index, or leave `step` out)"
            )
        for m, effect in enumerate(beat.effects):
            if effect.kind == TIME_ADVANCE and effect.step is not None and effect.step not in kinds:
                raise ValueError(
                    f"beats.{n}.effects.{m}.step: no step {effect.step}"
                    " (name a declared step, or leave `step` out)"
                )
    records = {c for s in steps for c in s.record_cites()}
    for n, beat in enumerate(beats):
        if beat.kind == "think" and beat.cites and not set(beat.cites) <= records:
            raise ValueError(
                f"beats.{n}.cites: disagrees with the steps' citations"
                " (a think cites only the record ids its steps cite: copy those text entries,"
                " never a step number, or leave `cites` out)"
            )


REACTION_TEXT_MAX = 300
MAX_REACTIONS = 6


class ReactionDecl(_Strict):
    """A reaction a character's render narrates for another present character (#176,
    FR-MULTI-9): the reactor's id, the reaction's text (observable only: a glance, a flinch),
    its kind (``nonverbal``; ``interjection`` for a brief remark, when the story allows it) and
    the beat it reacts to (``reacts_to``: the render's 0-based beat index; omitted: the beat just
    before). Checked against the reactor's viewpoint, never trusted (``orchestrator.structured.
    roles``)."""

    character_id: str = Field(min_length=1, max_length=NAME_MAX)
    text: str = Field(min_length=1, max_length=REACTION_TEXT_MAX)
    kind: Literal["nonverbal", "interjection"] = "nonverbal"
    reacts_to: int | None = Field(default=None, ge=0, le=MAX_STEP_INDEX)


class IntroductionDecl(_Strict):
    """A new character a render introduces: its name (or the descriptive phrase for an unnamed
    figure), its age when the render gave one, the range its clue implies and the clue."""

    name: str = Field(min_length=1, max_length=NAME_MAX)
    age: int | None = Field(default=None, ge=TRUE_AGE_MIN, le=TRUE_AGE_MAX)
    age_range: list[int] | None = None
    clue: str | None = Field(default=None, max_length=CLUE_MAX)

    @model_validator(mode="after")
    def _range(self) -> Self:
        if self.age_range is not None:
            if len(self.age_range) != 2:
                raise ValueError("age_range is [low, high]")
            low, high = self.age_range
            if not TRUE_AGE_MIN <= low <= high <= TRUE_AGE_MAX:
                raise ValueError("age_range is ordered and within 0 to 150")
            if self.age is not None and not low <= self.age <= high:
                raise ValueError("age is inside age_range")
        return self

    def bounds(self) -> tuple[int, int]:
        if self.age_range is not None:
            return self.age_range[0], self.age_range[1]
        return TRUE_AGE_MIN, TRUE_AGE_MAX


LATENT_HOLDER_REPAIRED = "latent_holder_repaired"
"""#750 degradation: a render's latent named a cast member as its ``holder``; the holder was
repaired to ``canon`` and the member added to the latent's ``visibility``."""


def cast_keys(cast_ids: frozenset[str], names: Mapping[str, str]) -> dict[str, str | None]:
    """#750: what a render may name a cast member by: its id, its name case-folded, or its
    first name when no other member's name starts with it (``None``: ambiguous, refused)."""
    keys: dict[str, str | None] = {}
    firsts: dict[str, str | None] = {}
    for cid, name in names.items():
        folded = " ".join(name.casefold().split())
        if not folded:
            continue
        keys[folded] = cid if keys.get(folded, cid) == cid else None
        first = folded.split()[0]
        firsts[first] = cid if firsts.get(first, cid) == cid else None
    for first, only in firsts.items():
        keys.setdefault(first, only)
    keys.update({cid: cid for cid in cast_ids})
    return keys


def resolve_cast(given: Any, keys: Mapping[str, str | None]) -> Any:
    """#750: ``given``'s cast id when it names one unambiguously, else ``given`` unchanged (the
    validator then refuses it)."""
    if not isinstance(given, str):
        return given
    exact = keys.get(given)
    if exact is not None:
        return exact
    return keys.get(" ".join(given.casefold().split())) or given


def cast_remedy(names: Mapping[str, str]) -> str:
    """#750: the remedy an unknown character's refusal carries: the cast, by id and name."""
    if not names:
        return ""
    named = ", ".join(f"{cid} ({name})" for cid, name in sorted(names.items()))
    return f" (name a cast member by id or full name: {named})"


def _resolved(items: Any, keys: Mapping[str, str | None]) -> Any:
    if not isinstance(items, list):
        return items
    out: list[Any] = []
    for item in items:
        found = resolve_cast(item, keys)
        if found not in out:
            out.append(found)
    return out


def _resolve_beat(beat: Any, keys: Mapping[str, str | None]) -> tuple[Any, int]:
    """#750: one raw beat with its knowers resolved, and 1 when its named holder was repaired."""
    if not isinstance(beat, dict) or not keys:
        return beat, 0
    fixed = dict(beat)
    visibility = fixed.get("visibility")
    if isinstance(visibility, dict) and "characters" in visibility:
        visibility = {**visibility, "characters": _resolved(visibility["characters"], keys)}
        fixed["visibility"] = visibility
    hidden = fixed.get("hidden")
    if isinstance(hidden, dict) and "noticers" in hidden:
        fixed["hidden"] = {**hidden, "noticers": _resolved(hidden["noticers"], keys)}
    holder = fixed.get("holder")
    if fixed.get("kind") != "latent" or not isinstance(holder, str) or holder == "canon":
        return fixed, 0
    member = resolve_cast(holder, keys)
    if member not in set(keys.values()) - {None}:
        return fixed, 0  # names no one: refused as viewpoint_cannot_assign_truth
    fixed["holder"] = "canon"
    scope = visibility.get("scope", "objective") if isinstance(visibility, dict) else None
    if visibility is None or scope == "objective":
        fixed["visibility"] = {"scope": "characters", "characters": [member]}
    elif isinstance(visibility, dict) and scope == "characters":
        named = visibility.get("characters")
        if isinstance(named, list) and member not in named:
            fixed["visibility"] = {**visibility, "characters": [*named, member]}
    return fixed, 1


def beat_errors(beat: BeatDecl, n: int, schema: type[RenderedBeats]) -> list[ValueError]:
    """#1172: the structural error of one beat, the ``n``-th (from 0) of a ``schema`` render
    (``render_schema``: its kinds, actor, player, cast and States), as the whole render's
    validation (``RenderedBeats._structure``) raises it; none when the beat is valid on its own.
    The rules run in order and stop at the first that fails (a later rule assumes the earlier
    ones hold), so the list holds one error at most. ``correct_once``'s errors
    (``NARRATOR_KIND``, ``FOREIGN_ACTOR``, ``CLOCK_EFFECT``) are among them. A streamed beat
    (``beat_stream``) is checked by it as it arrives; the rules over the whole render (at least
    one ``say`` or ``do``, or ``narration``; the beat count; ``introduces``, ``steps`` and
    ``reactions``) are ``_structure``'s alone."""
    narrator = schema.actor_id is None
    where = f"beats.{n}"
    if beat.kind not in schema.allowed:
        if narrator:
            # #1059: corrected once, then dropped (``drop_narrator_kinds``).
            return [
                correct_once(
                    NARRATOR_KIND,
                    f"{where}.kind: not a kind this render may return. {NARRATOR_KIND_CORRECTION}",
                )
            ]
        return [ValueError(f"{where}.kind: not a kind this render may return")]
    if not beat.text.strip():
        return [ValueError(f"{where}.text: empty")]
    if beat.actor_character_id is not None and (
        narrator
        or beat.actor_character_id != schema.actor_id
        or beat.actor_character_id == schema.player_id
    ):
        if not narrator:
            # #1092: corrected once, then dropped (``drop_foreign_beats``).
            return [
                correct_once(
                    FOREIGN_ACTOR,
                    f"{where}.actor_character_id: not the rendering character."
                    f" {FOREIGN_ACTOR_CORRECTION}",
                )
            ]
        return [ValueError(f"{where}.actor_character_id: not the rendering character")]
    if beat.intent is not None and beat.kind != "say":
        return [ValueError(f"{where}.intent: only a say declares an intent")]
    if beat.cites and beat.kind != "think":
        return [ValueError(f"{where}.cites: only a think cites a cause")]
    if beat.step is not None and beat.kind not in _ACTS:
        return [
            ValueError(
                f"{where}.step: only a say or a do belongs to an act step"
                f" (leave `step` out of a {beat.kind})"
            )
        ]
    if beat.visibility is not None:
        if beat.kind != "latent":
            return [ValueError(f"{where}.visibility: only a latent declares a scope")]
        scope = beat.visibility
        if scope.scope == "characters":
            if not scope.characters:
                return [ValueError(f"{where}.visibility: a characters scope names some")]
            if not set(scope.characters) <= schema.cast_ids:
                return [
                    ValueError(
                        f"{where}.visibility: an unknown character{cast_remedy(schema.cast_names)}"
                    )
                ]
        elif scope.characters:
            return [ValueError(f"{where}.visibility: only a characters scope names some")]
    if (beat.hidden is not None or beat.holder is not None) and beat.kind != "latent":
        return [ValueError(f"{where}.hidden: only a latent commits a hidden fact")]
    if beat.hidden is not None and not set(beat.hidden.noticers) <= schema.cast_ids:
        return [
            ValueError(
                f"{where}.hidden.noticers: an unknown character{cast_remedy(schema.cast_names)}"
            )
        ]
    if beat.holder is not None and beat.holder != "canon":
        return [
            ValueError(
                f"{where}.holder: viewpoint_cannot_assign_truth: a latent's truth is canon's "
                "(a character's view is a belief)"
            )
        ]
    found = effect_errors(
        where,
        beat.kind,
        beat.effects,
        narrator=narrator,
        states=schema.states,
        level=schema.states_level,
        cast_ids=schema.cast_ids,
        clock=schema.clock_level,
        clock_fixed=schema.clock_fixed,
        items=schema.items,
    )
    if found:
        return [clock_refusal(found, beat.effects)]
    for name in beat.qualifiers_declared():
        if beat.kind not in _SAY_ONLY[name]:
            return [ValueError(f"{where}.{name}: not a qualifier a {beat.kind} declares")]
    return []


class RenderedBeats(_Strict):
    """What one render returns (see the module docstring). Subclassed per render by
    ``render_schema``, which fixes the class variables below."""

    beats: list[BeatDecl]
    introduces: list[IntroductionDecl] = Field(default_factory=list, max_length=MAX_INTRODUCTIONS)
    steps: list[StepDecl] = Field(default_factory=list)
    """The render's declared causal steps (#168, FR-TURN-12; none when its beliefs do not change
    within it): a character's render only."""
    reactions: list[ReactionDecl] = Field(default_factory=list, max_length=MAX_REACTIONS)
    """#176 (FR-MULTI-9): the reactions this render narrates for other present characters (a
    character's render only)."""
    _latent_holder_repairs: int = PrivateAttr(default=0)
    _clock_drops: int = PrivateAttr(default=0)
    _kind_drops: int = PrivateAttr(default=0)
    _foreign_drops: int = PrivateAttr(default=0)

    actor_id: ClassVar[str | None] = None
    """The rendering character (``None``: the narrator's render)."""
    player_id: ClassVar[str | None] = None
    cast_ids: ClassVar[frozenset[str]] = frozenset()
    cast_names: ClassVar[Mapping[str, str]] = {}
    """#750: the cast's names by id (empty: ids alone resolve)."""
    allowed: ClassVar[frozenset[str]] = CHARACTER_KINDS
    limit: ClassVar[int] = 6
    states: ClassVar[Mapping[str, TrackedState]] = {}
    """#187: the story's States by name (what an effect may name)."""
    states_level: ClassVar[str | None] = None
    """#187: the story's ``states.level`` (``None``: off); effects need ``on``."""
    clock_level: ClassVar[str | None] = None
    """#194: the story's ``clock.level`` (``None``: off); a time advance needs the clock."""
    clock_fixed: ClassVar[bool] = False
    """#194: whether the clock's anchor fixes the time of day (a ``to`` advance needs it)."""
    items: ClassVar[Callable[[str], bool] | None] = None
    """#630: whether an effect's ``consideration`` names an entity of the story (``None``: not
    checked here)."""
    illustrates: ClassVar[bool] = False
    """#265 (FR-IMG-6): whether the schema has the optional ``illustrate`` hints (the story is
    ``auto``); otherwise an emitted ``illustrate`` is ignored, never validated."""
    declares_salience: ClassVar[bool] = False
    """#1108: whether the schema has the optional ``salient`` spans and ``characters`` (the
    story is ``commitment.salience = declared``)."""
    beat_type: ClassVar[type[BeatDecl]] = BeatDecl
    """#1172: the class of the schema's beats (``SalientBeatDecl`` when it declares salience),
    which a streamed beat is validated as before ``beat_errors`` checks it."""

    @model_validator(mode="before")
    @classmethod
    def _unasked_illustrate(cls, data: Any) -> Any:
        if not cls.illustrates and isinstance(data, dict) and "illustrate" in data:
            return {k: v for k, v in data.items() if k != "illustrate"}
        return data

    @model_validator(mode="wrap")
    @classmethod
    def _named(
        cls, data: Any, handler: ModelWrapValidatorHandler[Self], info: ValidationInfo
    ) -> Self:
        """#750: cast names to ids, and a latent's named holder repaired (module docstring).
        #996: a world-clock change dropped once its correction was sent. #1059: a narrator's beat
        of a kind it may not return dropped once its correction was sent. #1092: a character
        render's beat naming its actor by name gets the id; one attributed to someone else is
        dropped once its correction was sent."""
        repairs = drops = kinds = foreign = 0
        if cls.actor_id is None and isinstance(data, dict):
            data, kinds = drop_narrator_kinds(data, cls.allowed, info)
        if isinstance(data, dict) and isinstance(data.get("beats"), list):
            keys = cast_keys(cls.cast_ids, cls.cast_names)
            beats: list[Any] = []
            for beat in data["beats"]:
                fixed, repaired = _resolve_beat(beat, keys)
                if (
                    cls.actor_id is not None
                    and isinstance(fixed, dict)
                    and isinstance(fixed.get("actor_character_id"), str)
                ):
                    fixed = {
                        **fixed,
                        "actor_character_id": resolve_cast(fixed["actor_character_id"], keys),
                    }
                if isinstance(fixed, dict) and "effects" in fixed:
                    effects, dropped = drop_clock_effects(fixed["effects"], info)
                    if dropped:
                        fixed = {**fixed, "effects": effects}
                        drops += dropped
                beats.append(fixed)
                repairs += repaired
            data = {**data, "beats": beats}
            if cls.actor_id is not None:
                data, foreign = drop_foreign_beats(data, cls.actor_id, info)
        found = handler(data)
        found._latent_holder_repairs = repairs
        found._clock_drops = drops
        found._kind_drops = kinds
        found._foreign_drops = foreign
        return found

    @property
    def clock_effects_dropped(self) -> int:
        """#996: the world-clock changes dropped after their correction."""
        return self._clock_drops

    @property
    def foreign_beats_dropped(self) -> int:
        """#1092: the character render's beats attributed to someone else, dropped after their
        correction."""
        return self._foreign_drops

    @property
    def narrator_kinds_dropped(self) -> int:
        """#1059: the narrator's beats of a kind it may not return, dropped after their
        correction."""
        return self._kind_drops

    @property
    def latent_holder_repairs(self) -> int:
        """#750: the latent beats whose named holder was repaired to ``canon``."""
        return self._latent_holder_repairs

    def declared_characters(self) -> list[str]:
        """#1108: the render's declared ``characters`` (none when it was not asked)."""
        return [c.strip() for c in getattr(self, "characters", None) or () if c.strip()]

    def hints(self) -> list[Any]:
        """#265: the render's valid ``illustrate`` hints (none when it was not asked)."""
        return list(getattr(self, "illustrate", None) or ())

    @model_validator(mode="after")
    def _structure(self) -> Self:
        cls = type(self)
        narrator = cls.actor_id is None
        if not self.beats:
            raise ValueError("at least one beat")
        if len(self.beats) > cls.limit:
            raise ValueError(f"at most {cls.limit} beats")
        for n, beat in enumerate(self.beats):
            for error in beat_errors(beat, n, cls):
                raise error
        kinds = {b.kind for b in self.beats}
        if narrator and "narration" not in kinds:
            raise ValueError("beats: the narrator's render has a narration beat")
        if not narrator and not kinds & {"say", "do"}:
            raise ValueError("beats: a character's render has a say or a do beat")
        names = [i.name.strip().casefold() for i in self.introduces]
        if len(names) != len(set(names)) or not all(names):
            raise ValueError("introduces: each new character once, by name")
        if narrator and self.steps:
            raise ValueError("steps: only a character's render declares steps")
        if narrator and self.reactions:
            raise ValueError("reactions: only a character's render narrates reactions")
        for n, reaction in enumerate(self.reactions):
            if not reaction.text.strip():
                raise ValueError(f"reactions.{n}.text: empty")
        if len(self.steps) > cls.limit:
            raise ValueError(f"steps: at most {cls.limit} steps")
        _steps_structure(self.steps, self.beats)
        return self

    @classmethod
    def stub_example(cls, digest: str, messages: Sequence[Message]) -> dict[str, Any]:
        """The stub's default answer (FR-MODEL-11): see the module docstring."""
        del messages
        tag = digest[:12]
        if cls.actor_id is None:
            return {"beats": [{"kind": "narration", "text": f"[stub narration {tag}]"}]}
        return {
            "beats": [
                {"kind": "think", "text": f"[stub think {tag}]"},
                {"kind": "say", "text": f"[stub say {tag}]", "intent": "sincere"},
                {"kind": "do", "text": f"[stub do {tag}]"},
            ]
        }


def render_schema(
    *,
    actor_id: str | None,
    player_id: str | None,
    cast_ids: Sequence[str],
    max_beats: int,
    cast_names: Mapping[str, str] | None = None,
    states: Mapping[str, TrackedState] | None = None,
    states_level: str | None = None,
    clock_level: str | None = None,
    clock_fixed: bool = False,
    items: Callable[[str], bool] | None = None,
    illustrate: bool = False,
    declare_salience: bool = False,
) -> type[RenderedBeats]:
    """The beat schema of one render: a character's (``actor_id``) or the narrator's
    (``None``), with ``render.max_beats`` as the beats' ``max_items``; #187: the story's States
    and its ``states.level``, which its effects are validated against; #194: the clock's level
    and whether its anchor fixes the time of day, which its time advances are; #630: ``items``,
    whether an effect's ``consideration`` names an entity of the story; #265: ``illustrate``,
    the optional ``illustrate`` hints (``auto.IllustrateHints``: invalid entries dropped, never
    a structural failure); #750: ``cast_names``, the cast's names by id, which a latent's
    knowers may be given by; #1108: ``declare_salience``, the optional per-beat ``salient``
    spans and the render-level ``characters`` (``commitment.salience = declared``)."""
    name = "NarratorRender" if actor_id is None else "CharacterRender"
    extra: dict[str, Any] = {}
    if illustrate:
        extra["illustrate"] = (IllustrateHints, Field(default_factory=list))
    beat_decl: type[BeatDecl] = BeatDecl
    if declare_salience:
        beat_decl = SalientBeatDecl
        extra["characters"] = (
            list[Annotated[str, Field(min_length=1, max_length=NAME_MAX)]],
            Field(default_factory=list, max_length=SALIENCE_MAX_CHARACTERS),
        )
    model = create_model(
        name,
        __base__=RenderedBeats,
        beats=(Annotated[list[beat_decl], Field(min_length=1, max_length=max_beats)], ...),  # type: ignore[valid-type]
        steps=(Annotated[list[StepDecl], Field(max_length=max_beats)], Field(default_factory=list)),
        **extra,
    )
    model.illustrates = illustrate
    model.declares_salience = declare_salience
    model.beat_type = beat_decl
    model.actor_id = actor_id
    model.player_id = player_id
    model.cast_ids = frozenset(cast_ids)
    model.cast_names = {cid: n for cid, n in (cast_names or {}).items() if cid in model.cast_ids}
    model.allowed = NARRATOR_KINDS if actor_id is None else CHARACTER_KINDS
    model.limit = max_beats
    model.states = dict(states or {})
    model.states_level = states_level
    model.clock_level = clock_level
    model.clock_fixed = clock_fixed
    model.items = items
    return model


# -- the age repair ------------------------------------------------------------------------------


class AgeAnswer(_Strict):
    name: str = Field(min_length=1, max_length=NAME_MAX)
    age: int = Field(ge=TRUE_AGE_MIN, le=TRUE_AGE_MAX)


class AgeRepair(_Strict):
    """The age repair's answer: one age per introduced character, inside its bounds. Subclassed
    per call by ``age_schema``."""

    ages: list[AgeAnswer]

    expected: ClassVar[Mapping[str, tuple[int, int]]] = {}
    """Each character asked about (case-folded name) and the bounds its age must lie in."""
    asked: ClassVar[Mapping[str, str]] = {}
    """Each case-folded name as the prompt listed it (the retry names it so; #480)."""

    @model_validator(mode="after")
    def _answers(self) -> Self:
        cls = type(self)
        found = match_ages(list(cls.expected), [a.name for a in self.ages])
        if found.missing or found.ambiguous:
            raise feedback(found.correction(cls.asked, self.ages), found.public(len(cls.expected)))
        for key, n in found.matched.items():
            low, high = cls.expected[key]
            if not low <= self.ages[n].age <= high:
                name = cls.asked.get(key, key)
                raise feedback(
                    f"ages.{n}.age: {name!r} is {low} to {high} years old",
                    f"ages.{n}.age: outside the plausible range",
                )
        return self

    def resolved(self) -> dict[str, int]:
        """Each case-folded name asked about and its answered age (a validated answer)."""
        found = match_ages(list(type(self).expected), [a.name for a in self.ages])
        return {key: self.ages[n].age for key, n in found.matched.items()}

    @classmethod
    def stub_example(cls, digest: str, messages: Sequence[Message]) -> dict[str, Any]:
        del digest, messages
        return {
            "ages": [
                {"name": name, "age": min(max(DEFAULT_REPAIRED_AGE, low), high)}
                for name, (low, high) in cls.expected.items()
            ]
        }


def age_schema(expected: Mapping[str, tuple[int, int]]) -> type[AgeRepair]:
    """The age repair's answer type for ``expected``. Its JSON Schema (the one the model is sent)
    takes exactly one answer per name asked about, each that name as the prompt listed it and an
    age inside its bounds, so constrained decoding cannot answer for nobody or name someone else
    (as ``_per_kind`` does for beats). ``match_ages`` still validates the answer."""
    shown = {k.strip(): v for k, v in expected.items()}

    def closed(schema: dict[str, Any]) -> None:
        answers = [
            {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "enum": [name]},
                    "age": {
                        "type": "integer",
                        "minimum": max(low, TRUE_AGE_MIN),
                        "maximum": min(high, TRUE_AGE_MAX),
                    },
                },
                "required": ["name", "age"],
                "additionalProperties": False,
            }
            for name, (low, high) in shown.items()
        ]
        schema["properties"]["ages"] = {
            "type": "array",
            "items": {"anyOf": answers},
            "minItems": len(answers),
            "maxItems": len(answers),
        }
        schema.pop("$defs", None)

    model = create_model(
        "AgeRepairAnswer",
        __base__=AgeRepair,
        __cls_kwargs__={"json_schema_extra": closed},
    )
    model.expected = {k.casefold(): v for k, v in shown.items()}
    model.asked = {k.casefold(): k for k in shown}
    return model


_ARTICLES = frozenset({"the", "a", "an"})


def name_words(name: str) -> tuple[str, ...]:
    """A name's words for matching (#480): case-folded, punctuation dropped, without a leading
    article (``"The old man."`` → ``("old", "man")``)."""
    words = tuple(re.findall(r"\w+", name.casefold()))
    if len(words) > 1 and words[0] in _ARTICLES:
        return words[1:]
    return words


def _contains(outer: tuple[str, ...], inner: tuple[str, ...]) -> bool:
    size = len(inner)
    return bool(size) and any(outer[i : i + size] == inner for i in range(len(outer) - size + 1))


def _exact(key: str, given: str) -> bool:
    return given.strip().casefold() == key


def _same_words(key: str, given: str) -> bool:
    return bool(name_words(key)) and name_words(key) == name_words(given)


def _containing(key: str, given: str) -> bool:
    asked, answered = name_words(key), name_words(given)
    return _contains(asked, answered) or _contains(answered, asked)


_MATCH_RULES = (_exact, _same_words, _containing)
"""The age repair's name rules, strictest first: the exact case-folded name, the same words
(case, punctuation and a leading article aside), then one name's words inside the other's."""


@dataclass(frozen=True, slots=True)
class AgeMatch:
    """How an age repair's answers matched the names asked about (``match_ages``)."""

    matched: dict[str, int]
    """Each case-folded name asked about and the index of its answer."""
    missing: list[str]
    ambiguous: list[str]
    extra: list[int]
    """The answers no name asked about matched (ignored when nothing is missing)."""

    def correction(self, asked: Mapping[str, str], ages: Sequence[AgeAnswer]) -> str:
        """The retry's correction: the names asked about, then what was wrong, by name."""
        listed = ", ".join(repr(asked.get(k, k)) for k in asked) or "none"
        parts = [f"ages: answer once for each character asked about, copying its name: {listed}"]
        if self.missing:
            parts.append("no answer for " + ", ".join(repr(asked.get(k, k)) for k in self.missing))
        if self.ambiguous:
            parts.append(
                "more than one answer could be "
                + ", ".join(repr(asked.get(k, k)) for k in self.ambiguous)
            )
        if self.extra:
            parts.append("not asked about: " + ", ".join(repr(ages[n].name) for n in self.extra))
        return "; ".join(parts)

    def public(self, asked: int) -> str:
        """The content-free form of ``correction`` (counts, never names)."""
        return (
            f"ages: one answer for each character asked about, by name ({asked} asked about, "
            f"{len(self.missing)} missing, {len(self.ambiguous)} ambiguous, "
            f"{len(self.extra)} not asked about)"
        )


def match_ages(expected: Sequence[str], given: Sequence[str]) -> AgeMatch:
    """Each case-folded name in ``expected`` matched to one of the ``given`` answer names
    (#480). The rules (``_MATCH_RULES``) are tried strictest first; under each, a name takes an
    answer only when that answer is its one candidate and it is the answer's one candidate. Two
    candidates either way is ambiguous and never guessed. An answer no name takes is extra."""
    pending = list(expected)
    free = list(range(len(given)))
    matched: dict[str, int] = {}
    ambiguous: list[str] = []
    contested: set[int] = set()
    for rule in _MATCH_RULES:
        candidates = {key: [n for n in free if rule(key, given[n])] for key in pending}
        for key, found in candidates.items():
            if not found:
                continue  # perhaps under a looser rule
            pending.remove(key)
            if len(found) == 1 and sum(found[0] in c for c in candidates.values()) == 1:
                matched[key] = found[0]
            else:
                ambiguous.append(key)
                contested.update(found)
        free = [n for n in free if n not in matched.values() and n not in contested]
    return AgeMatch(matched, pending, ambiguous, free)


# -- the calls -----------------------------------------------------------------------------------


def render_params(base: ModelParams, max_tokens: int) -> ModelParams:
    """A beat render's parameters: the story's generation settings, ``max_tokens`` four times
    the Lite mapping, no stop sequence (the structure says who speaks)."""
    return ModelParams(
        temperature=base.temperature,
        top_p=base.top_p,
        max_tokens=max_tokens * RENDER_TOKEN_FACTOR,
    )


def length_chars(max_tokens: int) -> int:
    """The requested response length in characters (#464)."""
    return max_tokens * CHARS_PER_TOKEN


def length_line(max_tokens: int) -> str:
    """The render prompt's length target (#464): the beats the reader is shown, together."""
    words = max(10, round(max_tokens * WORDS_PER_TOKEN))
    return (
        f"Keep the beats the reader is shown to about {words} words in all; "
        "a short reply is better than a long one."
    )


def hold_length(
    render: RenderedBeats,
    max_chars: int,
    *,
    hidden: frozenset[str] = frozenset(),
    used: int = 0,
) -> tuple[RenderedBeats, int, int]:
    """The render held to the requested length (#464): its beats in order while the text the
    output viewpoint receives (every beat less the ``hidden`` kinds) fits in ``max_chars``
    after ``used`` (an earlier render's share); the first beat past it and every later one
    are dropped, as if the model had answered fewer. A character render always keeps
    its beats up to its first ``say`` or ``do`` (FR-TURN-1), a narrator's render its first beat.
    An introduction named only in a dropped beat is dropped with it. Answers the held render,
    the characters now used and how many beats were dropped."""
    narrator = type(render).actor_id is None
    kept: list[BeatDecl] = []
    acted = False
    for beat in render.beats:
        size = 0 if beat.kind in hidden else len(beat.text.strip())
        anchored = bool(kept) if narrator else acted
        if used + size > max_chars and anchored:
            break
        kept.append(beat)
        used += size
        acted = acted or beat.kind in ACTION_KINDS
    dropped = len(render.beats) - len(kept)
    if not dropped:
        return render, used, 0
    kept_text = " ".join(b.text for b in kept).casefold()
    gone_text = " ".join(b.text for b in render.beats[len(kept) :]).casefold()
    introduces = [
        d
        for d in render.introduces
        if (key := d.name.strip().casefold()) in kept_text or key not in gone_text
    ]
    log.debug("render: %d beats dropped past the requested length", dropped)
    held = render.model_copy(update={"beats": kept, "introduces": introduces})
    return held, used, dropped


async def render_beats(
    models: ModelAccessLayer,
    inputs: GenerationInputs,
    schema: type[RenderedBeats],
    *,
    variant: str,
    params: ModelParams,
    budget: TurnBudget,
) -> tuple[RenderedBeats, int]:
    """One render: its validated beats and how many structural failures were retried; 503
    ``model_unavailable`` (``invalid_structure``) when the retries are spent, or
    (``budget_exhausted``, #1092) when the budget could not afford the render at all."""
    failures: list[str] = []
    found = await models.structured_call(
        GENERATION.name,
        schema,
        inputs,
        params=params,
        budget=budget,
        variant=variant,
        failures=failures,
    )
    if isinstance(found, Uncertain):
        if found.reason == "budget_exhausted" and not failures:
            # #1092: no answer was judged, so this is the budget, not the model's structure.
            raise ModelUnavailable(GENERATION.name, RENDER_UNAFFORDED, attempts=found.attempts)
        raise _unavailable(INVALID_STRUCTURE, found, failures)
    log.debug("render: %d beats after %d structural retries", len(found.beats), len(failures))
    return found, len(failures)


def stream_beat(raw: Any, n: int, schema: type[RenderedBeats]) -> BeatDecl | None:
    """#1174: one streamed beat of a character render (#1172's ``BeatStream``), the ``n``-th
    (from 0), as the whole render's validation takes it: its NULs removed (``structured.parse``),
    its cast names resolved (``_named``: the knowers, a latent's named holder, the actor), then
    validated strictly as the schema's beat (``beat_type``) and by ``beat_errors``. ``None`` when
    it cannot be taken on its own: it is not valid, or ``_named`` would correct or drop it (a
    beat attributed to someone else, a world-clock change; a narrator's render never streams).
    The caller then stops streaming its lead; the whole reply's validation decides, as
    before."""
    if schema.actor_id is None or not isinstance(raw, dict):
        return None
    beat = without_nul(raw)
    keys = cast_keys(schema.cast_ids, schema.cast_names)
    fixed, _ = _resolve_beat(beat, keys)
    if isinstance(fixed.get("actor_character_id"), str):
        fixed = {**fixed, "actor_character_id": resolve_cast(fixed["actor_character_id"], keys)}
    if foreign_actor(fixed, schema.actor_id):
        return None
    effects = fixed.get("effects")
    if isinstance(effects, list) and any(_raw_offence(e) for e in effects):
        return None
    try:
        decl = schema.beat_type.model_validate_json(
            json.dumps(fixed), strict=True, context={CORRECTED: frozenset()}
        )
    except ValidationError:
        return None
    if beat_errors(decl, n, schema):
        return None
    return decl


type OnBeat = Callable[[Any, int], Awaitable[None]]
"""#1174: told each streamed beat as it completes (the raw object and its index from 0)."""
type OnRestart = Callable[[], Awaitable[None]]
"""#1174: told the attempt whose beats it was told could not be used, before the retry."""


@dataclass(slots=True)
class StreamMarks:
    """#1177 (ADR-261): when a streamed render's first text chunk came (``first_token``) and
    its current attempt's first beat completed (``first_beat``), on ``time.monotonic()``;
    ``None`` until then. Times only (invariant 3)."""

    first_token: float | None = None
    first_beat: float | None = None


async def render_beats_stream(
    models: ModelAccessLayer,
    inputs: GenerationInputs,
    schema: type[RenderedBeats],
    *,
    variant: str,
    params: ModelParams,
    budget: TurnBudget,
    on_beat: OnBeat,
    on_restart: OnRestart,
    received: list[Any] | None = None,
    marks: StreamMarks | None = None,
) -> tuple[RenderedBeats, int, StreamOutcome]:
    """#1174 (ADR-261): ``render_beats`` streamed: the same call, answer, retries and errors
    (``structured_stream``'s last item is what ``structured_call`` returns for the same
    answers), and how the last attempt came (``StreamOutcome``). Each beat of an attempt is
    handed to ``on_beat`` as its object closes (#1172's ``BeatStream``), once the next item
    shows the reply really streams: an endpoint that refuses ``stream`` sends its whole reply as
    one chunk and then a ``fallback`` end, and its beats are handed to no one (the render is
    then today's whole call, so the turn behaves as ``lead``). ``on_restart`` is told before a
    structured retry, and the failed attempt's held beats are dropped. A reply the parser does
    not stream (fenced, ``beats`` not first) hands over nothing early. ``received`` (#1176), when
    given, holds every complete beat of the current attempt as received (raw), the held ones
    too: what a stream cut, or ``on_restart`` raising, leaves the caller (reset after
    ``on_restart`` returns). ``marks`` (#1177), when given, records when the first chunk came
    and when the current attempt's first beat completed (a retry's beats start again). The
    stream is closed when
    the consumer stops (``aclosing``), so an error ``on_beat`` raises leaves one cancelled call
    record. Logs no text (invariant 3)."""
    failures: list[str] = []
    _, payload, base = models.prepare(GENERATION.name, inputs, variant=variant)
    parser = BeatStream()
    told = 0
    """How many beats of the attempt ``on_beat`` was told."""
    pending: list[dict[str, Any]] = []
    """The beats the last chunk completed, held until the next item."""
    found: Streamed[RenderedBeats] | None = None

    async def tell() -> None:
        nonlocal told
        ready = list(pending)
        pending.clear()
        for raw in ready:
            await on_beat(raw, told)
            told += 1

    source = structured_stream(
        models,
        GENERATION.name,
        schema,
        base,
        params=params,
        budget=budget,
        failures=failures,
        fields=payload_fields(payload),
    )
    async with aclosing(source):
        async for item in source:
            if isinstance(item, Streamed):
                found = item
                if item.stream == "used":
                    await tell()
            elif isinstance(item, Restart):
                await on_restart()
                parser, told = BeatStream(), 0
                pending.clear()
                if received is not None:
                    received.clear()
                if marks is not None:
                    marks.first_beat = None
            else:
                if marks is not None and marks.first_token is None:
                    marks.first_token = time.monotonic()
                await tell()
                completed = parser.feed(item)
                if completed and marks is not None and marks.first_beat is None:
                    marks.first_beat = time.monotonic()
                pending.extend(completed)
                if received is not None:
                    received.extend(completed)
    result = None if found is None else found.result
    if found is None or result is None or isinstance(result, Uncertain):
        uncertain = result if isinstance(result, Uncertain) else Uncertain("schema_error", 0)
        if uncertain.reason == "budget_exhausted" and not failures:
            raise ModelUnavailable(GENERATION.name, RENDER_UNAFFORDED, attempts=uncertain.attempts)
        raise _unavailable(INVALID_STRUCTURE, uncertain, failures)
    log.debug(
        "render: %d beats after %d structural retries (streamed)", len(result.beats), len(failures)
    )
    return result, len(failures), found.stream


async def repair_ages(
    models: ModelAccessLayer,
    inputs: GenerationInputs,
    expected: Mapping[str, tuple[int, int]],
    *,
    params: ModelParams,
    budget: TurnBudget,
) -> dict[str, int]:
    """The age repair (see the module docstring): each case-folded name's age."""
    failures: list[str] = []
    schema = age_schema(expected)
    found = await models.structured_call(
        GENERATION.name,
        schema,
        inputs,
        params=params.merged(ModelParams(temperature=0.0)),
        budget=budget,
        variant=AGE_REPAIR,
        failures=failures,
    )
    if isinstance(found, Uncertain):
        raise _unavailable(AGE_UNREPAIRED, found, failures)
    return found.resolved()


def _unavailable(reason: str, found: Uncertain, failures: Sequence[str]) -> ModelUnavailable:
    error = ModelUnavailable(GENERATION.name, reason, attempts=found.attempts)
    error.details["structural_errors"] = list(failures) or [found.reason]
    return error


STRUCTURAL_CODE_MAX = 120
"""#1092: the longest structural error code kept (``structural_codes``)."""
_PATH = re.compile(r"^[A-Za-z0-9_.\[\]-]+$")
_NOISE = ("the object: ", "Value error, ")


def structural_codes(failures: Sequence[str]) -> list[str]:
    """#1092 (invariant 3): a failed render's structural errors as content-free codes, each
    ``<JSON path>: <rule>`` (or the rule alone), once each in order: the rule is the error's
    first sentence, cut before any quote or parenthesis (a remedy naming the cast, an input
    value), so no generated text and no story content survives. ``turn_report`` and the warning
    log line carry these, never the errors themselves."""
    found: list[str] = []
    for failure in failures:
        for part in failure.split("; "):
            text = part.strip()
            for noise in _NOISE:
                text = text.removeprefix(noise)
            path, sep, rule = text.partition(": ")
            if not sep or not _PATH.match(path):
                path, rule = "", text
            rule = re.split(r"\s[\"']|\(|\. ", rule, maxsplit=1)[0].strip().rstrip(".,:;")
            code = f"{path}: {rule}" if path and rule else path or rule
            code = code[:STRUCTURAL_CODE_MAX]
            if code and code not in found:
                found.append(code)
    return found


def failure_record(error: ModelUnavailable, render: str | None) -> dict[str, Any]:
    """#1092: what a render that never validated records (``turn_report.structure_failures``,
    a failed turn's ``turn_report.failure``): the render (a character id, ``narrator``), the
    reason, the attempts and the content-free ``structural_codes``."""
    details = error.details
    return {
        "render": render,
        "reason": error.reason,
        "attempts": details.get("attempts"),
        "structural_errors": structural_codes(
            [str(e) for e in details.get("structural_errors") or ()]
        ),
    }


__all__ = [
    "AGE_REPAIR",
    "AGE_UNREPAIRED",
    "CLOCK_CORRECTION",
    "CLOCK_EFFECT",
    "CLOCK_EFFECT_DROPPED",
    "FOREIGN_ACTOR",
    "FOREIGN_ACTOR_CORRECTION",
    "FOREIGN_BEAT_DROPPED",
    "INVALID_STRUCTURE",
    "LATENT_HOLDER_REPAIRED",
    "NARRATOR",
    "NARRATOR_KIND",
    "NARRATOR_KIND_CORRECTION",
    "NARRATOR_KIND_DROPPED",
    "OPENER_INSTRUCTION",
    "RENDER_INVALID_STRUCTURE",
    "RENDER_TOKEN_FACTOR",
    "RENDER_UNAFFORDED",
    "SALIENCE_INSTRUCTION",
    "STRUCTURED",
    "AgeMatch",
    "AgeRepair",
    "AttributionDecl",
    "BeatDecl",
    "EffectDecl",
    "IntroductionDecl",
    "PropositionSketch",
    "RenderedBeats",
    "SalientBeatDecl",
    "SalientDecl",
    "StepDecl",
    "StreamMarks",
    "TrackedState",
    "VisibilityDecl",
    "age_schema",
    "cast_keys",
    "cast_remedy",
    "changes_clock",
    "clock_offence",
    "clock_refusal",
    "drop_clock_effects",
    "drop_foreign_beats",
    "drop_narrator_kinds",
    "effect_errors",
    "failure_record",
    "foreign_actor",
    "hold_length",
    "length_chars",
    "length_line",
    "match_ages",
    "name_words",
    "opener_for",
    "render_beats",
    "render_beats_stream",
    "render_params",
    "render_schema",
    "repair_ages",
    "resolve_cast",
    "stream_beat",
    "structural_codes",
]
