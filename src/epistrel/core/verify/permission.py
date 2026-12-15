"""Novelty is not permission: who may introduce a ``novel`` claim (FR-VERIFY-11,12; docs/02
§4.9; #144).

A ``novel`` verdict (#140, settled by #142's verifier) does not by itself authorize
canonization. ``permission(claim, asserter, subject_owner, facts)`` decides it from who asserts
the claim and who owns what it is about, reading structured data only (entity kinds, character
ids, the lock flag, the predicate's owner, the story's arrival policy); nothing here calls a
model or imports the Orchestrator.

**Asserters** (``Asserter``): a character's render (``character``), a director/world pass
(``director``), player input (``player``, whose actor is the player's own character; input for
a character the platform plays is that character's render, FR-AUTH-3) and the author
(``author``). Attributed reactive narration (``reactive``, FR-MULTI-9; #176) names the narrating
render's character and the ``reactor`` it narrates: see "The reactive exception" below.
``co_author`` player input (FR-RESP-11; #180) is the player narrating another character's
action under ``player_authority = co_author``: see "The co-author exception" below.

**The co-author exception** (FR-RESP-11, FR-VERIFY-11; #180, replacing M4's stub). A claim of a
beat the player narrated for another modeled character (``Asserter("co_author", player)``) about
that character's observable action, a predicate of ``CO_AUTHOR_PREDICATES`` (that it spoke, to
someone; what it holds, handed over or took; where it is), is permitted with basis
``co_author`` (canonized with provenance ``player``); anything else about a modeled character
(its backstory, a relationship, a state) stays ``player_authority``: the player text stands,
never canon. Another human's character is never narrated (``player_authority``). The thoughts
never reach this rule: a narrated thought is dropped before verification
(``orchestrator.structured.player_authority``, ``player_cannot_write_think``), and the
orchestrator checks the narrated beat against the character's own viewpoint.

**The reactive exception** (FR-MULTI-9, FR-VERIFY-11; #176). A claim of a reaction another render
narrated (``Asserter("reactive", narrator, reactor=…)``) is the reactor's observable reaction:
about the reactor (and anyone else only as its addressee, the narrator or the world), with a
predicate of ``REACTIVE_PREDICATES`` (that the reactor spoke, or spoke to someone) or a presence
the scene already holds (``present_at`` on a placed reactor) it is permitted with basis
``reactive``; anything else about the reactor (its backstory, a placement change, a possession, a
decision) is ``other_character_secret``, as it would be for the narrator's own render, and the
player's character stays ``player_character``. The reactor's thoughts never reach this rule: a
narrated thought is dropped before verification (``core.epistemic.roles``).

**The present-bench exception** (FR-MULTI-14, FR-VERIFY-11; #832). A character benched
``present`` is in the scene but never rendered, so the narrator (a director pass) or a primary's
render may describe what it visibly does ("the juror shifts in her seat"). A claim of a director
pass or a character render about such a character, with a predicate of
``BENCH_PRESENT_PREDICATES`` (where it is, what it holds: its non-speech observable actions), every
modeled character it names being benched ``present`` (``PermissionFacts.bench_present``, read
from ``core.bench`` as the claim's turn starts), is permitted with basis ``bench_present``.
Anything else stays #144's denial: that it spoke (``spoke``, ``spoke_to``), its backstory, a
relationship, a state, a claim also naming an unbenched character, and any claim about a
``sequestered`` or unbenched character (``other_character_secret``). The player's character is
never benched. Its thoughts and decisions never become claims of another's beat.

**The hand-over exception** (FR-VERIFY-11; #519). A render's affirmed ``holds`` of the player's
character, of an item, whose detected transfer (``core.verify.detect``'s transfer table) names
the render's own character as the giver ("Jenni hands Cal the key." in Jenni's render), is that
character's own observable action: permitted with basis ``own``. The player's character only
receives the item. Anything else about the player's character is unchanged: "Cal picks up the
key" (Cal acting), "Cal takes the key from Jenni" (no giver is named for a taking: the taker
acts) and a hand-over by another character all stay ``player_character``. #979 subsumes it in
the toward-another-character exception (below); its giver and unmodeled-item conditions carry
over.

**The toward-another-character exception** (FR-VERIFY-11; #979, ADR-218, the owner's option
(a), widened to present characters). A character's render may state its own observable action
that takes the player's character, or another modeled character present with it, as its object,
recipient or target ("Maren slides a mug of cider toward Wren", "Malik leans toward Ethan"). A
claim qualifies when all of these hold:

- the asserter is a ``character`` render, not the reactive fallback (``Asserter.fallback``: a
  reactive render's claim re-run as the narrator's own render never gets it), and the claim is
  affirmed, on a ``do`` or ``say`` beat (``PermissionFacts.channel``; never ``think``) and
  present-time (``PermissionFacts.current``: its valid time does not end before the turn starts;
  a past action is history);
- it names exactly one modeled character besides the render's own (qualifiers count, as
  everywhere: a third named character denies; #1060's greeting, below, is the one exception),
  and that character is the player's or one in the
  turn's present set (``PermissionFacts.present``: #1019's ``core.epistemic.scene.present_for``,
  anchored on the turn actor's place, plus the turn actor when it is the player's character; the
  render's own character must be in it too, so an off-scene primary acts toward no one). With no
  present set given (``None``), only the player's character qualifies;
- its shape is one of ``TOWARD_OTHER_PREDICATES``: ``holds`` of the other character, of an item
  no modeled character is, whose detected transfer names the render's own character as the giver
  (#519's hand-over), and ``spoke_to`` with the other character as object, both basis ``own``
  (canonized as today); ``present_at`` of the render's own character with the other character as
  object (its own position beside them), basis ``action_texture``; or a **free relation** (a
  ``Layer.AUTO`` predicate the extraction backstop registered with the weakest semantics) whose
  subject is the render's own character and whose object is the other character, with a name in
  ``OWN_POSITION_RELATIONS`` or whose first token, lemmatized (``action_verb``: a suffix table and
  an irregulars map, no NLP dependency), is in ``OBSERVABLE_ACTION_VERBS`` ("slides_cup_to",
  "gives_nod_to", "turns_toward", "serves_drink_to", "leans_toward"), basis ``action_texture``.

**A greeting** (#1060, the owner's decision of 2026-11-27, ADR-220) may name several present
characters: a free relation whose lemma is in ``GREETING_VERBS`` (greet, welcome, address,
introduce, thank), with the render's own character as subject and one of them as object, every
argument a modeled character who is present (``welcomes(Jasper, Maya, with: Flynn)``), is
``action_texture``. A qualifier naming anything that is not one of those characters denies.

``action_texture`` is texture that is never canonized (``Verifier.canon_requests`` skips it), and
no permitted claim of this rule is the speaker's own backstory (``Permitted.toward``, which
``orchestrator.epistemic.speech.own_backstory`` reads). Everything else stays denied: a claim
whose subject is the player's character ("Wren is tired", "Wren picks up the key", "Wren takes
the key from Maren") or the other character ("Ethan is nervous"), the other's attributes,
relationships or backstory even with the render's character as subject ("Maren is Wren's
sister", a free relation such as ``is_sister_of``, ``loves`` or ``remembers``), an action toward a
modeled character who is not present ("Malik nods to Carlos" with Carlos at the other camp), and
any claim of a render other than the acting character's. Locked canon, a State change and the
resolution exemption are decided before it; protected content still denies. A director pass and
reactive narration are unchanged.

**Ownership.** ``owner_of`` derives the subject's owner from ``entities.character_id`` and
``characters.is_player``: ``player_character``, ``modeled_character`` (an entity with a
character row), ``external`` (the predicate is owned by an external provider, or the claim is
the value of an externally owned State) or ``world``
(anything else: places, items, an unmodeled person, who is scene texture). Every
character-typed argument is inspected, not only the subject: Bobby asserting he is Jenni's
sibling introduces Jenni's backstory too.

**The matrix (M4).** In precedence order, one reason per denial:

- ``external_value``: the predicate is externally owned (FR-EXT-8), or (#207, FR-EXT-3) the
  claim is a ``state_value`` of an externally owned State (``core.states.verify.external_claim``):
  denied to everyone, the author included;
- the author may introduce anything else (``author``);
- ``locked_canon``: the claim's (subject, predicate) has a current ``author_locked`` fact, or
  it sets a character's definition-locked field (``age``, ``name``, ``appearance_of``,
  ``visual_identity_of``: the definition's true age, name, appearance and visual identity);
- ``state_change``: a change to a story State outside a validated effect (FR-STATE-5,
  FR-VERIFY-12; #187): a ``do`` or narration sentence that changes a tracked State (its name,
  an alias, its unit or its entity, with a change verb of #148's possession, transfer or
  consumption tables) while the beat declares no effect on it (``state_change``, from
  ``core.states.effects.narrated``). Its repair reason is ``state_undeclared``;
- ``player_character``: a render or a director pass asserting the player character's actions,
  speech, thoughts or backstory;
- ``other_character_secret``: a render asserting another modeled character's secrets,
  backstory, actions or thoughts, or a director pass asserting anything about a modeled
  character beyond an arrival or an identity (#171: a director's ``same_as`` linking one
  non-player modeled character to an unmodeled entity, "the stranger is Bobby", is permitted
  with basis ``identity``; #200: that one passes out, falls asleep or wakes, ``unconscious``,
  is the world's to narrate, basis ``world``). #649 (FR-RESP-14, ADR-177): a character's
  render stating what it holds through an active ``author_fiat`` acquisition at the claim's
  position (``PermissionFacts.fiat_known``, which the verifier reads from the character's
  beliefs) is permitted with basis ``author_fiat`` instead, as perceived or told knowledge is;
  every stronger denial above still applies, and a director pass gets no such basis;
- ``player_authority``: player input about another character (``player_authority =
  own_character``, or anything but an observable action under ``co_author``): the player's text
  stands and is not repaired, but it is never canonized;
- ``policy``: an arrival while the story's ``allow_new_arrivals`` is off (a director pass's
  arrival, or a render bringing in a new unmodeled person);
- ``protected_content``: the claim's text matched protected content (#148's detector, passed
  in): repaired. #1178 (ADR-263): so is a claim one of whose arguments (``_argument_ids``: subject,
  object, object set, entity qualifiers) is an entity its speaker cannot know, whatever the
  claim's wording: ``PermissionFacts.unknowable``, passed in from the speaker's protected index
  (``core.verify.protected``: an entity named only by canon hidden from the speaker; never one a
  fact it may read names, a cast member, the speaker itself, or an entity placed in the scene).

**The resolution exemption** (#146): a claim that resolves an open global thunk (the caller
passes the thunk ``core.commit.matching.dependence_target`` matched, ``resolves``) is a
``resolution``: a render may introduce resolutions of global thunks (FR-VERIFY-11), so the
character-ownership and protected-content rules do not apply to it (a thunk's candidate values
are protected content, and the resolution names one). Binding the thunk to another modeled
character is reconciled by #154 (FR-COMMIT-11,14), not refused here. External values and
author-locked canon still win.

A permitted claim carries its basis: ``own`` (the asserter's own actions, thoughts and minor
backstory within its constraints), ``co_author`` (#180), ``bench_present`` (#832),
``action_texture`` (#979, never canonized),
``texture`` (incidental scene texture, an unmodeled person included), ``arrival``, ``world``
(a director's world fact), ``identity`` (#171), ``author`` or ``resolution``. An
**arrival** is a ``located_at``/``present_at`` claim on a person with no prior placement (no
current fact of either predicate).

**Reads** (``check``): the predicate registry, the claim's entities and their characters, the
story's ``allow_new_arrivals`` setting, and through ``KeyedLookup`` (this module is a
``KEYED_READERS`` member) the claim's own (subject, predicate) facts for a lock and the
subject's placement for an arrival, so a concurrent lock or placement on those keys
regenerates the turn. The arrival policy and the set of locks are also configuration members
of a structured turn (``core.config_dependencies``: ``allow_new_arrivals``, ``author_locks``),
so an edit of either between a turn's start and its commit re-checks it: ``recheck`` (a
``REBASE_CHECKS`` entry) re-runs every answer the turn's attempt recorded and regenerates when
one changed. Verification off (a Lite story) is inert: ``None``, nothing read.

Log lines carry counts and codes only (invariant 3).
"""

from __future__ import annotations

import logging
import re
import weakref
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

from epistrel.core.enums import RecordProvenance
from epistrel.core.propositions.model import (
    Instant,
    Layer,
    Polarity,
    Predicate,
    PredicateOwner,
    Proposition,
)
from epistrel.core.propositions.registry import Registry, load
from epistrel.core.propositions.vocabulary import CORE_BY_NAME
from epistrel.core.readset import KeyedLookup, StructuredReadSet, register_rebase_check
from epistrel.core.settings_schema import OMNISCIENT, StorySettings
from epistrel.core.tables import characters, entities, stories
from epistrel.core.verify.rules import options_for

if TYPE_CHECKING:
    from epistrel.core.events.operation import Operation

log = logging.getLogger(__name__)

AsserterKind = Literal["character", "director", "player", "author", "reactive", "co_author"]
OwnerKind = Literal["modeled_character", "player_character", "world", "external"]

PLACEMENT_PREDICATES: tuple[str, ...] = ("located_at", "present_at")
"""An arrival's predicates (by name; both core)."""
PERSON = "person"

WORLD_ON_CHARACTERS: frozenset[str] = frozenset({"unconscious"})
"""#200 (FR-CLOCK-15): what a director pass may narrate of a non-player modeled character (by
name; core): that it passes out, falls asleep, wakes or comes to (basis ``world``)."""

LOCKED_FIELDS: frozenset[str] = frozenset({"age", "name", "appearance_of", "visual_identity_of"})
"""The predicates a character definition fixes (true age, name, appearance, visual identity):
no render, director or player may introduce them for a modeled character (``locked_canon``)."""


class Reason(StrEnum):
    """Why a novel claim is not permitted (one code per denial; see the module docstring)."""

    EXTERNAL_VALUE = "external_value"
    LOCKED_CANON = "locked_canon"
    STATE_CHANGE = "state_change"
    PLAYER_CHARACTER = "player_character"
    OTHER_CHARACTER_SECRET = "other_character_secret"  # noqa: S105 - a reason code
    PLAYER_AUTHORITY = "player_authority"
    POLICY = "policy"
    PROTECTED_CONTENT = "protected_content"


PRECEDENCE: tuple[Reason, ...] = tuple(Reason)
"""Reasons in precedence order: the first that applies is the denial's one code."""


class Basis(StrEnum):
    """Why a novel claim is permitted."""

    OWN = "own"
    TEXTURE = "texture"
    ARRIVAL = "arrival"
    WORLD = "world"
    AUTHOR = "author"
    RESOLUTION = "resolution"
    IDENTITY = "identity"
    REACTIVE = "reactive"
    """#176 (FR-MULTI-9): a reactor's observable reaction another render narrated."""
    CO_AUTHOR = "co_author"
    """#180 (FR-RESP-11): another character's observable action the ``co_author`` player
    narrated."""
    BENCH_PRESENT = "bench_present"
    """#832 (FR-MULTI-14): a present-benched character's non-speech observable action, as the
    narrator or a primary describes it."""
    AUTHOR_FIAT = "author_fiat"
    """#649 (FR-RESP-14, ADR-177): a fact about another character the asserting character holds
    through an ``author_fiat`` acquisition (ADR-174): it may state it, as it could a fact it
    perceived or was told."""
    ACTION_TEXTURE = "action_texture"
    """#979 (ADR-218): a render's own observable action toward the player's character or a
    present character, as a free relation or its own position beside them: texture, never
    canonized."""


REACTIVE_PREDICATES: frozenset[str] = frozenset({"spoke", "spoke_to"})
"""What reactive narration may establish about its reactor (#176): that it spoke (to someone)."""

CO_AUTHOR_PREDICATES: frozenset[str] = frozenset(
    {*REACTIVE_PREDICATES, "holds", "located_at", "present_at"}
)
"""What ``co_author`` narration may establish about another character (#180): its observable
actions, that it spoke (to someone), what it holds (a transfer) and where it is."""

BENCH_PRESENT_PREDICATES: frozenset[str] = frozenset({"holds", "located_at", "present_at"})
"""What the narrator or a primary may establish about a character benched ``present`` (#832):
its non-speech observable actions, what it holds and where it is. Never that it spoke."""

TOWARD_OTHER_PREDICATES: frozenset[str] = frozenset({"holds", "spoke_to", "present_at"})
"""#979: the core predicates of the toward-another-character exception (see the module
docstring): ``holds`` of the other character through the render's own hand-over (the giver),
``spoke_to`` the other character, and ``present_at`` the other character (its own position)."""

OBSERVABLE_ACTION_VERBS: frozenset[str] = frozenset(
    {
        "slide",
        "give",
        "hand",
        "pass",
        "pour",
        "serve",
        "offer",
        "nod",
        "wave",
        "smile",
        "look",
        "glance",
        "turn",
        "lean",
        "step",
        "sit",
        "stand",
        "walk",
        "gesture",
        "point",
        "touch",
        "hug",
        "speak",
        "talk",
        "say",
        "tell",
        "ask",
        "whisper",
        "call",
        "reply",
        "answer",
        "greet",
        "welcome",
        "address",
        "introduce",
        "thank",
        # ADR-253 (#1137): a character's own waiting on, deferring to or attending to another
        "wait",
        "defer",
        "listen",
        "watch",
        "follow",
        "join",
        "face",
        "approach",
        # ADR-267 (#1156): a character's own speech act toward another, or an act of serving,
        # placing, bringing or guiding it does for them, as E-06's renders state them
        "advise",
        "suggest",
        "report",
        "warn",
        "assure",
        "promise",
        "remind",
        "urge",
        "invite",
        "permit",
        "allow",
        "agree",
        "set",
        "place",
        "put",
        "pull",
        "hold",
        "bring",
        "fetch",
        "carry",
        "show",
        "lead",
        "guide",
        "escort",
        "help",
        "provide",
        "send",
        "wrap",
        "charge",
        "waive",
    }
)
"""#979 (owner, round three): the lemmatized first tokens of a free relation that is the
render's own observable action toward another character (``action_verb``)."""

OWN_POSITION_RELATIONS: frozenset[str] = frozenset(
    {"present_with", "beside", "next_to", "near", "with"}
)
"""#979 (owner, round two): free relations that state the render's own position beside another
character."""

IRREGULAR_VERBS: Mapping[str, str] = {
    "gave": "give",
    "given": "give",
    "sat": "sit",
    "stood": "stand",
    "slid": "slide",
    "spoke": "speak",
    "spoken": "speak",
    "told": "tell",
    "said": "say",
    "leant": "lean",
    "held": "hold",
    "brought": "bring",
    "led": "lead",
    "sent": "send",
    "shown": "show",
}
"""#979: the irregular forms ``action_verb`` maps to an ``OBSERVABLE_ACTION_VERBS`` lemma."""

GREETING_VERBS: frozenset[str] = frozenset({"greet", "welcome", "address", "introduce", "thank"})
"""#1060 (owner, 2026-11-27; ADR-220): the ``OBSERVABLE_ACTION_VERBS`` lemmas of a greeting, the
one free relation that may name several present characters at once ("Jasper welcomes Maya and
Flynn")."""

TOWARD_CHANNELS: frozenset[str] = frozenset({"do", "say"})
"""#979: the beat channels the toward-another-character exception applies on (never ``think``)."""

_TOKENS = re.compile(r"_+|(?<=[a-z])(?=[A-Z])")
_SUFFIXES = ("ing", "ed", "es", "s")


@dataclass(frozen=True, slots=True)
class Asserter:
    """Who asserts a claim: its kind and, for a character's render, reactive narration or
    player input, the character (the player's own character for ``player``)."""

    kind: AsserterKind
    character_id: str | None = None
    reactor: str | None = None
    """#176: the character a ``reactive`` asserter narrates (FR-MULTI-9)."""
    narrates: str | None = field(default=None, compare=False)
    """#598 (from #518): the character a ``co_author`` asserter's beat narrates, whose own
    change-cued action may change its fluents (``orchestrator.verify.verifier.mover_of``). Not
    part of the asserter's identity: the permission check reads the claim's subject."""
    fallback: bool = field(default=False, compare=False)
    """#979: a ``character`` asserter that is a reactive render's claim re-run as the narrator's
    own render (``_reactive``); it never gets the toward-another-character exception."""

    def __post_init__(self) -> None:
        if self.kind in ("character", "reactive", "player", "co_author") and not self.character_id:
            raise ValueError(f"a {self.kind} asserter names its character")
        if self.kind == "reactive" and not self.reactor:
            raise ValueError("a reactive asserter names the reactor it narrates")

    @property
    def provenance(self) -> RecordProvenance:
        """The provenance a canonized claim of this asserter records (#133's shared enum)."""
        if self.kind == "director":
            return RecordProvenance.DIRECTOR
        if self.kind in ("player", "co_author"):
            return RecordProvenance.PLAYER
        if self.kind == "author":
            return RecordProvenance.AUTHOR
        return RecordProvenance.RENDER

    def key(self) -> str:
        """``<kind>`` or ``<kind>:<character id>``, as the turn report lists it."""
        return self.kind if self.character_id is None else f"{self.kind}:{self.character_id}"


@dataclass(frozen=True, slots=True)
class SubjectOwner:
    """Who owns a claim's subject (see ``owner_of``)."""

    kind: OwnerKind
    character_id: str | None = None


@dataclass(frozen=True, slots=True)
class Permitted:
    basis: Basis
    ok: Literal[True] = True
    toward: bool = field(default=False, compare=False)
    """#979: permitted by the toward-another-character exception (an action toward another
    character, never the speaker's own backstory)."""

    def code(self) -> str:
        return f"permitted:{self.basis.value}"


@dataclass(frozen=True, slots=True)
class Denied:
    reason: Reason
    ok: Literal[False] = False

    @property
    def repaired(self) -> bool:
        """Whether #151 repairs the claim (tagged ``unpermitted``): every denial but
        ``player_authority``, whose player text stands (never canonized either way)."""
        return self.reason is not Reason.PLAYER_AUTHORITY

    def code(self) -> str:
        return f"denied:{self.reason.value}"


type Permission = Permitted | Denied


@dataclass(frozen=True, slots=True)
class EntityInfo:
    """What the matrix needs of one entity: its kind and, for a modeled character, its
    character id and whether that character is the player's."""

    id: str
    kind: str
    character_id: str | None = None
    is_player: bool = False

    @property
    def modeled(self) -> bool:
        return self.character_id is not None


UNKNOWABLE_CHANNELS: frozenset[str] = frozenset({"say", "do"})
"""#1178 (ADR-263): the channels whose claims are checked for an entity their speaker cannot
know. A speaker's own ``think`` is left out, as the protected-content scan leaves it out."""
UNKNOWABLE_ASSERTERS: frozenset[str] = frozenset({"character", "reactive"})
"""#1178: the asserters a character's knowledge bounds (never the player, the director or the
author)."""


@dataclass(frozen=True, slots=True)
class PermissionFacts:
    """The structured data one claim's permission is decided over (``check`` reads it; a unit
    test passes it in)."""

    entities: Mapping[str, EntityInfo] = field(default_factory=dict)
    predicate: Predicate | None = None
    locked: bool = False
    """A current ``author_locked`` fact has the claim's (subject, predicate)."""
    placed: bool = True
    """The subject has a prior placement (a current ``located_at``/``present_at`` fact)."""
    allow_new_arrivals: bool = True
    protected: bool = False
    """The claim's text matched protected content (#148's detector)."""
    resolves: str | None = None
    """The open thunk the claim resolves (#146's resolution exemption), or ``None``."""
    giver: str | None = None
    """#519: the entity a detected transfer names as handing the item over (``DetectedClaim
    .giver``), or ``None`` (see "The hand-over exception")."""
    state_change: bool = False
    """#187: the claim changes a tracked State's value with no validated effect."""
    external_state: bool = False
    """#207: the claim is a ``state_value`` of an externally owned State (FR-EXT-3)."""
    fiat_known: bool = False
    """#649: the asserting character holds the claim through an active ``author_fiat``
    acquisition at the claim's position (the verifier reads it from the character's beliefs;
    nothing here does)."""
    bench_present: frozenset[str] = frozenset()
    """#832 (FR-MULTI-14): the characters benched ``present`` as the claim's turn starts (by
    character id; see "The present-bench exception")."""
    present: frozenset[str] | None = None
    """#979: the turn's present set (by character id; the turn actor added when it is the
    player's character), as the verifier passes it in; ``None`` when not given (then only the
    player's character counts as present). See "The toward-another-character exception"."""
    channel: str | None = None
    """#979: the claim's beat channel (``do``, ``say``, ``think``, ...), as the verifier passes
    it in; ``None`` when not given (no channel restriction)."""
    current: bool = True
    """#979: the claim's valid time does not end before its turn starts (``facts_for`` reads it
    for a character's render)."""
    unknowable: frozenset[str] = frozenset()
    """#1178 (ADR-263): the entities the claim's speaker cannot know (its protected index's
    ``unknowable``, less the scene's), as the verifier passes them in: a claim naming one is
    denied as ``protected_content`` (see the matrix)."""


# -- the matrix ---------------------------------------------------------------------------------


def _argument_ids(claim: Proposition) -> list[str]:
    found = [claim.subject_id]
    if claim.object_id is not None:
        found.append(claim.object_id)
    found += list(claim.object_set or ())
    found += [v for v in claim.qualifiers.values() if isinstance(v, str)]
    return list(dict.fromkeys(found))


def owner_of(claim: Proposition, facts: PermissionFacts) -> SubjectOwner:
    """The claim subject's owner: the player character, a modeled character, an external
    provider (an externally owned predicate, or #207 a ``state_value`` of an externally owned
    State) or the world."""
    if facts.external_state or (
        facts.predicate is not None and facts.predicate.owner is PredicateOwner.EXTERNAL
    ):
        return SubjectOwner("external")
    found = facts.entities.get(claim.subject_id)
    if found is not None and found.modeled:
        kind: OwnerKind = "player_character" if found.is_player else "modeled_character"
        return SubjectOwner(kind, found.character_id)
    return SubjectOwner("world")


def _is_arrival(claim: Proposition, facts: PermissionFacts) -> bool:
    if facts.predicate is None or facts.predicate.name not in PLACEMENT_PREDICATES:
        return False
    subject = facts.entities.get(claim.subject_id)
    return subject is not None and subject.kind == PERSON and not facts.placed


def permission(
    claim: Proposition, asserter: Asserter, subject_owner: SubjectOwner, facts: PermissionFacts
) -> Permission:
    """Whether ``asserter`` may introduce the novel ``claim`` (see the module docstring)."""
    if subject_owner.kind == "external":
        return Denied(Reason.EXTERNAL_VALUE)
    if asserter.kind == "author":
        return Permitted(Basis.AUTHOR)
    name = None if facts.predicate is None else facts.predicate.name
    if facts.locked or (
        name in LOCKED_FIELDS and subject_owner.kind in ("modeled_character", "player_character")
    ):
        return Denied(Reason.LOCKED_CANON)
    if facts.state_change:
        return Denied(Reason.STATE_CHANGE)
    if facts.resolves is not None:
        return Permitted(Basis.RESOLUTION)
    if not facts.protected and not facts.unknowable.isdisjoint(_argument_ids(claim)):
        # #1178 (ADR-263): an argument the speaker cannot know is protected content, whatever
        # the wording ("a spare key" for the hidden "the spare key"); it denies where protected
        # content does (``_texture``), after every stronger reason.
        facts = replace(facts, protected=True)
    modeled = [
        e for i in _argument_ids(claim) if (e := facts.entities.get(i)) is not None and e.modeled
    ]
    arrival = _is_arrival(claim, facts)
    if asserter.kind == "director":
        if arrival:
            return Permitted(Basis.ARRIVAL) if facts.allow_new_arrivals else Denied(Reason.POLICY)
        if any(e.is_player for e in modeled):
            return Denied(Reason.PLAYER_CHARACTER)
        if name == "same_as" and len(modeled) == 1 and len(_argument_ids(claim)) == 2:
            # #171 (FR-PROP-7): a narrated reveal that an unmodeled entity is a modeled
            # character ("the stranger is Bobby"); two characters as one is M7's merge.
            return _texture(facts, Basis.IDENTITY)
        if name in WORLD_ON_CHARACTERS and len(modeled) == 1:
            # #200 (FR-CLOCK-15): the scene narrates a character passing out, falling asleep
            # or waking: the world's to say, as an arrival is.
            return _texture(facts, Basis.WORLD)
        if _bench_present(claim, facts, modeled, name):
            # #832: the present-bench exception (see the module docstring).
            return _texture(facts, Basis.BENCH_PRESENT)
        if modeled:
            return Denied(Reason.OTHER_CHARACTER_SECRET)
        return _texture(facts, Basis.WORLD)
    if asserter.kind == "reactive" and asserter.reactor is not None:
        return _reactive(claim, asserter, subject_owner, facts, modeled, name)
    own = asserter.character_id
    others = [e for e in modeled if e.character_id != own]
    if asserter.kind == "character" and not _bench_present(claim, facts, others, name):
        # #979 (subsuming #519's hand-over): the toward-another-character exception (see the
        # module docstring); the present-bench exception is decided first, as before.
        toward = _toward(claim, asserter, facts, others, name)
        if toward is not None:
            found = _texture(facts, toward)
            return Permitted(found.basis, toward=True) if isinstance(found, Permitted) else found
    mine = next((e for e in facts.entities.values() if e.character_id == own), None)
    if asserter.kind in ("player", "co_author") and (mine is None or mine.is_player):
        # Player input for the player's own character (FR-AUTH-3: input for a character the
        # platform plays is that character's render, below).
        if others:
            if (
                asserter.kind == "co_author"
                and name in CO_AUTHOR_PREDICATES
                and not any(e.is_player for e in others)
            ):
                # #180: the co-author exception (see the module docstring).
                return _texture(facts, Basis.CO_AUTHOR)
            return Denied(Reason.PLAYER_AUTHORITY)
    elif any(e.is_player for e in others):
        return Denied(Reason.PLAYER_CHARACTER)
    elif others:
        if asserter.kind == "character" and _bench_present(claim, facts, others, name):
            # #832: the present-bench exception (see the module docstring).
            return _texture(facts, Basis.BENCH_PRESENT)
        if not (facts.fiat_known and asserter.kind == "character"):
            return Denied(Reason.OTHER_CHARACTER_SECRET)
        # #649: what the co-author made the character aware of, it may state.
        if arrival and subject_owner.character_id != own and not facts.allow_new_arrivals:
            return Denied(Reason.POLICY)
        return _texture(facts, Basis.AUTHOR_FIAT)
    if arrival and subject_owner.character_id != own and not facts.allow_new_arrivals:
        return Denied(Reason.POLICY)
    return _texture(facts, Basis.OWN if subject_owner.character_id == own else Basis.TEXTURE)


def state_change(asserter: Asserter, *, validated: bool) -> Permission:
    """#187 (FR-VERIFY-12, FR-STATE-5): whether ``asserter`` may change a tracked State's value
    as narrated: the author may; anyone else only through a validated effect (``validated``),
    else ``state_change`` at its precedence slot (``PermissionFacts.state_change``)."""
    if asserter.kind == "author":
        return Permitted(Basis.AUTHOR)
    if validated:
        return Permitted(Basis.OWN)
    return Denied(Reason.STATE_CHANGE)


def _reactive(
    claim: Proposition,
    asserter: Asserter,
    subject_owner: SubjectOwner,
    facts: PermissionFacts,
    modeled: Sequence[EntityInfo],
    name: str | None,
) -> Permission:
    """The reactive exception (see the module docstring)."""
    reactor = asserter.reactor
    if any(e.is_player and e.character_id != reactor for e in modeled):
        return Denied(Reason.PLAYER_CHARACTER)
    if subject_owner.character_id != reactor:
        # Not about the reactor: the narrator's own render's rules (#979: as a fallback, which
        # never gets the toward-another-character exception).
        narrator = Asserter("character", asserter.character_id, fallback=True)
        return permission(claim, narrator, subject_owner, facts)
    presence = name == "present_at" and facts.placed
    if name not in REACTIVE_PREDICATES and not presence:
        return Denied(Reason.OTHER_CHARACTER_SECRET)
    others = [e for e in modeled if e.character_id not in (reactor, asserter.character_id)]
    if others and name != "spoke_to":
        return Denied(Reason.OTHER_CHARACTER_SECRET)
    return _texture(facts, Basis.REACTIVE)


def _bench_present(
    claim: Proposition, facts: PermissionFacts, named: Sequence[EntityInfo], name: str | None
) -> bool:
    """#832: ``claim`` is a non-speech observable action of a character benched ``present``:
    its subject is one, every other modeled character it names (``named``) is one, and its
    predicate is one of ``BENCH_PRESENT_PREDICATES``."""
    if name not in BENCH_PRESENT_PREDICATES or not named or not facts.bench_present:
        return False
    subject = facts.entities.get(claim.subject_id)
    return (
        subject is not None
        and subject.character_id in facts.bench_present
        and all(e.character_id in facts.bench_present for e in named)
    )


_AUXILIARIES = frozenset(
    {
        "is",
        "are",
        "was",
        "were",
        "am",
        "be",
        "being",
        "keeps",
        "kept",
        # ADR-267 (#1156): an offer or a promise ("will_serve"), and the perfect ("has_said")
        "will",
        "would",
        "shall",
        "should",
        "can",
        "could",
        "may",
        "might",
        "must",
        "has",
        "have",
        "had",
    }
)
_BE = frozenset({"is", "are", "was", "were", "am", "be", "being"})
"""#1199 (ADR-269): the auxiliaries that make a following past participle passive."""
_RELATIONSHIP_IDIOMS: Mapping[str, frozenset[tuple[str, ...]]] = {
    "report": frozenset({("to",)}),
    "answer": frozenset({("to",)}),
}
"""#1199 (ADR-269): a lemma followed by these tokens names a standing relationship ("reports_to",
"answers_to"), not an action. #1206 (ADR-272): the tokens may come anywhere after the lemma
("reports_directly_to")."""

_OFFICE_PREPOSITIONS = frozenset({"in", "under"})
_OFFICE_NOUNS = frozenset(
    {
        "charge",
        "command",
        "care",
        "custody",
        "keeping",
        "service",
        "employ",
        "pay",
        "debt",
        "thrall",
        "power",
        "protection",
    }
)
"""#1218 (ADR-273), #1226 (ADR-275), #1232 (ADR-278): after any action lemma, an ``in`` or
``under`` with one of these nouns names a standing relationship of office or keeping
("put_in_charge_of", "placed_in_the_charge_of", "put_in_full_charge_of",
"placed_under_command_of", "put_in_care_of"), with or without a be-auxiliary: whatever the verb,
the subject was given the office or put in the other's keeping, so the claim is about the
relationship, not the subject's own action. See ``_names_office``."""


def _names_office(rest: Sequence[str]) -> bool:
    """#1232 (ADR-278): whether the tokens after a lemma name a standing relationship of office:
    an ``in`` or ``under`` followed by an ``_OFFICE_NOUNS`` noun, either right after the
    preposition ("in_charge", ADR-275's adjacent shape) or later, after determiners or
    adjectives, where the noun is followed by ``of`` or ends the name ("in_the_charge_of",
    "in_full_charge_of", "in_his_care"); or an ``under`` with an ``of`` anywhere after it
    ("under_the_orders_of", "under_the_spell_of": the ``of`` phrase names the other character
    as the holder of the relationship). ``in … of`` with no office noun ("in_front_of",
    "in_the_path_of") stays a position toward the other character."""
    for i, word in enumerate(rest):
        if word not in _OFFICE_PREPOSITIONS:
            continue
        after = rest[i + 1 :]
        if word == "under" and "of" in after:
            return True
        for j, noun in enumerate(after):
            if noun not in _OFFICE_NOUNS:
                continue
            if j == 0 or j == len(after) - 1 or after[j + 1] == "of":
                return True
    return False


_BASE_PARTICIPLES = frozenset({"set", "put"})
"""#1206 (ADR-272): ``OBSERVABLE_ACTION_VERBS`` whose past participle is the base form, so a
be-auxiliary before them is passive ("is_set_against", "was_put_in_charge_of")."""

_POSITION_LEMMAS = frozenset({"sit", "stand", "wait", "walk", "step", "lean"})
"""#1207 (ADR-272): intransitive position and movement lemmas. Directly before a ``by`` they are
the subject's own position ("stood_by", "walked_by": beside or past the other), never a
passive. #1220 (ADR-274): only directly before it; "waited_on_by" is a passive."""

_KEEP = frozenset({"kept"})
"""#1220 (ADR-274): the auxiliary of the causative passive "kept_waiting_by" (a reduced "was
kept waiting by"). #1225 (ADR-275): only the participle; the present tense "keeps" is never that
reduced passive, so "keeps_standing_by" and "keeps_waiting_by" stay the subject's own
position."""


def action_verb(name: str) -> str | None:
    """#979: the ``OBSERVABLE_ACTION_VERBS`` lemma of a relation name's first token (split on
    ``_`` and camelCase; ADR-253: after a leading auxiliary, "is_waiting"; ADR-267: or a modal
    or perfect one, "will_serve", "has_said"), or ``None``: the
    token itself, an irregular form (``IRREGULAR_VERBS``), or the token with ``-ing``, ``-ed``,
    ``-es`` or ``-s`` stripped (in that order), tried as is, with a doubled final consonant
    undone and with ``e`` added (glances → glance, nodded → nod, passes → pass). ADR-269
    (#1199): a passive ("followed_by", "was_promised_to": a ``_by`` ending, or a be-auxiliary
    with a past participle) or a standing-relationship idiom ("reports_to") is ``None``: it
    states what the other character does or is, not the subject's own action. ADR-272 (#1206,
    #1207): ``set`` and ``put`` are participles after a be-auxiliary too; the idiom's particle
    may follow an adverb ("reports_directly_to"); and a ``_by`` ending is passive only after a
    participle that is not a position or movement verb, so "stands_by", "is_standing_by" and
    "stood_by" stay the subject's own position. ADR-273 (#1216): the ``by`` may be followed by
    other tokens ("followed_by_closely", "watched_by_from_afar"); "waits_by_the_door" stays the
    subject's own position. ADR-274 (#1220): a position participle is the subject's own only
    when the ``by`` comes directly after it, so a particle between them ("waited_on_by",
    "stood_up_by", "sat_down_by") is a passive; and a keep-auxiliary with an agent phrase
    ("kept_waiting_by") is the causative passive. ADR-275: the keep-auxiliary is only "kept"
    ("keeps_standing_by" keeps ``stand``, #1225), and "in charge" or "in command" after any lemma
    is a relationship of office ("placed_in_charge_of", #1226). ADR-278 (#1232): so is an office
    noun after "in" or "under" with words between ("placed_in_the_charge_of",
    "put_in_care_of"), and any "under … of" ("placed_under_command_of"); see
    ``_names_office``."""
    tokens = [t.casefold() for t in _TOKENS.split(name) if t]
    auxiliary = None
    if len(tokens) > 1 and tokens[0] in _AUXILIARIES:
        auxiliary, tokens = tokens[0], tokens[1:]  # ADR-253: "is_waiting" is "waiting"
    if not tokens:
        return None
    word = tokens[0]
    agent_phrase = "by" in tokens[1:]  # #1216 (ADR-273): "followed_by_closely" too
    participle = word.endswith("ed") or word in IRREGULAR_VERBS or word in _BASE_PARTICIPLES
    if auxiliary in _BE and participle:
        return None  # #1199/#1206: the passive "was_promised_to", "is_set_against"
    lemma = _lemma(word)
    if agent_phrase:
        # #1220 (ADR-274): the one own-position shape is a position participle with ``by``
        # directly after it ("stood_by", "walked_by_slowly"); nothing may come between them.
        adjacent = tokens[1] == "by" and lemma in _POSITION_LEMMAS
        if lemma is None or auxiliary in _KEEP or (participle and not adjacent):
            return None  # #1199/#1207/#1220: "followed_by", "waited_on_by", "kept_waiting_by"
    if lemma is None:
        return None
    idioms = _RELATIONSHIP_IDIOMS.get(lemma, frozenset())
    rest = tokens[1:]
    if _names_office(rest):
        return None  # #1226/#1232: "placed_in_the_charge_of", "put_under_the_command_of"
    for idiom in idioms:
        if any(tuple(rest[i : i + len(idiom)]) == idiom for i in range(len(rest))):
            return None  # #1199/#1206: "reports_to", "reports_directly_to" are a relationship
    return lemma


def _lemma(word: str) -> str | None:
    """#979: ``word``'s ``OBSERVABLE_ACTION_VERBS`` lemma (see ``action_verb``), or ``None``."""
    if word in OBSERVABLE_ACTION_VERBS:
        return word
    if word in IRREGULAR_VERBS:
        return IRREGULAR_VERBS[word]
    for suffix in _SUFFIXES:
        if not word.endswith(suffix) or len(word) <= len(suffix) + 1:
            continue
        stem = word[: -len(suffix)]
        candidates = [stem, f"{stem}e"]
        if len(stem) > 2 and stem[-1] == stem[-2]:
            candidates.append(stem[:-1])
        for candidate in candidates:
            if candidate in OBSERVABLE_ACTION_VERBS:
                return candidate
    return None


def _counts_present(character_id: str | None, facts: PermissionFacts, *, player: bool) -> bool:
    if facts.present is None:
        return player
    return character_id in facts.present


def _toward(
    claim: Proposition,
    asserter: Asserter,
    facts: PermissionFacts,
    others: Sequence[EntityInfo],
    name: str | None,
) -> Basis | None:
    """#979: the basis ``claim`` is permitted with under the toward-another-character exception
    (see the module docstring), or ``None`` when it does not qualify."""
    own = asserter.character_id
    predicate = facts.predicate
    if asserter.kind != "character" or asserter.fallback or own is None or predicate is None:
        return None
    if claim.polarity is not Polarity.AFFIRMED or claim.object_id is None or not facts.current:
        return None
    if facts.channel is not None and facts.channel not in TOWARD_CHANNELS:
        return None
    if len(others) > 1:
        return _greeting(claim, own, facts, others, name)
    if len(others) != 1:
        return None
    (other,) = others
    if not _counts_present(other.character_id, facts, player=other.is_player):
        return None
    if facts.present is not None and own not in facts.present:
        return None  # an off-scene render acts toward no one
    subject = facts.entities.get(claim.subject_id)
    target = facts.entities.get(claim.object_id)
    if subject is None:
        return None
    if name == "holds":
        # #519's hand-over, to the other character: an item no modeled character is.
        giver = None if facts.giver is None else facts.entities.get(facts.giver)
        handed = (
            giver is not None
            and giver.character_id == own
            and subject.character_id == other.character_id
            and (target is None or not target.modeled)
            and set(_argument_ids(claim)) == {claim.subject_id, claim.object_id}
        )
        return Basis.OWN if handed else None
    if subject.character_id != own or target is None or target.character_id != other.character_id:
        return None
    if name == "spoke_to":
        return Basis.OWN
    if name == "present_at":
        return Basis.ACTION_TEXTURE
    free = predicate.layer is Layer.AUTO and name is not None
    if free and (name in OWN_POSITION_RELATIONS or action_verb(str(name)) is not None):
        return Basis.ACTION_TEXTURE
    return None


def _greeting(
    claim: Proposition,
    own: str,
    facts: PermissionFacts,
    others: Sequence[EntityInfo],
    name: str | None,
) -> Basis | None:
    """#1060 (ADR-220): a greeting toward several present characters. A free relation whose
    lemma is in ``GREETING_VERBS``, with the render's own character as subject, whose every
    argument is a modeled character (its own or one of ``others``, each present) and whose object
    is one of them, is ``action_texture``. Nothing is said about them: a qualifier naming an item,
    a place or a value denies, as do an absent or unmodeled character."""
    predicate = facts.predicate
    if predicate is None or predicate.layer is not Layer.AUTO or name is None:
        return None
    if action_verb(str(name)) not in GREETING_VERBS:
        return None
    if facts.present is not None and own not in facts.present:
        return None
    if not all(_counts_present(o.character_id, facts, player=o.is_player) for o in others):
        return None
    subject = facts.entities.get(claim.subject_id)
    target = None if claim.object_id is None else facts.entities.get(claim.object_id)
    ids = {own, *(o.character_id for o in others)}
    if subject is None or subject.character_id != own or target is None:
        return None
    if target.character_id not in ids - {own}:
        return None
    for argument in _argument_ids(claim):
        found = facts.entities.get(argument)
        if found is None or found.character_id not in ids:
            return None
    return Basis.ACTION_TEXTURE


def _current(claim: Proposition, turn_start: int) -> bool:
    """#979: whether ``claim``'s valid time reaches its turn's start (``turn_start``, a
    story-minute): an open end, or one after it."""
    time = claim.valid_time
    end = time.until if isinstance(time, Instant) else time.definite()[1]
    return end is None or end > turn_start


def _texture(facts: PermissionFacts, basis: Basis) -> Permission:
    if facts.protected:
        return Denied(Reason.PROTECTED_CONTENT)
    return Permitted(basis)


# -- reading the facts ----------------------------------------------------------------------


async def entity_infos(
    conn: AsyncConnection, story_id: str, ids: Sequence[str]
) -> dict[str, EntityInfo]:
    """The story's entities among ``ids`` with their kind, character and whether that is the
    player's character (an id that is no entity, e.g. a literal's, is absent)."""
    if not ids:
        return {}
    rows = await conn.execute(
        select(entities.c.id, entities.c.kind, entities.c.character_id, characters.c.is_player)
        .select_from(
            entities.outerjoin(
                characters,
                (characters.c.id == entities.c.character_id)
                & (characters.c.story_id == entities.c.story_id),
            )
        )
        .where(entities.c.story_id == story_id, entities.c.id.in_(list(ids)))
    )
    return {
        str(r.id): EntityInfo(
            str(r.id),
            str(r.kind),
            None if r.character_id is None else str(r.character_id),
            bool(r.is_player),
        )
        for r in rows
    }


async def character_infos(
    conn: AsyncConnection,
    story_id: str,
    character_ids: Sequence[str],
    known: Mapping[str, EntityInfo],
) -> dict[str, EntityInfo]:
    """The characters among ``character_ids`` that ``known`` holds no entity for (a character
    whose entity was never resolved), as person entities keyed by character id."""
    wanted = [c for c in character_ids if not any(e.character_id == c for e in known.values())]
    if not wanted:
        return {}
    rows = await conn.execute(
        select(characters.c.id, characters.c.is_player).where(
            characters.c.story_id == story_id, characters.c.id.in_(wanted)
        )
    )
    return {str(r.id): EntityInfo(str(r.id), PERSON, str(r.id), bool(r.is_player)) for r in rows}


async def arrival_policy(conn: AsyncConnection, story_id: str) -> bool:
    """The story's ``allow_new_arrivals`` (true for a story without it)."""
    document = await conn.scalar(select(stories.c.settings).where(stories.c.id == story_id))
    return StorySettings.from_row(document).allow_new_arrivals


async def facts_for(
    lookup: KeyedLookup,
    story_id: str,
    claim: Proposition,
    *,
    registry: Registry,
    asserter: Asserter | None = None,
    through_position: tuple[int, int] | None = None,
    protected: bool = False,
    resolves: str | None = None,
    giver: str | None = None,
) -> PermissionFacts:
    """The structured data ``claim``'s permission is decided over (the claim's entities and
    the asserter's own), its canon reads keyed."""
    conn = lookup.conn
    predicate = registry.get(claim.predicate_id)
    ids = _argument_ids(claim) + ([giver] if giver is not None else [])
    own = [
        c
        for c in (
            None if asserter is None else asserter.character_id,
            None if asserter is None else asserter.reactor,
        )
        if c is not None
    ]
    ids += own
    known = await entity_infos(conn, story_id, ids)
    if own:
        known.update(await character_infos(conn, story_id, own, known))
    locks = await lookup.canon_at(
        story_id,
        predicate=claim.predicate_id,
        subjects=claim.subject_id,
        viewpoint=OMNISCIENT,
        through_position=through_position,
    )
    placed = True
    subject = known.get(claim.subject_id)
    if (
        predicate is not None
        and predicate.name in PLACEMENT_PREDICATES
        and subject is not None
        and subject.kind == PERSON
    ):
        placed = False
        for name in PLACEMENT_PREDICATES:
            found = await lookup.canon_at(
                story_id,
                predicate=CORE_BY_NAME[name].id,
                subjects=claim.subject_id,
                viewpoint=OMNISCIENT,
                through_position=through_position,
            )
            placed = placed or bool(found)
    from epistrel.core.bench import PRESENT, bench_states
    from epistrel.core.states.verify import external_claim

    # #832: who is benched present as the claim's turn starts (no turn runs while a bench
    # changes: a bench holds the turn slot, so this needs no keyed read).
    benched = await bench_states(
        conn, story_id, before_turn=None if through_position is None else through_position[0]
    )
    current = True
    if (
        asserter is not None
        and asserter.kind == "character"
        and through_position is not None
        and any(e.modeled and e.character_id != asserter.character_id for e in known.values())
    ):
        # #979: a past action toward another character is history (the exception is
        # present-time only); the turn's start as its clock reads it.
        from epistrel.core.resolution.context import load_time_basis

        basis = await load_time_basis(conn, story_id)
        current = _current(claim, basis.at((through_position[0], 0)))
    return PermissionFacts(
        entities=known,
        predicate=predicate,
        external_state=await external_claim(conn, story_id, claim),
        locked=any(f.author_locked for f in locks),
        placed=placed,
        allow_new_arrivals=await arrival_policy(conn, story_id),
        protected=protected,
        resolves=resolves,
        giver=giver,
        bench_present=frozenset(c for c, b in benched.items() if b.mode == PRESENT),
        current=current,
    )


# -- check and the rebase re-check ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Call:
    """A permission answer a turn's attempt rests on, to re-check at its rebase."""

    attempt: int
    story_id: str
    claim: Proposition
    asserter: Asserter
    through_position: tuple[int, int] | None
    protected: bool
    code: str
    resolves: str | None = None
    giver: str | None = None
    fiat_known: bool = False
    present: frozenset[str] | None = None
    channel: str | None = None
    unknowable: frozenset[str] = frozenset()


_CALLS: dict[int, tuple[weakref.ref[StructuredReadSet], list[_Call]]] = {}


def _remember(read_set: StructuredReadSet, call: _Call) -> None:
    key = id(read_set)
    entry = _CALLS.get(key)
    if entry is None or entry[0]() is not read_set:
        entry = (weakref.ref(read_set, lambda _: _CALLS.pop(key, None)), [])
        _CALLS[key] = entry
    entry[1].append(call)


def recorded(read_set: StructuredReadSet) -> list[_Call]:
    """The permission answers the read set's current attempt recorded."""
    entry = _CALLS.get(id(read_set))
    if entry is None or entry[0]() is not read_set:
        return []
    return [c for c in entry[1] if c.attempt == read_set.attempt]


async def check(
    conn: AsyncConnection,
    read_set: StructuredReadSet,
    story_id: str,
    claim: Proposition,
    asserter: Asserter,
    *,
    through_position: tuple[int, int] | None = None,
    protected: bool = False,
    registry: Registry | None = None,
    remember: bool = True,
    resolves: str | None = None,
    giver: str | None = None,
    fiat_known: bool = False,
    present: frozenset[str] | None = None,
    channel: str | None = None,
    unknowable: frozenset[str] = frozenset(),
) -> Permission | None:
    """``claim``'s permission for ``asserter`` over the story's structured data, its canon
    reads keyed in ``read_set``; ``None`` (inert, nothing read) when verification is off. The
    answer is recorded for the turn's rebase re-check unless ``remember`` is off. ``resolves``
    names the open thunk the claim resolves (the resolution exemption); ``giver`` the entity a
    detected transfer names as handing the item over (the hand-over exception); ``fiat_known``
    (#649) that the asserting character holds the claim through an ``author_fiat``
    acquisition, as the verifier read it from its beliefs; ``present`` and ``channel`` (#979)
    the turn's present set and the claim's beat channel (the toward-another-character
    exception); ``unknowable`` (#1178) the entities the claim's speaker cannot know."""
    if await options_for(conn, story_id) is None:
        return None
    facts = await facts_for(
        KeyedLookup(conn, read_set),
        story_id,
        claim,
        registry=registry or await load(conn, story_id),
        asserter=asserter,
        through_position=through_position,
        protected=protected,
        resolves=resolves,
        giver=giver,
    )
    if fiat_known:
        facts = replace(facts, fiat_known=True)
    if present is not None or channel is not None:
        facts = replace(facts, present=present, channel=channel)
    if unknowable:
        facts = replace(facts, unknowable=unknowable)
    found = permission(claim, asserter, owner_of(claim, facts), facts)
    if remember:
        _remember(
            read_set,
            _Call(
                read_set.attempt,
                story_id,
                claim,
                asserter,
                through_position,
                protected,
                found.code(),
                resolves,
                giver,
                fiat_known,
                present,
                channel,
                unknowable,
            ),
        )
    return found


async def recheck(conn: AsyncConnection, op: Operation) -> bool:
    """The rebase re-check (``core.readset.REBASE_CHECKS``): every permission answer the
    turn's current attempt rests on, re-run against current state and configuration (the
    arrival policy, the locks) on a scratch read set; ``False`` (regenerate) when one changed
    or verification no longer runs."""
    source = op.read_set_source
    if not isinstance(source, StructuredReadSet):
        return True
    calls = recorded(source)
    for call in calls:
        again = await check(
            conn,
            StructuredReadSet(),
            call.story_id,
            call.claim,
            call.asserter,
            through_position=call.through_position,
            protected=call.protected,
            remember=False,
            resolves=call.resolves,
            giver=call.giver,
            fiat_known=call.fiat_known,
            present=call.present,
            channel=call.channel,
            unknowable=call.unknowable,
        )
        if again is None or again.code() != call.code:
            log.debug("rebase re-check: a permission changed (%d checked)", len(calls))
            return False
    return True


register_rebase_check(recheck)


__all__ = [
    "CO_AUTHOR_PREDICATES",
    "IRREGULAR_VERBS",
    "LOCKED_FIELDS",
    "OBSERVABLE_ACTION_VERBS",
    "OWN_POSITION_RELATIONS",
    "PLACEMENT_PREDICATES",
    "PRECEDENCE",
    "TOWARD_CHANNELS",
    "TOWARD_OTHER_PREDICATES",
    "UNKNOWABLE_ASSERTERS",
    "UNKNOWABLE_CHANNELS",
    "Asserter",
    "AsserterKind",
    "Basis",
    "Denied",
    "EntityInfo",
    "OwnerKind",
    "Permission",
    "PermissionFacts",
    "Permitted",
    "Reason",
    "SubjectOwner",
    "action_verb",
    "arrival_policy",
    "character_infos",
    "check",
    "entity_infos",
    "facts_for",
    "owner_of",
    "permission",
    "recheck",
    "recorded",
    "state_change",
]
