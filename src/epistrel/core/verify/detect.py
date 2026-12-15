"""Claim detection: every claim a render or a composed message makes, found before any is checked
(FR-VERIFY-13,14, FR-PROP-12; docs/02 §4.9; #148). Pure: nothing here reads the database or
calls a model.

**Detection is not checking.** Verification (#140/#142) can check only a claim it is given, and
a well-formed ``say``/``think``/``do``/``latent`` beat does not prove that every factual claim in
its prose was declared. ``detect_render(beats, …)`` (once per render, every beat, spans
``(beat, start, end)``) and ``detect_message(text, …)`` (once per composed message, #152;
``beat = None``) run the layers every verification level has:

- **(a) declared structure.** Each beat's declared propositions and state effects
  (``DeclaredClaim``, normalized by the caller: #150 runs #140's ``normalize_declared``, which
  may auto-register a relation) become claims of layer ``declared``, category ``declared``,
  spanning the whole beat.
- **(b) deterministic detectors**, always on, English data tables (``detectors/*.json``, no
  stemmer: every inflection is listed): possession, transfer, consumption, injury and movement
  language; quantities (number words 0-999 and thousand/million multiples, digits, a unit or
  currency); time expressions (#139's ``find_time_expressions`` and a clock-time table);
  entity and alias mentions no declared proposition covers; and **protected-content** matching
  (``core.verify.protected``: names, aliases and values hidden from the speaker; never over the
  player's own input, whose text asserts only what it states, #567). Each hit is a
  #140 ``ClaimSketch`` and goes through ``normalize``: possession → ``holds``; transfer →
  ``holds`` for the recipient (and a negated ``holds`` for the giver; when the giver is the
  clause's subject, the recipient's claim names it, ``giver``, #519); consumption →
  ``consumed``; injury → ``injured`` (its cause a qualifier); consciousness (#200) →
  ``unconscious`` (passing out or falling asleep, its ``kind``; waking or coming to a negated one
  of the kind the subject is in, ``DetectionEnv.unconscious``); movement → ``located_at`` (a
  departure from a named place, "left the orchard", "out of the orchard": a negated
  ``located_at`` of it, #440; a departure with no place: a negated ``located_at`` of the
  current placement; a negated departure asserts nothing); a lone clock
  time → ``time_is`` of the scene's place; an uncovered mention on an observable, non-speech beat
  → ``present_at`` of the scene. The subject is the nearest mention before the verb (on a
  ``do`` beat, a sentence-initial pronoun or none is the actor), the object the nearest one
  after it of the predicate's object type. A quantity in the clause of a possession, transfer or
  consumption claim is its ``quantity`` qualifier; alone it is a claim no predicate states yet
  (``uncertain``, never a guess), unless it states a tracked State's balance (#191,
  ``DetectionEnv.states``): then it is that State's ``state_value`` claim
  (``core.states.verify.state_claim``). A negation cue back to the clause start makes a claim
  ``negated``; a question, a conditional or a modal suppresses the clause (nothing is asserted).
  So does a request or an offer in a ``say`` or ``think`` beat (ADR-257, ``_requested``): a
  possession or transfer verb in its base form asked for ("Hand me the lantern", "Dov, hold
  this", "let me take that", "can you pass the salt") or offered ("I'll throw in the wick")
  states no change of hands; "Here, take it" is a handover happening now and is read as before.
  ADR-260: in speech, a time phrase about the future that is hedged ("in an hour, give or take")
  or a forecast by a time ("we'll make the spring by noon") is an estimate, counted as noise
  (``_estimate``), and a hedge's own words ("give or take") are no verb. A word the tables list
  is a noun, not a verb, after a determiner or a possessive ("her pocket"). A hit whose argument
  is an unresolved common noun ("the key" with no such entity) is noise and never becomes a
  claim: only resolved-entity and literal sketches proceed.

Layer (c), the ``extraction_backstop`` model, is the Orchestrator's
(``orchestrator.verify.extraction``), as is the decision to run it (``extraction_mode``).

**Matching.** A detected claim whose normalized shape (subject, predicate, object, qualifiers,
polarity; valid-time aside) equals a declared proposition of its beat is ``matched`` to it
(``matched_declared_id``): the declared claim is the one verified. Every other claim is verified
as a new claim. A claim that fills an open thunk's slot names it (``matched_thunk_id``, #146's
``fills``): #150 hands it to ``core.commit.lifecycle.depend`` (the dependence) once the beat
survives verification.

**Gating input.** A beat is ``flagged`` when a detector hit one of ``RISK_CATEGORIES`` and the
hit became no proposition, or found protected content (ADR-249: a risk claim that normalized is
checked like any claim, so it is not also sent to extraction; an ownership or handover verb's
untracked definite object, "her glass", is minted as #479 mints an extraction's, and an idiom,
"holds her gaze", claims nothing; ADR-257: a request or an offer, "Hand me the lantern", is no
hit that flags); when it
is a ``say`` beat (ADR-250: not a ``think``) with an uncovered person mention
(``UNCOVERED_MENTION``, #478: a
named person who is not the speaker and whom no declared proposition or detector claim of the
beat covers; in these channels the mention becomes no claim, so a beat that declared ``Linda
located_at tavern`` and says "Cal and I were married once." is otherwise never read; ADR-260:
not a person in the scene named inside a request to the hearer, "Give Mirela a hand",
``_asked_of``); or when
it is a ``say`` beat that declared no proposition (an incomplete structural parse,
``INCOMPLETE``: since ADR-250 reported, but it sends the beat to no extraction by itself).
``gated`` extraction runs only on flagged beats. An uncovered mention in a
scene channel (``do``, narration, ``latent``, a message) does not flag: it is already a
``present_at`` claim that is checked. ADR-248 (#1137) narrowed both flags to what a declaration
can cover: a name said to its hearer (a vocative: "Nothing happened, Wren.") is no reference; a
place, item, organization or event mentioned in speech or thought flags nothing (what is
claimed about owning, handing over, amounts and times is the risk detectors'); and a ``do``
beat is not incomplete for declaring nothing (a gesture has no proposition), as a narration
beat never was.

**Seeds** (``detect_seed``, #149's publish check and genesis): the same detectors over a seed's
text, speaker ``narrator``, at position 0, with no protected content; an unresolved capitalized
name (#139's ``unknown_name``) there is a claim that cannot normalize (``unresolved_entity``),
not noise, so a seed naming an alias the character dropped fails its publish.

``Detection.report()`` and ``DetectedClaim.payload()`` carry ids, spans and codes only, never
text (invariant 3); a claim's ``shape`` is a hash of its normalized key.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from importlib import resources
from typing import TYPE_CHECKING, Any, Final, Literal, cast

from epistrel.core.commit.sketch import ThunkSketch, fills
from epistrel.core.propositions.model import (
    ANY,
    LiteralKind,
    Polarity,
    Proposition,
    TypedLiteral,
)
from epistrel.core.propositions.registry import Registry
from epistrel.core.resolution.entities import (
    NARRATOR,
    PLAYER,
    ResolutionContext,
    resolve_mentions,
)
from epistrel.core.resolution.time import Position, TimeBasis, find_time_expressions, turn_of
from epistrel.core.resolution.types import Mention, MentionKind, ReasonCode
from epistrel.core.verify import inner_state
from epistrel.core.verify.attribution import ClaimAttribution
from epistrel.core.verify.introduce import Introductions
from epistrel.core.verify.normalize import ClaimSketch, Unnormalizable, normalize
from epistrel.core.verify.protected import PrivateRecord, ProtectedIndex, match_thoughts
from epistrel.core.verify.rules import VerdictReason

if TYPE_CHECKING:
    from epistrel.core.states.verify import TrackedState

Layer = Literal["declared", "detector", "extraction"]
LAYERS: tuple[Layer, ...] = ("declared", "detector", "extraction")
Category = Literal[
    "declared",
    "extracted",
    "entity_mention",
    "quantity",
    "possession",
    "transfer",
    "consumption",
    "injury",
    "movement",
    "consciousness",
    "time",
    "protected_content",
    "inner_state",
    "recall",
]
DETECTOR_CATEGORIES: tuple[Category, ...] = (
    "entity_mention",
    "quantity",
    "possession",
    "transfer",
    "consumption",
    "injury",
    "movement",
    "consciousness",
    "time",
    "protected_content",
    "inner_state",
    "recall",
)
"""The categories of layer (b); a declared claim's is ``declared``, an extraction claim's
``extracted``."""
RISK_CATEGORIES: frozenset[str] = frozenset(
    {"possession", "transfer", "quantity", "time", "protected_content"}
)
"""A detector hit of one of these flags its beat for ``gated`` extraction."""
ELAPSED = "elapsed"
"""#199 (FR-CLOCK-7): the ``time`` detector's hit kind for a phrase narrating elapsed time
(``BeatDetection.elapsed``): no claim and no flag; ``core.states.completeness.undeclared_skips``
reads it as an undeclared skip when the beat declares no time advance."""
INCOMPLETE = "incomplete"
"""The flag of a ``say`` beat that declared no proposition: reported, but it sends the beat to
no extraction by itself (``GATING_EXEMPT``, ADR-250)."""
UNCOVERED_MENTION = "uncovered_mention"
"""The flag of a ``say`` beat (ADR-250: not a ``think``) naming a person that no declared
proposition, no detector claim, the speaker nor the scene covers (#478): that mention becomes no
claim, so only extraction can read what the beat says about them. A name said to its hearer
(a vocative: "…, Wren.") and a place, item, organization or event flag nothing (ADR-248)."""
STRUCTURED_CHANNELS: frozenset[str] = frozenset({"say"})
"""The beats whose structure must declare their propositions (empty: an incomplete parse). A
``do`` beat is not one (ADR-248, #1137): like a narration beat, what it names is a checked
``present_at`` claim and what it does a detector reads; a gesture declares nothing."""
FLAGGED_MENTION_KINDS: frozenset[str] = frozenset({"person"})
"""The entity kinds whose uncovered mention flags a ``say`` beat (ADR-248)."""
MENTION_FLAG_CHANNELS: frozenset[str] = frozenset({"say"})
"""The channels whose uncovered person mention flags the beat (ADR-250: a private ``think`` is
not one; its mention is still counted)."""
GATING_EXEMPT: frozenset[str] = frozenset({INCOMPLETE})
"""Flags a beat reports that do not by themselves send it to ``gated`` extraction (ADR-250)."""
SCENE_CHANNELS: frozenset[str] = frozenset({"do", "narration", "latent", "message"})
"""The beats whose uncovered mention says the entity takes part in the scene (``present_at``);
in ``say`` and ``think`` a mention is the speaker's reference, a hit with no claim."""
MESSAGE = "message"
"""The channel of a composed message (``detect_message``)."""
THINK_REF = "think:"
"""The ``protected_ref`` prefix of a claim that leaks a private thought (#172)."""
INNER_STATE_CHANNELS: frozenset[str] = frozenset({"say", "do", "narration", "message"})
CHANGE_CATEGORIES: frozenset[str] = frozenset({"movement", "consciousness"})
"""The detector categories whose verb states a change (#518's ``change_cue``; #200 adds
consciousness: passing out, waking)."""
"""The beats the inner-state check reads (#172): every player-facing channel."""

Span = tuple[int | None, int, int]

_DETERMINERS = frozenset(
    {
        "the",
        "a",
        "an",
        "her",
        "his",
        "my",
        "your",
        "their",
        "its",
        "our",
        "this",
        "that",
        "these",
        "those",
        "some",
        "any",
        "every",
        "each",
    }
)
_SUBJECT_PRONOUNS = frozenset({"she", "he", "they", "it"})
_WORD = re.compile(r"[^\W_]+(?:['\u2019][^\W_]+)*", re.UNICODE)
_SENTENCE_END = re.compile(r"[.!?]+")
_CLAUSE_BREAK = re.compile(r"[,;:]")
_CLAUSE_WORDS = frozenset({"but", "because", "while", "although", "though", "whereas"})


# -- the tables ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Lemma:
    """One verb of a detector table: its inflections and its role options."""

    lemma: str
    forms: tuple[str, ...]
    options: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class VerbTable:
    category: str
    predicate: str
    lemmas: tuple[Lemma, ...]
    options: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class Tables:
    verbs: tuple[VerbTable, ...]
    quantity: Mapping[str, Any]
    time: Mapping[str, Any]
    cues: Mapping[str, Any]
    states: tuple[VerbTable, ...] = ()
    """#200: the verb tables of a subject's state (consciousness), detected as ``verbs`` are."""


VERB_CATEGORIES = ("possession", "transfer", "consumption", "injury", "movement")
STATE_CATEGORIES = ("consciousness",)
"""#200: the state verb tables (``Tables.states``): passing out, falling asleep, waking."""


def _table(name: str) -> dict[str, Any]:
    source = resources.files("epistrel.core.verify").joinpath(f"detectors/{name}.json")
    loaded: dict[str, Any] = json.loads(source.read_text("utf-8"))
    return loaded


def _verb_table(category: str) -> VerbTable:
    raw = _table(category)
    lemmas = tuple(
        Lemma(
            str(e["lemma"]),
            tuple(str(f) for f in e["forms"]),
            {k: v for k, v in e.items() if k not in ("lemma", "forms")},
        )
        for e in raw["lemmas"]
    )
    options = {
        k: v for k, v in raw.items() if k not in ("category", "language", "description", "lemmas")
    }
    return VerbTable(category, str(raw["predicate"]), lemmas, options)


@cache
def tables() -> Tables:
    """The English detector tables (``detectors/*.json``)."""
    return Tables(
        tuple(_verb_table(c) for c in VERB_CATEGORIES),
        _table("quantity"),
        _table("time"),
        _table("cues"),
        tuple(_verb_table(c) for c in STATE_CATEGORIES),
    )


def _alternation(words: Sequence[str]) -> str:
    ordered = sorted(set(words), key=lambda w: (-len(w), w))
    return "|".join(r"\s+".join(re.escape(p) for p in w.split()) for w in ordered)


@cache
def _verb_patterns() -> tuple[tuple[VerbTable, Lemma, re.Pattern[str]], ...]:
    found = []
    for table in (*tables().verbs, *tables().states):
        for lemma in table.lemmas:
            pattern = re.compile(rf"(?<![\w'\u2019])(?:{_alternation(lemma.forms)})(?![\w'\u2019])")
            found.append((table, lemma, pattern))
    return tuple(found)


def _number_words() -> dict[str, int]:
    q = tables().quantity
    return {**q["ones"], **q["tens"]}


@cache
def _quantity_pattern() -> re.Pattern[str]:
    q = tables().quantity
    word = _alternation([*q["ones"], *q["tens"]])
    scale = _alternation(list(q["scales"]))
    article = _alternation(list(q["articles"]))
    number = (
        rf"(?:\d[\d,]*(?:\.\d+)?|(?:{word})(?:[\s-]+(?:{word}))*(?:\s+(?:{scale})"
        rf"(?:\s+(?:and\s+)?(?:{word})(?:[\s-]+(?:{word}))*)?)*|{article})"
    )
    units = _alternation(list(q["units"]))
    return re.compile(
        rf"(?<![\w'\u2019])(?P<number>{number})\s+(?P<unit>{units})(?![\w'\u2019])",
        re.IGNORECASE,
    )


def parse_number(text: str) -> int | float | None:
    """``text`` as a number: digits (``1,200``, ``2.5``), number words up to the millions
    (``forty``, ``two hundred and six``, ``three thousand``) or an article (``a dozen``)."""
    q = tables().quantity
    value = " ".join(text.casefold().replace("-", " ").split())
    if not value:
        return None
    if re.fullmatch(r"\d[\d,]*", value):
        return int(value.replace(",", ""))
    if re.fullmatch(r"\d+\.\d+", value):
        return float(value)
    if value in q["articles"]:
        return int(q["articles"][value])
    words = _number_words()
    scales = q["scales"]
    total = 0
    current = 0
    seen = False
    for part in value.split():
        if part == "and":
            continue
        if part in words:
            current += int(words[part])
            seen = True
        elif part == "hundred":
            current = max(current, 1) * 100
            seen = True
        elif part in scales:
            total += max(current, 1) * int(scales[part])
            current = 0
            seen = True
        else:
            return None
    return total + current if seen else None


@cache
def _clock_pattern() -> re.Pattern[str]:
    t = tables().time
    approx = _alternation(list(t["approximators"]))
    named = _alternation(list(t["named"]))
    hours = _alternation([*t["hours"], *(str(n) for n in range(1, 13))])
    fractions = _alternation(list(t["fractions"]))
    meridians = _alternation(list(t["meridians"]))
    clock = (
        rf"(?:{named}"
        rf"|(?:{fractions})\s+(?:{hours})"
        rf"|(?:{hours})\s+o['\u2019]clock(?:\s+(?:{meridians}))?"
        rf"|\d{{1,2}}:\d{{2}}(?:\s*(?:{meridians}))?"
        rf"|(?:{hours})\s*(?:{meridians}))"
    )
    return re.compile(rf"(?<![\w'\u2019])(?:(?:{approx})\s+)?{clock}(?![\w'\u2019])", re.IGNORECASE)


# -- the result ------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DeclaredClaim:
    """A proposition or state effect a beat declared (layer a), as the caller normalized it."""

    id: str
    proposition: Proposition | None = None
    unnormalized: Unnormalizable | None = None
    effect: bool = False
    attribution: ClaimAttribution | None = None
    """#167: the declared claim reports someone's belief or speech act (not the speaker's own
    assertion)."""
    time_text: str | None = None
    """#645: the time as the beat declared it ("4 pm"), which a schedule's create is held at."""


@dataclass(frozen=True, slots=True)
class DetectBeat:
    """One beat of a render: its index, channel (``say``, ``think``, ``do``, ``latent``,
    ``narration``), text, speaker (an entity id, ``narrator`` or ``player``) and declarations."""

    index: int
    channel: str
    text: str
    speaker: str = NARRATOR
    declared: tuple[DeclaredClaim, ...] = ()
    flashback: bool = False
    """#194 (FR-CLOCK-17): a flashback's time expressions are never checked against the present:
    its clock times and time-of-day statements become no claim."""
    input: bool = False
    """#667: the turn input's own ``say`` or ``do``, whoever its actor is (the player or a
    platform-played character): never matched against protected content (see ``_detect_beat``)."""


def shape_of(p: Proposition) -> tuple[Any, ...]:
    """What matching compares: the normalized key and the polarity (valid-time excluded)."""
    return (*p.normalized_key(), p.polarity.value)


def shape_hash(p: Proposition) -> str:
    """``shape_of`` as a hash (ids and literal values never appear in a report)."""
    body = json.dumps(shape_of(p), sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class DetectedClaim:
    """One detected claim (see the module docstring): where it is, which layer and category
    found it, its proposition (or why it has none), what it matched and what it touches."""

    span: Span
    layer: Layer
    category: Category
    channel: str
    speaker: str
    proposition: Proposition | None = None
    unnormalized: Unnormalizable | None = None
    sketch: ClaimSketch | None = None
    matched_declared_id: str | None = None
    matched_thunk_id: str | None = None
    protected_ref: str | None = None
    confidence: float | None = None
    merged: tuple[Layer, ...] = ()
    """Other layers that found the same claim (cross-layer dedup)."""
    attribution: ClaimAttribution | None = None
    """#167: whom the claim attributes its proposition to (declared, or the attribution
    lexicon's cue before its span): checked against the speaker's nested beliefs, never as the
    speaker's own assertion."""
    time_text: str | None = field(default=None, compare=False, repr=False)
    """#645: a declared claim's time as the beat said it (a detector claim's is its sketch's)."""
    recalled: str | None = field(default=None, compare=False, repr=False)
    """#172: a ``recall`` claim's recalled content (never in a payload)."""
    giver: str | None = None
    """#519: the entity that hands the item over, on a transfer's affirmed ``holds`` of its
    recipient when the giver is the clause's subject ("Jenni hands Cal the key"): the
    permission check reads it (a render's own character handing the player's character an
    item is that render's own action)."""

    @property
    def think_leak(self) -> bool:
        """#172: the claim repeats or narrates another character's private thought (a
        ``think:`` reference: the thought side index or the inner-state check)."""
        return self.protected_ref is not None and self.protected_ref.startswith(THINK_REF)

    @property
    def beat(self) -> int | None:
        return self.span[0]

    @property
    def protected(self) -> bool:
        return self.category == "protected_content"

    @property
    def change_cue(self) -> bool:
        """#518: the claim states a change, so it may change its speaker's own fluent from its
        start (``core.verify.rules``' ``fluent_change``): the render declared it, or the movement
        detector found it (a verb of motion), or (#200) the consciousness detector (passing out,
        waking). An extraction-only claim ("never set foot in the
        cellar") states no change: it keeps the contradiction rules' answer."""
        return self.layer == "declared" or (
            self.category in CHANGE_CATEGORIES and "detector" in (self.layer, *self.merged)
        )

    @property
    def matches(self) -> int:
        """How many findings of the other layers matched this declared claim (``merged``)."""
        return len(self.merged) if self.layer == "declared" else 0

    @property
    def shape(self) -> str | None:
        return None if self.proposition is None else shape_hash(self.proposition)

    def payload(self) -> dict[str, Any]:
        """A ``turn_report.detection.claims`` entry: spans, ids and codes only."""
        return {
            "span": list(self.span),
            "layer": self.layer,
            "category": self.category,
            "channel": self.channel,
            "shape": self.shape,
            "unnormalized": None if self.unnormalized is None else self.unnormalized.reason.value,
            "matched_declared_id": self.matched_declared_id,
            "matched_thunk_id": self.matched_thunk_id,
            "protected_ref": self.protected_ref,
            "merged": list(self.merged),
        }


@dataclass(frozen=True, slots=True)
class BeatDetection:
    """What detection found on one beat (``beat = None``: the composed message): its mentions
    (#139's, persisted on the beat's payload by #150), the detector hits by category, the
    noise dropped and the gating flags."""

    beat: int | None
    channel: str
    mentions: tuple[Mention, ...] = ()
    hits: Mapping[str, int] = field(default_factory=dict)
    noise: int = 0
    flags: tuple[str, ...] = ()
    elapsed: tuple[tuple[int, int], ...] = ()
    """#199 (FR-CLOCK-7): the spans of the beat that narrate elapsed time (``elapsed_spans``; a
    ``time`` hit of kind ``elapsed``, never a claim): none on a flashback, whose time is not the
    present's."""

    @property
    def flagged(self) -> bool:
        """Whether ``gated`` extraction reads the beat: a flag other than ``GATING_EXEMPT``."""
        return any(f not in GATING_EXEMPT for f in self.flags)

    @property
    def incomplete(self) -> bool:
        return INCOMPLETE in self.flags

    def mentions_payload(self) -> list[dict[str, Any]]:
        """The beat payload's ``mentions`` (spans and ids, no text; #139's ``as_payload``)."""
        return [m.as_payload() for m in self.mentions]


@dataclass(frozen=True, slots=True)
class Detection:
    """One render's (or one composed message's) detection: its claims in text order and what
    each beat held."""

    claims: tuple[DetectedClaim, ...]
    beats: tuple[BeatDetection, ...]
    protected_index_truncated: bool = False

    def flagged_beats(self) -> tuple[int | None, ...]:
        return tuple(b.beat for b in self.beats if b.flagged)

    def by_layer(self, layer: Layer) -> tuple[DetectedClaim, ...]:
        return tuple(c for c in self.claims if c.layer == layer)

    def counts(self) -> dict[str, int]:
        """``declared`` claims; ``detector_hits`` and ``extraction_claims``, each layer's
        findings (those merged into an earlier layer's claim included); ``matched``, the
        findings that matched a declared claim."""
        return counts_of(self.claims)

    def with_claims(self, claims: Sequence[DetectedClaim]) -> Detection:
        return replace(self, claims=tuple(claims))


def counts_of(claims: Sequence[DetectedClaim]) -> dict[str, int]:
    """``Detection.counts`` over any claims (one render's, or a turn's)."""
    return {
        "declared": sum(1 for c in claims if c.layer == "declared"),
        "detector_hits": sum(1 for c in claims if c.layer == "detector" or "detector" in c.merged),
        "extraction_claims": sum(
            1 for c in claims if c.layer == "extraction" or "extraction" in c.merged
        ),
        "matched": sum(c.matches for c in claims),
    }


@dataclass(frozen=True, slots=True)
class DetectionEnv:
    """What detection reads besides the text: the registry, the story's ``TimeBasis``, the
    ``ResolutionContext`` of each speaker (``context_for``), the protected-content index of
    each speaker (``protected_for``; ``None``: none, as for a seed), the scene's place (#137;
    ``None``: no scene known), each entity's current placement, and the open thunks."""

    registry: Registry
    basis: TimeBasis
    context_for: Callable[[str], ResolutionContext]
    protected_for: Callable[[str], ProtectedIndex | None] = lambda _speaker: None
    scene_entity: str | None = None
    placement: Mapping[str, str] = field(default_factory=dict)
    open_thunks: Sequence[tuple[str, ThunkSketch]] = ()
    introductions: Introductions | None = None
    """The turn's minted ids for new places and objects (``core.verify.introduce``, #479);
    ``None``: nothing is minted (an eval, the shadow job)."""
    private: tuple[PrivateRecord, ...] = ()
    """#172: the characters' private records (their ``think``s and belief statements) the
    thought side index and the inner-state check read (``core.verify.protected``)."""
    states: tuple[TrackedState, ...] = ()
    """#191: the story's States (``core.states.verify.tracked``): a lone quantity naming a
    number State in a sentence that states a balance is a ``state_value`` claim."""
    scope_keys: frozenset[str] = frozenset()
    """#191: the story's characters, the scope keys of a per-character State."""
    unconscious: Mapping[str, str] = field(default_factory=dict)
    """#200: the entities canon holds unconscious at the turn's start, with the ``kind`` each
    is in (``core.epistemic.scene.unconscious_kinds``): a waking ends that kind."""

    def with_private(self, records: Sequence[PrivateRecord]) -> DetectionEnv:
        """This environment with ``records`` added to its private records (a render's
        ``think`` beats, after it)."""
        known = {r.ref for r in self.private}
        return replace(self, private=(*self.private, *(r for r in records if r.ref not in known)))


# -- the detector pass -----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Token:
    start: int
    end: int
    word: str
    sentence: int
    clause: int


def _tokens(text: str) -> list[_Token]:
    found: list[_Token] = []
    sentence = clause = 0
    last = 0
    for match in _WORD.finditer(text):
        between = text[last : match.start()]
        if found and _SENTENCE_END.search(between):
            sentence += 1
            clause += 1
        elif found and _CLAUSE_BREAK.search(between):
            clause += 1
        word = match.group().casefold().replace("\u2019", "'")
        if word in _CLAUSE_WORDS and found:
            clause += 1
        found.append(_Token(match.start(), match.end(), word, sentence, clause))
        last = match.end()
    return found


def _token_at(tokens: Sequence[_Token], offset: int) -> int | None:
    for i, token in enumerate(tokens):
        if token.start <= offset < token.end:
            return i
        if token.start > offset:
            return i
    return None


def _phrase_in(words: Sequence[str], phrase: str) -> bool:
    parts = phrase.split()
    n = len(parts)
    return any(list(words[i : i + n]) == parts for i in range(len(words) - n + 1))


def _suppressed(text: str, tokens: Sequence[_Token], at: int) -> bool:
    """A question, a conditional or a modal before ``tokens[at]`` in its clause."""
    cues = tables().cues
    token = tokens[at]
    end = text.find("?", token.end)
    stop = _SENTENCE_END.search(text, token.end)
    if end != -1 and (stop is None or stop.start() >= end):
        return True
    before = [t.word for t in tokens[:at] if t.clause == token.clause]
    if any(_phrase_in(before, c) for c in cues["conditionals"]):
        return True
    return any(_phrase_in(before, m) for m in cues["modals"])


def _negated(tokens: Sequence[_Token], at: int) -> bool:
    negation = frozenset(tables().cues["negation"])
    token = tokens[at]
    return any(t.word in negation for t in tokens[:at] if t.clause == token.clause)


@dataclass(slots=True)
class _Beat:
    """The working state of one beat's detector pass."""

    index: int | None
    channel: str
    text: str
    speaker: str
    context: ResolutionContext
    tokens: list[_Token]
    mentions: list[Mention]
    hits: dict[str, int] = field(default_factory=dict)
    noise: int = 0
    risky: set[str] = field(default_factory=set)
    """Risk categories that flag the beat: an unmatched claim's, or a hit that could not
    become a claim (an unresolved argument), never a suppressed one."""
    used: set[str] = field(default_factory=set)
    uncovered: bool = False
    """An uncovered mention that became no claim (``UNCOVERED_MENTION``)."""
    sketches: list[tuple[str, ClaimSketch, tuple[int, int]]] = field(default_factory=list)
    givers: dict[int, str] = field(default_factory=dict)
    """#519: a transfer sketch's giver, by its index in ``sketches``."""
    requests: set[int] = field(default_factory=set)
    """ADR-257: the token indices of verbs read as a request or an offer (no claim, no flag)."""

    def hit(self, category: str) -> None:
        self.hits[category] = self.hits.get(category, 0) + 1


def _usable(m: Mention) -> bool:
    return m.entity_id is not None and m.kind is not MentionKind.GROUP


def _actor(beat: _Beat) -> str | None:
    if beat.speaker in (NARRATOR,):
        return None
    if beat.speaker == PLAYER:
        return beat.context.player_id
    return beat.speaker


def _head(beat: _Beat, mention: Mention) -> str:
    """#611: a mention's last word, lowercased (``the text`` → ``text``)."""
    words = beat.text[mention.span[0] : mention.span[1]].lower().split()
    return words[-1].strip(".,;:!?\"'") if words else ""


def _kind_of(beat: _Beat, entity_id: str) -> str | None:
    entry = beat.context.index.get(entity_id)
    return None if entry is None else entry.kind


def _subject(beat: _Beat, start: int, sentence: int) -> str | None:
    before = [
        m
        for m in beat.mentions
        if _usable(m) and m.span[1] <= start and _sentence_of(beat, m.span[0]) == sentence
    ]
    if beat.channel == "do":
        if not before:
            return _actor(beat)
        first = before[-1]
        word = beat.text[first.span[0] : first.span[1]].casefold()
        at = _token_at(beat.tokens, first.span[0])
        initial = at is not None and (at == 0 or beat.tokens[at - 1].sentence != sentence)
        if word in _SUBJECT_PRONOUNS and initial and _actor(beat) is not None:
            return _actor(beat)
    if not before:
        return None
    return before[-1].entity_id


def _sentence_of(beat: _Beat, offset: int) -> int | None:
    at = _token_at(beat.tokens, offset)
    return None if at is None else beat.tokens[at].sentence


def _clause_of(beat: _Beat, offset: int) -> int | None:
    at = _token_at(beat.tokens, offset)
    return None if at is None else beat.tokens[at].clause


def _following(
    beat: _Beat, end: int, clause: int, kinds: frozenset[str] | None, *, skip: set[str]
) -> list[Mention]:
    return [
        m
        for m in beat.mentions
        if _usable(m)
        and m.span[0] >= end
        and _clause_of(beat, m.span[0]) == clause
        and m.entity_id not in skip
        and (kinds is None or _kind_of(beat, str(m.entity_id)) in kinds)
    ]


def _object_kinds(registry: Registry, predicate: str) -> frozenset[str] | None:
    from epistrel.core.verify.normalize import predicate_for

    found = predicate_for(registry, predicate)
    if found is None or found.object_type == ANY:
        return None
    return frozenset({found.object_type})


def _after_word(beat: _Beat, end: int, clause: int, words: Sequence[str]) -> Mention | None:
    """The first usable mention right after one of ``words`` following ``end`` in the clause."""
    wanted = frozenset(words)
    for i, token in enumerate(beat.tokens):
        if token.start < end or token.clause != clause or token.word not in wanted:
            continue
        for m in beat.mentions:
            if _usable(m) and m.span[0] >= token.end:
                nxt = beat.tokens[i + 1] if i + 1 < len(beat.tokens) else None
                if nxt is not None and m.span[0] <= nxt.end + 8:
                    return m
                break
    return None


_IDIOM = "\x00idiom"
"""``_untracked``'s answer for a phrase that names no item ("her gaze")."""
_DEFINITE = frozenset(
    {"the", "her", "his", "my", "your", "their", "its", "our", "this", "that", "these", "those"}
)
_PHRASE_ENDS = frozenset(
    {
        "from", "to", "on", "onto", "into", "in", "at", "with", "off", "down", "up", "away",
        "back", "out", "over", "and", "or", "but", "as", "again", "then", "without", "toward",
        "towards", "across", "through", "by", "for", "of", "under", "behind", "beside", "near",
        "before", "after", "so", "until", "around", "against", "between", "like", "while",
    }
)  # fmt: skip


@cache
def _not_items() -> frozenset[str]:
    """The possession table's ``not_items``: heads that name no item ("gaze", "chin", "sip")."""
    return frozenset(_table("possession").get("not_items", ()))


@cache
def _money_words() -> frozenset[str]:
    """ADR-252: money nouns, never minted as an item (``possession.json``'s ``money_words``)."""
    return frozenset(_table("possession").get("money_words", ()))


def _numeric(word: str) -> bool:
    return word[:1].isdigit() or word in _number_words()


def no_item(words: Sequence[str]) -> bool:
    """Whether a noun phrase's words (after its determiner) name nothing to mint as an object:
    an idiom's head (the possession table's ``not_items``: "a chance", "a sip", ADR-249), an
    amount (a digit or a number word, ADR-251) or money (``money_words``, ADR-252). FR-VERIFY-16
    (#1160): a declared indefinite object keeps these guard rails."""
    if not words:
        return False
    head = words[-1]
    return head in _not_items() or head in _money_words() or any(_numeric(w) for w in words)


def _untracked(beat: _Beat, start: int, end: int, clause: int) -> str | None:
    """ADR-249 (#1137): what follows an ownership or handover verb when no tracked item does.
    ``_IDIOM`` when the phrase's head names no item ("holds Wren's gaze", "takes a slow sip");
    a definite phrase's text to mint (#479: "her glass" → "the glass"), which ``normalize``
    turns into a new item when nothing the story holds matches; else ``None`` (an indefinite
    "a glass", an amount "the 50 gold toll", or nothing at all, as before: the hit can become
    no claim). A body part or the like right before the verb ("her chin lifting") is the idiom
    too."""
    before = [t for t in beat.tokens if t.end <= start and t.clause == clause]
    if before and before[-1].word in _not_items():
        return _IDIOM
    after = [t for t in beat.tokens if t.start >= end and t.clause == clause]
    if not after:
        return None
    first = after[0]
    definite = first.word in _DEFINITE
    possessed = first.word.endswith(("'s", "s'"))
    words: list[str] = []
    for t in after[1:] if definite or possessed or first.word in _DETERMINERS else after:
        if t.word in _PHRASE_ENDS or t.word.endswith("ly") or len(words) == 3:
            break
        if any(_usable(m) and m.span[0] < t.end and t.start < m.span[1] for m in beat.mentions):
            break
        if words and _numeric(t.word):
            break  # "the stairs two at a time": a number after the noun starts another phrase
        words.append(t.word)
    if not words:
        return None
    if words[-1] in _not_items():
        return _IDIOM
    if any(_numeric(w) for w in words) or words[-1] in _money_words():
        return None  # an amount or money ("the 50 gold toll", "the coins") is no item: the
        # quantity detectors and State effects own it (ADR-252)
    return "the " + " ".join(words) if definite else None


REQUEST_CATEGORIES: frozenset[str] = frozenset({"possession", "transfer"})
"""ADR-257 (#1137): the verb tables whose verb in a request or an offer claims nothing."""
REQUEST_CHANNELS: frozenset[str] = frozenset({"say", "think"})
"""ADR-257: the channels whose words are the speaker's own, so a request or an offer is theirs.
A ``do`` beat's bare verb ("take the lantern", a player's input) is the act itself."""
_QUOTES = frozenset('"“”')


@cache
def _requests() -> Mapping[str, frozenset[str]]:
    """ADR-257: the possession table's ``requests`` word lists (leads, openers, offers,
    coordinators, handover)."""
    raw: Mapping[str, Sequence[str]] = _table("possession").get("requests", {})
    return {k: frozenset(v) for k, v in raw.items()}


def _utterance(beat: _Beat, at: int) -> int:
    """The index of the first token of ``tokens[at]``'s sentence, or of the quotation it is in
    when one opens inside the sentence (``she says, "Hand me…"``)."""
    sentence = beat.tokens[at].sentence
    i = at
    while i > 0 and beat.tokens[i - 1].sentence == sentence:
        if any(c in _QUOTES for c in beat.text[beat.tokens[i - 1].end : beat.tokens[i].start]):
            break
        i -= 1
    return i


def _requested(beat: _Beat, lemma: Lemma, start: int, end: int, at: int) -> bool:
    """ADR-257 (#1137): whether the verb at ``tokens[at]`` is asked for or offered, not done: a
    base form (``lemma.lemma``: "hand", never "hands" or "handed") whose clause holds an offer
    or a question asking for it before it ("I'll throw in the wick", "can you hand me…"), opens
    with an opener ("let me take that"), or that opens its sentence or quotation with only
    leads ("please", "just", "don't") and comma-set capitalized address ("Dov, hand me…")
    before it: an imperative. An imperative led by a handover word ("Here, take it") is an act
    happening now, not a request. A base form right after a coordinator follows an earlier
    request of its sentence ("hand me the map and hold the lantern"). ADR-260: an earlier
    comma-set clause opening with a ``subordinators`` word may come before an imperative
    ("Juno, if you want something useful, go lend Tobin a hand")."""
    if " ".join(beat.text.casefold()[start:end].split()) != lemma.lemma:
        return False
    cues = _requests()
    token = beat.tokens[at]
    first = _utterance(beat, at)
    clause = [t.word for t in beat.tokens[first:at] if t.clause == token.clause]
    if any(_phrase_in(clause, p) for p in cues.get("offers", ())):
        return True
    leads = cues.get("leads", frozenset())
    k = 0
    while k < len(clause) and clause[k] in leads:
        k += 1
    opened = clause[k:]
    if any(opened[: len(p.split())] == p.split() for p in cues.get("openers", ())):
        return True
    joined = at > first and beat.tokens[at - 1].word in cues.get("coordinators", ())
    if joined and any(first <= r < at for r in beat.requests):
        return True
    if opened:
        return False
    handover = cues.get("handover", frozenset())
    opening: dict[int, str] = {}
    for t in beat.tokens[first:at]:
        opening.setdefault(t.clause, t.word)
    subordinate = cues.get("subordinators", frozenset())
    leading = {c for c, w in opening.items() if c != token.clause and w in subordinate}
    for t in beat.tokens[first:at]:
        if t.clause in leading:
            continue  # ADR-260: "if you want something useful, go lend …"
        if t.word in handover:
            return False  # "Here, take it": a handover happening now
        address = t.clause != token.clause and beat.text[t.start].isupper() and t.word != "i"
        if t.word not in leads and not address:
            return False
    return True


@cache
def _forecasts() -> Mapping[str, frozenset[str]]:
    """ADR-260: the time table's ``forecasts`` word lists (future_rules, forecasts, hedges,
    deadlines)."""
    raw: Mapping[str, Any] = tables().time.get("forecasts", {})
    return {k: frozenset(v) for k, v in raw.items() if isinstance(v, list)}


def _hedge_tokens(beat: _Beat) -> set[int]:
    """ADR-260 (#1137): the token indices of the beat's several-word hedges ("give or take"):
    a verb there is the hedge's word, not a verb of the sentence."""
    words = [t.word for t in beat.tokens]
    found: set[int] = set()
    for phrase in _forecasts().get("hedges", frozenset()):
        parts = phrase.split()
        if len(parts) < 2:
            continue
        for i in range(len(words) - len(parts) + 1):
            if words[i : i + len(parts)] == parts:
                found.update(range(i, i + len(parts)))
    return found


def _utterance_end(beat: _Beat, at: int) -> int:
    """The index past the last token of ``tokens[at]``'s sentence, or of the quotation it is in
    when one closes inside the sentence (``_utterance``'s other end)."""
    sentence = beat.tokens[at].sentence
    i = at + 1
    while i < len(beat.tokens) and beat.tokens[i].sentence == sentence:
        if any(c in _QUOTES for c in beat.text[beat.tokens[i - 1].end : beat.tokens[i].start]):
            break
        i += 1
    return i


def _subject_word(beat: _Beat, t: _Token) -> bool:
    """ADR-260: whether ``t`` opens a clause with a subject of its own (a pronoun, a
    determiner or a name: "she's hurt", "the tide turned", "Halvard says"), so the clause states
    something rather than asking for it."""
    head = t.word.split("'")[0]
    subjects = _requests().get("subjects", frozenset())
    return head in subjects or t.word in _DETERMINERS or beat.text[t.start].isupper()


def _name_starts(beat: _Beat, t: _Token) -> bool:
    return any(_usable(m) and m.span[0] == t.start for m in beat.mentions)


def _name_ends(beat: _Beat, t: _Token) -> bool:
    return any(_usable(m) and m.span[1] == t.end for m in beat.mentions)


def _vocative_at(beat: _Beat, t: _Token) -> bool:
    return any(
        m.span[0] == t.start and m.kind is not MentionKind.PRONOUN and _vocative(beat, m)
        for m in beat.mentions
    )


_FUNCTION_CUES = ("prepositions", "coordinators", "leads", "subordinators", "relatives")
"""#1202: the ``requests`` word lists that are no part of a noun phrase."""


def _subject_end(beat: _Beat, k: int, end: int) -> int | None:
    """#1202 (ADR-271): the index of the last token of the name or ``subjects`` pronoun that
    ``tokens[k]`` opens, or ``None`` when it opens neither or the name is a possessive ("the
    bread Mirela's sister baked" reads Mirela's: the token runs on past the name)."""
    t = beat.tokens[k]
    if t.word in _requests().get("subjects", frozenset()):
        return k
    starts = [m for m in beat.mentions if _usable(m) and m.span[0] == t.start]
    if not starts:
        return None
    stop = max(m.span[1] for m in starts)
    for j in range(k, end):
        if beat.tokens[j].end >= stop:
            return j if beat.tokens[j].end == stop else None
    return None


def _adverb(word: str) -> bool:
    """#1212 (ADR-272): an adverb between a zero relative's subject and its verb ("the letter
    Mirela once wrote"): a ``requests`` ``adverbs`` word or an ``-ly`` word."""
    return word in _requests().get("adverbs", frozenset()) or (
        len(word) > 4 and word.endswith("ly")
    )


def _zero_relative(beat: _Beat, i: int, verb: int, end: int) -> bool:
    """#1202 (ADR-271): whether ``tokens[i]`` opens a relative clause with no relative word
    after the request's object ("hand Tobin the letter Mirela wrote", "the knife he used"): a
    name (not a possessive) or a ``subjects`` pronoun right after a noun of a noun phrase the
    request opened (the words from its last determiner after the verb up to it hold no
    preposition, coordinator, lead, subordinator or relative: "a hand so long as Halvard" is
    not one), with a word of the clause after it that is no such function word. ADR-272
    (#1212): the subject may be several joined by "and"/"or" ("the letter Mirela and Halvard
    wrote"), and an adverb may stand before that word ("the letter Mirela once wrote") when the
    word after the adverb is no function word and opens no subject ("the bread Mirela once she
    is back" is not one)."""
    cues = _requests()
    if i - 1 <= verb:
        return False  # right after the verb: its indirect object ("give Mirela the key")
    t = beat.tokens[i]
    stop = _subject_end(beat, i, end)
    if stop is None:
        return False
    joins = cues.get("coordinators", frozenset()) - {"then"}
    while (
        stop + 2 < end
        and beat.tokens[stop + 1].word in joins
        and beat.tokens[stop + 1].clause == t.clause
        and (joined := _subject_end(beat, stop + 2, end)) is not None
    ):
        stop = joined  # #1212: "Mirela and Halvard", "Mirela or Halvard"
    after = stop + 1
    if after >= end or beat.tokens[after].clause != t.clause:
        return False  # "pass the bread, Mirela" or a name ending the request
    function = frozenset().union(*(cues.get(k, frozenset()) for k in _FUNCTION_CUES), _DETERMINERS)
    word = beat.tokens[after].word
    if _adverb(word) and after + 1 < end and beat.tokens[after + 1].clause == t.clause:
        nxt = beat.tokens[after + 1]
        if nxt.word not in function and not _subject_word(beat, nxt):
            word = nxt.word  # #1212: "Mirela once wrote"
    if word in function:
        return False
    opened = [k for k in range(verb + 1, i) if beat.tokens[k].word in _DETERMINERS]
    start = opened[-1] + 1 if opened else _past_indirect_object(beat, verb + 1, i, joins)
    noun = [beat.tokens[k].word for k in range(start, i)]
    return _object_phrase(noun, function)


_PHRASE_PREPOSITIONS = frozenset({"of", "from", "for", "with", "in"})
"""#1235 (ADR-278): prepositions a request's object noun phrase may run over ("letters from
home", "a cup of tea")."""


def _object_phrase(noun: Sequence[str], function: frozenset[str]) -> bool:
    """#1202 (ADR-271): whether ``noun``, the words between a request's object opening and a
    name, is a noun phrase: no function word in it. #1235 (ADR-278): except a
    ``_PHRASE_PREPOSITIONS`` word inside it, neither first nor last ("letters from home", "the
    letters from home"), so the name after it opens a zero relative; a preposition right before
    the name keeps the name its object ("bread for Mirela")."""
    inner = range(1, len(noun) - 1)
    return bool(noun) and all(
        word not in function or (k in inner and word in _PHRASE_PREPOSITIONS)
        for k, word in enumerate(noun)
    )


_OBJECT_PRONOUNS = frozenset({"me", "him", "her", "us", "them", "you"})
"""#1228 (ADR-275): pronouns that stand as a request's indirect object ("fetch me bread")."""


def _past_indirect_object(beat: _Beat, k: int, i: int, joins: frozenset[str]) -> int:
    """#1228 (ADR-275): where a noun phrase with no determiner (a bare plural, a mass noun or a
    numeral: "fetch Tobin bread", "hand Tobin two letters") starts, for a name at ``tokens[i]``:
    after the request's indirect object when one opens at ``tokens[k]`` (a name, a ``subjects``
    or object pronoun, or several names joined by "and"/"or"), else at ``k``."""
    if beat.tokens[k].word in _OBJECT_PRONOUNS:
        return k + 1
    stop = _subject_end(beat, k, i)
    if stop is None:
        return k
    while (
        stop + 2 < i
        and beat.tokens[stop + 1].word in joins
        and (joined := _subject_end(beat, stop + 2, i)) is not None
    ):
        stop = joined
    return stop + 1


def _asked_of(beat: _Beat, mention: Mention) -> bool:
    """ADR-260 (#1137): whether a present person named in a ``say`` beat is named inside a
    request to the hearer, not referred to by a statement: the mention follows a verb ADR-257
    read as asked for or offered (``_Beat.requests``) in the same sentence or quotation, and
    the rest of that sentence after the verb is the request's: a clause after it opens with a
    ``subordinators`` word ("before Halvard eats the lot of it", "while you're at it"), a
    coordinated or led request with no subject of its own ("and keep an eye on the sky"), or a
    name said to the hearer; and no ``relatives`` word ("who", "since") or "that" before a
    subject opens a statement inside it. A name of someone not in the scene, or a sentence with
    a statement beside the request ("Mirela took the bread, so give Tobin a hand", "Give Mirela
    a hand, she's hurt"), is read as before, as is any name when no scene is known."""
    present = beat.context.present
    if mention.entity_id is None or present is None or mention.entity_id not in present:
        return False
    at = _token_at(beat.tokens, mention.span[0])
    if at is None:
        return False
    first = _utterance(beat, at)
    verbs = [r for r in beat.requests if first <= r < at]
    if not verbs:
        return False
    cues = _requests()
    subordinate = cues.get("subordinators", frozenset())
    coordinators = cues.get("coordinators", frozenset())
    joining = coordinators | cues.get("leads", frozenset())
    relatives = cues.get("relatives", frozenset())
    end = _utterance_end(beat, at)
    for i in range(min(verbs) + 1, end):
        t = beat.tokens[i]
        nxt = beat.tokens[i + 1] if i + 1 < end else None
        if t.word in relatives or (t.word == "that" and nxt and _subject_word(beat, nxt)):
            return False  # "the key that Halvard lost": a statement about someone
        same = t.clause == beat.tokens[i - 1].clause
        if same and _zero_relative(beat, i, min(verbs), end):
            return False  # #1202: "the letter Mirela wrote", a statement about someone
        if same and t.word in coordinators and nxt and _subject_word(beat, nxt):
            listed = _name_ends(beat, beat.tokens[i - 1]) and _name_starts(beat, nxt)
            if not listed:  # "… and Halvard will steer"; a list "Mirela and Tobin" is not
                return False
        if same or t.word in subordinate:
            continue
        if _vocative_at(beat, t):
            continue
        j = i
        while j < end and beat.tokens[j].word in joining:
            j += 1
        if j == i or (j < end and _subject_word(beat, beat.tokens[j])):
            return False  # a clause of its own beside the request: a statement
    return True


def _verb_hits(beat: _Beat, registry: Registry, env: DetectionEnv) -> None:
    taken: list[tuple[int, int]] = []
    hedged = _hedge_tokens(beat) if beat.channel in REQUEST_CHANNELS else set()
    hits = []
    for table, lemma, pattern in _verb_patterns():
        for match in pattern.finditer(beat.text.casefold()):
            hits.append((match.start(), match.end(), table, lemma))
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    for start, end, table, lemma in hits:
        if any(start < b and a < end for a, b in taken):
            continue
        if any(m.span[0] < end and start < m.span[1] for m in beat.mentions if _usable(m)):
            continue
        at = _token_at(beat.tokens, start)
        if at is None:
            continue
        if at > 0 and beat.tokens[at - 1].word in _DETERMINERS:
            continue
        if _remaining(beat, table, lemma, at):
            continue  # #633: "500 gold left" is what remains, not a departure
        if lemma.options.get("bare") and _continues(beat, end, at):
            continue  # #200: "came to the diner" is movement, "came to" alone a waking
        taken.append((start, end))
        token = beat.tokens[at]
        beat.hit(table.category)
        if beat.channel in REQUEST_CHANNELS and at in hedged:
            beat.noise += 1  # ADR-260: "give or take" is a hedge, nothing changes hands
            continue
        if (
            table.category in REQUEST_CATEGORIES
            and beat.channel in REQUEST_CHANNELS
            and _requested(beat, lemma, start, end, at)
        ):
            # ADR-257: asked for or offered, nothing changes hands. Read before the question
            # cue, so "Could you give Mirela a hand?" is a request whose names ADR-260 reads.
            beat.requests.add(at)
            beat.noise += 1
            continue
        if _suppressed(beat.text, beat.tokens, at):
            beat.noise += 1
            continue
        negated = _negated(beat.tokens, at)
        polarity = Polarity.NEGATED if negated else Polarity.AFFIRMED
        made = _verb_claims(beat, table, lemma, start, end, token, polarity, registry, env)
        if not made:
            beat.noise += 1
            beat.risky.add(table.category)


def _remaining(beat: _Beat, table: VerbTable, lemma: Lemma, at: int) -> bool:
    """#633: a ``remaining_forms`` word ("left") right after a number or a quantifier (or one
    word after it: "500 gold left"), in a clause that holds or has something before it ("Cal
    has 500 gold left", "there's nothing left"), means remaining: no verb of the table."""
    rule = table.options.get("remaining")
    token = beat.tokens[at]
    if not rule or token.word not in lemma.options.get("remaining_forms", ()):
        return False
    before = [t.word for t in beat.tokens[:at] if t.clause == token.clause]
    numbers = _number_words()
    quantifiers = frozenset(rule.get("quantifiers", ()))

    def counted(word: str) -> bool:
        return word.isdigit() or word in numbers or word in quantifiers

    if not any(counted(w) for w in before[-2:]):
        return False
    holders = frozenset(rule.get("holders", ()))
    return any(w in holders for w in before)


def _continues(beat: _Beat, end: int, at: int) -> bool:
    """Whether a word follows ``end`` in the clause of ``beat.tokens[at]``."""
    clause = beat.tokens[at].clause
    return any(t.start >= end and t.clause == clause for t in beat.tokens)


def _consciousness(
    beat: _Beat,
    lemma: Lemma,
    subject: str | None,
    polarity: Polarity,
    span: tuple[int, int],
    env: DetectionEnv,
) -> bool:
    """#200: ``unconscious(subject)`` with its ``kind`` (see the module docstring); a waking is
    a negated one of the kind the subject is in. A negated verb asserts nothing."""
    if subject is None or polarity is Polarity.NEGATED:
        return False
    state = str(lemma.options.get("state", "unconscious"))
    if state == "awake":
        kind = env.unconscious.get(subject) or str(lemma.options.get("ends", "asleep"))
        claim = _sketch(subject, "unconscious", None, Polarity.NEGATED, span, {"kind": kind})
    else:
        claim = _sketch(subject, "unconscious", None, polarity, span, {"kind": state})
    beat.sketches.append(("consciousness", claim, span))
    beat.used.add(subject)
    return True


def _sketch(
    subject: str,
    relation: str,
    obj: str | None,
    polarity: Polarity,
    span: tuple[int, int],
    qualifiers: Mapping[str, Any] | None = None,
    *,
    obj_text: str | None = None,
) -> ClaimSketch:
    return ClaimSketch(
        relation_text=relation,
        subject_id=subject,
        object_id=obj,
        object_text=obj_text,
        polarity=polarity,
        span=span,
        qualifiers=dict(qualifiers or {}),
    )


def _leaves_place(
    beat: _Beat, table: VerbTable, lemma: Lemma, end: int, place: Mention
) -> bool | None:
    """Whether a movement verb leaves the place it names (#440): ``True`` after a source marker
    ("out of the orchard") or as a departure verb's object ("left the orchard"); ``False`` when
    the subject reaches it (any other movement, or a departure toward a destination marker,
    "fled to the barn"); ``None`` when a departure verb's place follows another word ("fled
    through the orchard"), which asserts nothing."""
    articles = frozenset(table.options.get("articles", ()))
    between = [
        t.word
        for t in beat.tokens
        if t.start >= end and t.end <= place.span[0] and t.word not in articles
    ]
    if between and between[-1] in table.options.get("destination_markers", ()):
        return False
    for marker in table.options.get("source_markers", ()):
        words = marker.split()
        if between[-len(words) :] == words:
            return True
    if not lemma.options.get("departure"):
        return False
    return True if not between else None


def _verb_claims(
    beat: _Beat,
    table: VerbTable,
    lemma: Lemma,
    start: int,
    end: int,
    token: _Token,
    polarity: Polarity,
    registry: Registry,
    env: DetectionEnv,
) -> bool:
    subject = _subject(beat, start, token.sentence)
    span = (start, end)
    category = table.category
    if category == "injury":
        hurts = lemma.options.get("hurts", "object")
        if hurts == "subject":
            if subject is None:
                return False
            beat.sketches.append(
                (category, _sketch(subject, "injured", None, polarity, span), span)
            )
            beat.used.add(subject)
            return True
        victims = _following(beat, end, token.clause, frozenset({"person"}), skip=set())
        if not victims:
            return False
        victim = str(victims[0].entity_id)
        qualifiers = {"cause": subject} if subject is not None and subject != victim else {}
        beat.sketches.append(
            (category, _sketch(victim, "injured", None, polarity, span, qualifiers), span)
        )
        beat.used |= {victim, *([subject] if subject else [])}
        return True
    if category == "consciousness":
        return _consciousness(beat, lemma, subject, polarity, span, env)
    if subject is None:
        return False
    if category == "movement":
        places = _following(beat, end, token.clause, frozenset({"place"}), skip={subject})
        if places:
            place = str(places[0].entity_id)
            leaving = _leaves_place(beat, table, lemma, end, places[0])
            if leaving is None:
                return False
            if leaving and polarity is Polarity.NEGATED:
                return False
            located = Polarity.NEGATED if leaving else polarity
            beat.sketches.append(
                (category, _sketch(subject, "located_at", place, located, span), span)
            )
            beat.used |= {subject, place}
            return True
        departure = bool(lemma.options.get("departure")) or any(
            t.word in table.options.get("departure_cues", ())
            for t in beat.tokens
            if t.start >= end and t.clause == token.clause
        )
        current = env.placement.get(subject)
        if not departure or current is None or polarity is Polarity.NEGATED:
            return False
        beat.sketches.append(
            (category, _sketch(subject, "located_at", current, Polarity.NEGATED, span), span)
        )
        beat.used.add(subject)
        return True
    item_kinds = _object_kinds(registry, table.predicate)
    if category == "transfer":
        return _transfer(beat, table, lemma, subject, end, token, polarity, span, item_kinds)
    objects = _following(beat, end, token.clause, item_kinds, skip={subject})
    if not objects and category == "possession":
        found = _untracked(beat, start, end, token.clause)
        if found is None:
            return False
        if found == _IDIOM:
            beat.noise += 1  # "holds her gaze": no possession, no claim (ADR-249)
            return True
        sketch = _sketch(subject, table.predicate, None, polarity, span, obj_text=found)
        beat.sketches.append((category, sketch, span))
        beat.used.add(subject)
        return True
    if not objects:
        return False
    obj = str(objects[0].entity_id)
    beat.sketches.append((category, _sketch(subject, table.predicate, obj, polarity, span), span))
    beat.used |= {subject, obj}
    return True


def _transfer(
    beat: _Beat,
    table: VerbTable,
    lemma: Lemma,
    subject: str,
    end: int,
    token: _Token,
    polarity: Polarity,
    span: tuple[int, int],
    item_kinds: frozenset[str] | None,
) -> bool:
    recipient_cues = table.options.get("recipient_cues", ())
    giver_cues = table.options.get("giver_cues", ())
    direction = lemma.options.get("direction", "give")
    if direction == "take":
        giver_m = _after_word(beat, end, token.clause, giver_cues)
        giver = None if giver_m is None else str(giver_m.entity_id)
        items = _following(beat, end, token.clause, item_kinds, skip={subject, giver or ""})
        named = None
        if not items:
            named = _untracked(beat, span[0], end, token.clause)
            if named is None:
                return False
            if named == _IDIOM:
                beat.noise += 1  # no item changes hands (ADR-249)
                return True
        item = str(items[0].entity_id) if items else None
        held = _sketch(subject, "holds", item, polarity, span, obj_text=named)
        beat.sketches.append(("transfer", held, span))
        if giver is not None and polarity is Polarity.AFFIRMED:
            given = _sketch(giver, "holds", item, Polarity.NEGATED, span, obj_text=named)
            beat.sketches.append(("transfer", given, span))
        beat.used |= {subject, *([item] if item else []), *([giver] if giver else [])}
        return True
    recipient_m = _after_word(beat, end, token.clause, recipient_cues)
    people = _following(beat, end, token.clause, None, skip={subject})
    items = [
        m for m in people if item_kinds is None or _kind_of(beat, str(m.entity_id)) in item_kinds
    ]
    messages = lemma.options.get("messages", ())
    if messages and any(_head(beat, m) in messages for m in items):
        # #611: "Olivia sent the text": a communication, not an item changing hands.
        return False
    recipient = None if recipient_m is None else str(recipient_m.entity_id)
    if recipient is None:
        others = [m for m in people if m not in items]
        recipient = None if not others else str(others[0].entity_id)
    items = [m for m in items if str(m.entity_id) != recipient]
    named = None
    if not items:
        if recipient is None:
            return False  # ADR-252: "passes the jogger", "hands over the coins": no handover
        named = _untracked(beat, span[0], end, token.clause)
        if named is None:
            return False
        if named == _IDIOM:
            beat.noise += 1  # no item changes hands (ADR-249)
            return True
    item = str(items[0].entity_id) if items else None
    if recipient is not None:
        if polarity is Polarity.AFFIRMED:
            beat.givers[len(beat.sketches)] = subject
        held = _sketch(recipient, "holds", item, polarity, span, obj_text=named)
        beat.sketches.append(("transfer", held, span))
    if polarity is Polarity.AFFIRMED:
        given = _sketch(subject, "holds", item, Polarity.NEGATED, span, obj_text=named)
        beat.sketches.append(("transfer", given, span))
    beat.used |= {subject, *([item] if item else []), *([recipient] if recipient else [])}
    return True


def _quantity_hits(beat: _Beat) -> list[tuple[int, int, TypedLiteral]]:
    return quantity_spans(beat.text)


def quantity_spans(text: str) -> list[tuple[int, int, TypedLiteral]]:
    """Every amount with a known unit in ``text`` (``forty arrows`` is not one: the unit table
    is the detector's), as ``(start, end, quantity literal)``; the unit is its lemma."""
    q = tables().quantity
    found = []
    for match in _quantity_pattern().finditer(text):
        number = parse_number(match.group("number"))
        if number is None:
            continue
        unit = match.group("unit").casefold()
        unit = str(q["unit_lemmas"].get(unit, unit))
        literal = TypedLiteral(kind=LiteralKind.QUANTITY, value=number, unit=unit)
        found.append((match.start(), match.end(), literal))
    return found


def parse_quantities(text: str) -> list[TypedLiteral]:
    """The quantity literals in ``text`` (``quantity_spans`` without the offsets): #148's
    deterministic parse, for a reader re-reading a detected span (#192's State proposals)."""
    return [literal for _, _, literal in quantity_spans(text)]


def render_quantity(literal: TypedLiteral) -> str:
    """A quantity literal as a ``quantity`` qualifier value: ``<number> <unit>``."""
    value = literal.value
    number = int(value) if isinstance(value, float) and value.is_integer() else value
    return f"{number} {literal.unit}" if literal.unit else str(number)


def _quantities(beat: _Beat) -> list[tuple[str, ClaimSketch, tuple[int, int]]]:
    """Attach each quantity to a claim of its clause; a lone one is its own claim."""
    lone: list[tuple[str, ClaimSketch, tuple[int, int]]] = []
    for start, end, literal in _quantity_hits(beat):
        beat.hit("quantity")
        at = _token_at(beat.tokens, start)
        if at is not None and _suppressed(beat.text, beat.tokens, at):
            beat.noise += 1
            continue
        clause = _clause_of(beat, start)
        sentence = _sentence_of(beat, start)
        for i, (category, sketch, span) in enumerate(beat.sketches):
            same = _clause_of(beat, span[0]) == clause or _sentence_of(beat, span[0]) == sentence
            takes = (
                category in ("possession", "transfer", "consumption")
                and same
                and sketch.polarity is Polarity.AFFIRMED
                and "quantity" not in sketch.qualifiers
            )
            if takes:
                qualifiers = {**sketch.qualifiers, "quantity": render_quantity(literal)}
                beat.sketches[i] = (category, replace(sketch, qualifiers=qualifiers), span)
                break
        else:
            lone.append(
                (
                    "quantity",
                    ClaimSketch(relation_text="quantity", literal=literal, span=(start, end)),
                    (start, end),
                )
            )
    return lone


def _times(beat: _Beat, scene_entity: str | None) -> list[tuple[str, ClaimSketch, tuple[int, int]]]:
    """#139's relative expressions become the time of their clause's claims; a clock time is a
    ``time_is`` claim of the scene's place."""
    for expression in find_time_expressions(beat.text):
        beat.hit("time")
        if _estimate(beat, expression.span[0], expression.rule):
            beat.noise += 1  # ADR-260: "in an hour, give or take" is an estimate, no claim
            continue
        clause = _clause_of(beat, expression.span[0])
        taken = False
        for i, (category, sketch, span) in enumerate(beat.sketches):
            if _clause_of(beat, span[0]) == clause and not sketch.time_text:
                beat.sketches[i] = (category, replace(sketch, time_text=expression.text), span)
                taken = True
        if not taken:
            beat.risky.add("time")  # a time no claim takes: extraction may find its event
    found: list[tuple[str, ClaimSketch, tuple[int, int]]] = []
    for match in _clock_pattern().finditer(beat.text):
        beat.hit("time")
        at = _token_at(beat.tokens, match.start())
        if at is not None and _suppressed(beat.text, beat.tokens, at):
            beat.noise += 1
            continue
        if at is not None and _unreliable_reading(beat.tokens, at):
            beat.noise += 1  # #643: what a stopped watch reads, not the time
            continue
        if _estimate(beat, match.start(), None):
            beat.noise += 1  # ADR-260: "we'll make the spring by noon" is no time_is claim
            continue
        said = " ".join(match.group().split())
        found.append(
            (
                "time",
                ClaimSketch(
                    relation_text="time_is",
                    subject_id=scene_entity,
                    literal=TypedLiteral(kind=LiteralKind.STR, value=said.casefold()),
                    span=match.span(),
                ),
                match.span(),
            )
        )
    return found


def _estimate(beat: _Beat, start: int, rule: str | None) -> bool:
    """ADR-260 (#1137): whether the time phrase at ``start`` of a ``say`` or ``think`` beat is a
    hedged estimate of the future, not a claim: about the future (a ``future_rules`` expression
    of #139's grammar, "in an hour", "tomorrow", or a ``forecasts`` word before it in its
    sentence, "we'll", "we can") and hedged (a ``hedges`` phrase anywhere in its sentence,
    "give or take", "if the weather holds", "I reckon", or a forecast by a time: a ``deadlines``
    word right before it, "we'll make the spring by noon"). A past or present time ("We docked
    at noon.", "It's about noon.") and an unhedged schedule ("The ship leaves at dawn.", "We'll
    be there in an hour.") are read as before. The time table's ``forecasts``."""
    if beat.channel not in REQUEST_CHANNELS:
        return False
    at = _token_at(beat.tokens, start)
    if at is None:
        return False
    lists = _forecasts()
    sentence = beat.tokens[at].sentence
    before = [t.word for t in beat.tokens[:at] if t.sentence == sentence]
    words = [t.word for t in beat.tokens if t.sentence == sentence]
    forecast = any(_phrase_in(before, f) for f in lists.get("forecasts", ()))
    if not (forecast or rule in lists.get("future_rules", frozenset())):
        return False
    if any(_phrase_in(words, h) for h in lists.get("hedges", ())):
        return True
    return forecast and bool(before) and before[-1] in lists.get("deadlines", frozenset())


def _unreliable_reading(tokens: Sequence[_Token], at: int) -> bool:
    """#643: the clock time at ``tokens[at]`` sits in a sentence naming an unreliable
    instrument (``time.json``'s ``unreliable_instruments``: a modifier within two words before
    the instrument, "the stopped watch", or after it in the sentence, "the clock was
    broken")."""
    rule = tables().time.get("unreliable_instruments") or {}
    instruments = frozenset(rule.get("instruments", ()))
    modifiers = frozenset(rule.get("modifiers", ()))
    sentence = tokens[at].sentence
    words = [t.word for t in tokens if t.sentence == sentence]
    for i, word in enumerate(words):
        if word in instruments and (
            any(w in modifiers for w in words[max(0, i - 2) : i])
            or any(w in modifiers for w in words[i + 1 : i + 4])
        ):
            return True
    return False


_AMOUNT: Final = (
    r"(?:a|an|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty|"
    r"thirty|forty|forty-five|fifty|sixty|ninety|a\s+few|a\s+couple\s+of|several|\d+|"
    r"half\s+an?|another)"
)
_DURATION: Final = rf"{_AMOUNT}\s+(?:more\s+)?(?:minute|hour|day|week|month|year)s?"
_PASSING: Final = (
    r"(?:later|pass(?:es|ed)?|go(?:es)?\s+by|went\s+by|slip(?:s|ped)?\s+(?:by|away)|"
    r"drag(?:s|ged)?\s+(?:on|by)|wear(?:s)?\s+on|wore\s+on|crawl(?:s|ed)?\s+by)"
)
_ACTIVITIES: Final = (
    r"(?:movie|film|show|episode|game|match|evening|night|day|afternoon|morning|meal|dinner|"
    r"lunch|breakfast|drive|ride|trip|journey|flight|shift|concert|play|lecture|class|meeting|"
    r"party|walk|hike|session|book|chapter|wait)"
)
ELAPSED_PATTERNS: Final = (
    # "twenty minutes later", "two hours pass", "an hour goes by"
    rf"\b{_DURATION}\s+{_PASSING}\b",
    # "for an hour", "after twenty minutes", "over the next two hours"
    rf"\b(?:for|after|over|within)\s+(?:the\s+next\s+|nearly\s+|almost\s+|about\s+)?"
    rf"{_DURATION}\b",
    # "the drive takes twenty minutes", "they spend an hour"
    rf"\b(?:take|takes|took|taking|spend|spends|spent|spending|last|lasts|lasted)\s+"
    rf"(?:about\s+|nearly\s+|almost\s+|around\s+|another\s+)?{_DURATION}\b",
    # "hours later", "some time later", "a while later"
    r"\b(?:hours|minutes|days|weeks|much|some\s+time|a\s+while|not\s+long)\s+later\b",
    # "the rest of the movie"
    rf"\bthe\s+rest\s+of\s+the\s+{_ACTIVITIES}\b",
    # "later that night"
    r"\blater\s+that\s+(?:night|evening|day|morning|afternoon)\b",
    # "the next morning", "the following day"
    r"\bthe\s+(?:next|following)\s+(?:morning|day|evening|night|afternoon|week)\b",
    # "until the diner closes", "until dawn", "until 6"
    r"\b(?:until|till)\s+(?:the\s+[\w'\u2019]+\s+(?:closes|close|closed|ends|end|ended|"
    r"finishes|finish|finished|is\s+over|was\s+over|comes|came|arrives|arrived|rolls|roll|"
    r"rolled|runs\s+out|ran\s+out)|dawn|daybreak|sunrise|sunset|dusk|nightfall|morning|"
    r"midnight|noon|late|evening|the\s+small\s+hours|the\s+early\s+hours|"
    r"\d{1,2}(?::\d{2})?(?:\s*[ap]\.?m\.?)?(?![\w:]))",
    # a subordinate clause: "by the time the kettle has boiled twice"
    r"\bby\s+the\s+time\b",
    # "the night wears on", "the afternoon slips away"
    rf"\b(?:the\s+)?(?:night|hours|minutes|evening|afternoon|day|morning)\s+{_PASSING}\b",
    # "wake at dawn", "woke to the morning"
    r"\b(?:wake|wakes|woke|waking)\s+(?:up\s+)?(?:at|with|to|in)\s+(?:dawn|daybreak|"
    r"sunrise|the\s+morning|first\s+light|noon)\b",
    # "through the night"
    r"\bthrough\s+the\s+(?:night|evening|afternoon|day)\b",
)
"""#199 (FR-CLOCK-7): the phrases that narrate elapsed time beyond a beat's spoken length,
the ``time`` detector's ``elapsed`` hits (English, like every detector table)."""


@cache
def _elapsed_pattern() -> re.Pattern[str]:
    return re.compile("|".join(f"(?:{p})" for p in ELAPSED_PATTERNS), re.IGNORECASE)


def elapsed_spans(text: str) -> tuple[tuple[int, int], ...]:
    """#199: the ``[start, end)`` spans of ``text`` that narrate elapsed time ("they watch the
    rest of the movie", "an hour later", "until the diner closes", "by the time …"), in text
    order and never overlapping."""
    return tuple(m.span() for m in _elapsed_pattern().finditer(text))


_WEEKDAYS: Final = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def _clock_statements(
    beat: _Beat, env: DetectionEnv
) -> list[tuple[str, ClaimSketch, tuple[int, int]]]:
    """#195, with the world clock on only (a clock-off story detects as in M4): a greeting
    naming a time-of-day band ("good evening") is a ``time_of_day_band`` claim, and "it is
    (was) <weekday> [<band>]" or "it is <band>" a ``time_is`` claim of the day and band as
    said; both of the scene's place, both clock checks (``core.world_clock.verify``)."""
    from epistrel.core.world_clock.anchor import Anchor

    anchor = env.basis.anchor
    weekdays = anchor.clockwork.weekdays if isinstance(anchor, Anchor) else _WEEKDAYS
    bands = [b[0].casefold() for b in env.basis.bands or ()] or [
        "morning",
        "afternoon",
        "evening",
        "night",
    ]
    band = "|".join(re.escape(b) for b in sorted(set(bands), key=len, reverse=True))
    day = "|".join(re.escape(w) for w in sorted(weekdays, key=len, reverse=True))
    found: list[tuple[str, ClaimSketch, tuple[int, int]]] = []
    greeting = re.compile(rf"(?<![\w'\u2019])good\s+(?P<band>{band})(?![\w'\u2019])", re.I)
    for match in greeting.finditer(beat.text):
        if match.group("band").casefold() == "night":
            continue  # a farewell, not a time of day
        beat.hit("time")
        found.append(
            (
                "time",
                ClaimSketch(
                    relation_text="time_of_day_band",
                    subject_id=env.scene_entity,
                    literal=TypedLiteral(
                        kind=LiteralKind.STR, value=match.group("band").casefold()
                    ),
                    span=match.span(),
                ),
                match.span(),
            )
        )
    stated = re.compile(
        rf"(?<![\w'\u2019])it(?:\s+(?:is|was)|['\u2019]s)\s+(?:now\s+)?(?:a\s+)?"
        rf"(?P<said>(?:{day})(?:\s+(?:{band}))?|(?:{band}))(?![\w'\u2019])",
        re.I,
    )
    for match in stated.finditer(beat.text):
        beat.hit("time")
        found.append(
            (
                "time",
                ClaimSketch(
                    relation_text="time_is",
                    subject_id=env.scene_entity,
                    literal=TypedLiteral(
                        kind=LiteralKind.STR, value=" ".join(match.group("said").split()).casefold()
                    ),
                    span=match.span("said"),
                ),
                match.span("said"),
            )
        )
    return found


_OPENERS = frozenset("\"'\u201c\u2018(")
_ENDERS = frozenset(".!?;:")
_AFTER_VOCATIVE = frozenset(",.!?;:\"'\u201d\u2019)\u2014\u2013-")


def _vocative(beat: _Beat, mention: Mention) -> bool:
    """ADR-248 (#1137): whether ``mention`` is a name said to its hearer, not a reference to them:
    set off by a comma before it and the clause's end or a comma after it ("…, Wren." "I was
    there, Wren, same as you."), or opening a sentence with a comma after it ("Wren, listen.")
    when another name does not follow that comma (a list: "Brann, Corin and I left")."""
    start, end = mention.span
    before = beat.text[:start].rstrip()
    after = beat.text[end:].lstrip()
    if after[:1] in ("'", "\u2019") and after[1:2].isalpha():
        return False  # a possessive or contraction ("Ada's right"): a reference
    if before.endswith(","):
        return not after or after[0] in _AFTER_VOCATIVE
    opens = not before or before[-1] in _OPENERS or before[-1] in _ENDERS
    if not (opens and after.startswith(",")):
        return False
    rest = end + (len(beat.text[end:]) - len(after)) + 1
    following = beat.text[rest:]
    nxt = rest + (len(following) - len(following.lstrip()))
    return not any(m.span[0] == nxt for m in beat.mentions if m.kind is not MentionKind.PRONOUN)


_QUOTED = re.compile('"[^"]*"|\u201c[^\u201d]*\u201d')


def _narrated(beat: _Beat, span: tuple[int, int]) -> bool:
    """ADR-254 (#1137): a ``say`` beat whose text quotes its speech ("Ada sets down her glass and
    looks from Brann to Corin. \u201cNothing happened.\u201d") narrates the scene outside the
    quotes: a mention there is a scene mention, as in ``do``. A ``say`` beat with no quotes is
    speech throughout."""
    if beat.channel != "say":
        return False
    quoted = [q.span() for q in _QUOTED.finditer(beat.text)]
    return bool(quoted) and not any(a <= span[0] and span[1] <= b for a, b in quoted)


def _mentions(
    beat: _Beat, covered: set[str], scene_entity: str | None, *, seed: bool
) -> list[tuple[str, ClaimSketch | Unnormalizable, tuple[int, int]]]:
    """Uncovered entity mentions (see the module docstring)."""
    found: list[tuple[str, ClaimSketch | Unnormalizable, tuple[int, int]]] = []
    seen: set[str] = set()
    actor = _actor(beat)
    for m in beat.mentions:
        if m.kind is MentionKind.GROUP:
            continue
        if m.entity_id is None:
            unknown = m.reason is not None and m.reason.code is ReasonCode.UNKNOWN_NAME
            if seed and unknown:
                beat.hit("entity_mention")
                found.append(
                    (
                        "entity_mention",
                        Unnormalizable(VerdictReason.UNRESOLVED_ENTITY, "unknown_name"),
                        m.span,
                    )
                )
            elif unknown:
                beat.noise += 1
            continue
        if m.kind in (MentionKind.PRONOUN, MentionKind.FIRST_PERSON, MentionKind.SECOND_PERSON):
            continue
        entity = str(m.entity_id)
        if entity in covered or entity in beat.used or entity == actor or entity in seen:
            continue
        if entity == scene_entity:
            continue
        scene = beat.channel in SCENE_CHANNELS or _narrated(beat, m.span)
        if not scene and _vocative(beat, m):
            continue  # said to its hearer, no reference (ADR-248); a later mention still counts
        if (
            not scene
            and beat.channel in MENTION_FLAG_CHANNELS
            and _kind_of(beat, entity) in FLAGGED_MENTION_KINDS
            and _asked_of(beat, m)
        ):
            # ADR-260: named in a request to the hearer ("Give Mirela a hand"): counted, no
            # reference to extract; a later mention of the same person still counts.
            beat.hit("entity_mention")
            beat.noise += 1
            continue
        seen.add(entity)
        beat.hit("entity_mention")
        if not scene:
            # A reference with no claim: only extraction can read it, when it names a person
            # (ADR-248: a place, item, organization or event flags nothing).
            if beat.channel in MENTION_FLAG_CHANNELS and _kind_of(beat, entity) in (
                FLAGGED_MENTION_KINDS
            ):
                beat.uncovered = True
            continue
        if scene_entity is None or seed:
            continue
        found.append(
            (
                "entity_mention",
                ClaimSketch(
                    relation_text="present_at",
                    subject_id=entity,
                    object_id=scene_entity,
                    span=m.span,
                ),
                m.span,
            )
        )
    return found


def _declared_ids(beat: DetectBeat) -> set[str]:
    found: set[str] = set()
    for d in beat.declared:
        p = d.proposition
        if p is None:
            continue
        found.add(p.subject_id)
        if p.object_id is not None:
            found.add(p.object_id)
        found |= set(p.object_set or ())
    return found


def _normalize_one(
    sketch: ClaimSketch,
    speaker: str,
    position: Position,
    env: DetectionEnv,
    context: ResolutionContext,
) -> Proposition | Unnormalizable:
    found = normalize(
        sketch,
        speaker,
        position,
        registry=env.registry,
        context=context,
        basis=env.basis,
        introduce=env.introductions,
    )
    if isinstance(found, Proposition | Unnormalizable):
        return found
    return Unnormalizable(VerdictReason.UNRESOLVED_PREDICATE, "unregistered")


def _detect_beat(
    beat: DetectBeat,
    position: Position,
    env: DetectionEnv,
    *,
    message: bool,
    seed: bool = False,
) -> tuple[list[DetectedClaim], BeatDetection]:
    index = None if message else beat.index
    context = env.context_for(beat.speaker)
    resolver_speaker = NARRATOR if beat.channel == "do" else beat.speaker
    mentions = resolve_mentions(beat.text, resolver_speaker, context) if beat.text else []
    work = _Beat(
        index, beat.channel, beat.text, beat.speaker, context, _tokens(beat.text), mentions
    )
    claims: list[DetectedClaim] = []
    for d in beat.declared:
        claims.append(
            DetectedClaim(
                span=(index, 0, len(beat.text)),
                layer="declared",
                category="declared",
                channel=beat.channel,
                speaker=beat.speaker,
                proposition=d.proposition,
                unnormalized=d.unnormalized if d.proposition is None else None,
                matched_declared_id=d.id,
                attribution=d.attribution,
                time_text=d.time_text,
            )
        )
    _verb_hits(work, env.registry, env)
    lone = _quantities(work)
    clocked = _times(work, env.scene_entity)
    elapsed: tuple[tuple[int, int], ...] = ()
    if not beat.flashback:
        lone += clocked
        elapsed = elapsed_spans(beat.text)
        for _ in elapsed:
            work.hit(ELAPSED)
    if env.basis.advances is not None and not beat.flashback:
        lone += _clock_statements(work, env)
    mention_claims = _mentions(work, _declared_ids(beat), env.scene_entity, seed=seed)
    found_claims: list[DetectedClaim] = []
    for i, (category, sketch, _span) in enumerate([*work.sketches, *lone]):
        tracked = _state_value(work, sketch, env) if category == "quantity" else None
        if tracked is not None:
            found_claims.append(_claim(index, beat, category, sketch, tracked))
            continue
        if category == "quantity" and _singular_article(work.text, sketch):
            work.noise += 1  # #1156 (ADR-267): "a loaf" is an indefinite noun, not an amount
            continue
        found = _normalize_one(sketch, beat.speaker, position, env, context)
        if isinstance(found, Unnormalizable) and sketch.literal is None:
            work.noise += 1  # an unresolved common noun: noise, never a claim
            work.risky.add(category)
            continue
        found_claims.append(_claim(index, beat, category, sketch, found, work.givers.get(i)))
    for _category, sketch_or_reason, span in mention_claims:
        if isinstance(sketch_or_reason, Unnormalizable):
            found_claims.append(
                DetectedClaim(
                    span=(index, *span),
                    layer="detector",
                    category="entity_mention",
                    channel=beat.channel,
                    speaker=beat.speaker,
                    unnormalized=sketch_or_reason,
                )
            )
            continue
        found = _normalize_one(sketch_or_reason, beat.speaker, position, env, context)
        found_claims.append(_claim(index, beat, "entity_mention", sketch_or_reason, found))
    # Every channel is scanned for protected content but a speaker's own ``think`` and the
    # turn input's own beats, whoever the actor (#567, #667): a hit claims the hidden record's
    # proposition, which the input's text never states ("Who has the deed?" is no "Tom holds
    # the deed"), and the input is never repaired, so the hit would stand as its assertion and
    # reach every hearer by testimony. The composed message the player's character reads is
    # still scanned.
    if not seed and not (beat.channel == "think" and beat.speaker != NARRATOR):
        own_input = not message and (beat.input or beat.speaker == PLAYER)
        if not own_input:
            found_claims += _protected(work, env.protected_for(beat.speaker))
        found_claims += _private(work, env, message=message, own_input=own_input)
    # A detector claim with a declared claim's shape is that claim (declared > detector).
    by_shape = {
        shape_of(c.proposition): i for i, c in enumerate(claims) if c.proposition is not None
    }
    for claim in found_claims:
        target = None if claim.proposition is None else by_shape.get(shape_of(claim.proposition))
        # #172: a protected hit restating what the beat declares as someone's belief ("Bobby
        # thinks it was the delivery guy") is that attribution, checked against the speaker's
        # nested beliefs: not a second claim.
        if target is not None and (not claim.protected or claims[target].attribution is not None):
            old = claims[target]
            claims[target] = replace(
                old,
                merged=tuple(dict.fromkeys((*old.merged, "detector"))),
                giver=old.giver or claim.giver,  # #519: the text names who handed it over
            )
            continue
        claims.append(claim)
        # ADR-249: a risk claim that normalized is checked like any claim and sends the beat to
        # no extraction; protected content, and a hit that became no proposition, still do.
        if claim.category in RISK_CATEGORIES and (claim.protected or claim.proposition is None):
            work.risky.add(claim.category)
    for i, claim in enumerate(claims):
        if claim.proposition is None:
            continue
        for thunk_id, thunk_sketch in env.open_thunks:
            if fills(thunk_sketch, claim.proposition):
                claims[i] = replace(claim, matched_thunk_id=thunk_id)
                break
    flags = sorted(work.risky & RISK_CATEGORIES)
    if work.uncovered:
        flags.append(UNCOVERED_MENTION)
    if beat.channel in STRUCTURED_CHANNELS and not message and not beat.declared:
        flags.append(INCOMPLETE)
    claims.sort(key=lambda c: (c.layer != "declared", c.span[1], c.span[2]))
    return claims, BeatDetection(
        beat=index,
        channel=beat.channel,
        mentions=tuple(mentions),
        hits=dict(work.hits),
        noise=work.noise,
        flags=tuple(flags),
        elapsed=elapsed,
    )


def _singular_article(text: str, sketch: ClaimSketch) -> bool:
    """#1156 (ADR-267): whether a lone quantity is counted only by "a" or "an" ("wrap you a
    loaf", "reaches for a cup", "stake a coin on"): an indefinite noun phrase, not an amount.
    It is no claim, unless it states a State's balance (``_state_value``, decided first). A
    quantity next to a possession, transfer or consumption verb is that claim's qualifier and
    is unchanged, and "a dozen loaves" or "two cups" are still amounts."""
    if sketch.span is None:
        return False
    words = text[sketch.span[0] : sketch.span[1]].casefold().split()
    return len(words) == 2 and words[0] in ("a", "an")


def _state_value(beat: _Beat, sketch: ClaimSketch, env: DetectionEnv) -> Proposition | None:
    """#191: a lone quantity as a ``state_value`` claim (``core.states.verify.state_claim``):
    its subject the mention before it in its sentence (on a ``do`` beat with none, the actor),
    negated by a negation cue in its clause; ``None`` when it is no State's balance."""
    from epistrel.core.states.verify import state_claim

    literal, span = sketch.literal, sketch.span
    if (
        not env.states
        or literal is None
        or span is None
        or literal.kind is not LiteralKind.QUANTITY
    ):
        return None
    at = _token_at(beat.tokens, span[0])
    if at is None or isinstance(literal.value, str | bool):
        return None
    sentence = beat.tokens[at].sentence
    words = [t for t in beat.tokens if t.sentence == sentence]
    negated = _negated(beat.tokens, at)
    return state_claim(
        env.states,
        literal.unit,
        literal.value,
        subject=_subject(beat, span[0], sentence),
        scope_keys=env.scope_keys,
        sentence=beat.text[words[0].start : words[-1].end],
        polarity=Polarity.NEGATED if negated else Polarity.AFFIRMED,
    )


def _claim(
    index: int | None,
    beat: DetectBeat,
    category: str,
    sketch: ClaimSketch,
    found: Proposition | Unnormalizable,
    giver: str | None = None,
) -> DetectedClaim:
    start, end = sketch.span or (0, len(beat.text))
    return DetectedClaim(
        span=(index, start, end),
        layer="detector",
        category=cast(Category, category),
        channel=beat.channel,
        speaker=beat.speaker,
        proposition=found if isinstance(found, Proposition) else None,
        unnormalized=found if isinstance(found, Unnormalizable) else None,
        sketch=sketch,
        giver=giver,
    )


def _protected(beat: _Beat, index: ProtectedIndex | None) -> list[DetectedClaim]:
    if index is None:
        return []
    found: list[DetectedClaim] = []
    seen: set[tuple[str, int]] = set()
    for start, end, term in index.match(beat.text):
        key = (term.ref_id, start)
        if key in seen:
            continue
        seen.add(key)
        beat.hit("protected_content")
        proposition = term.proposition
        found.append(
            DetectedClaim(
                span=(beat.index, start, end),
                layer="detector",
                category="protected_content",
                channel=beat.channel,
                speaker=beat.speaker,
                proposition=proposition,
                unnormalized=None
                if proposition is not None
                else Unnormalizable(VerdictReason.UNRESOLVED_ENTITY, "protected_value"),
                protected_ref=term.ref_id,
            )
        )
    return found


def _private(
    beat: _Beat, env: DetectionEnv, *, message: bool, own_input: bool
) -> list[DetectedClaim]:
    """#172: another character's thought repeated (the side index), an inner state narrated
    (``core.verify.inner_state``) and, on a character's ``say``, its recall claims."""
    from epistrel.core.epistemic.resurface import find_recalls

    found: list[DetectedClaim] = []

    def claim(start: int, end: int, category: str, ref: str | None, **extra: Any) -> None:
        beat.hit(category)
        found.append(
            DetectedClaim(
                span=(beat.index, start, end),
                layer="detector",
                category=cast(Category, category),
                channel=beat.channel,
                speaker=beat.speaker,
                protected_ref=ref,
                **extra,
            )
        )

    if env.private and not own_input:
        for start, end, record in match_thoughts(beat.text, env.private, speaker=beat.speaker):
            claim(start, end, "protected_content", f"{THINK_REF}{record.ref}")
        if beat.channel in INNER_STATE_CHANNELS:
            exempt = frozenset({beat.speaker}) if message else frozenset()
            for hit in inner_state.find(
                beat.text,
                beat.mentions,
                env.private,
                channel=beat.channel,
                speaker=beat.speaker,
                actor=beat.speaker if beat.channel == "do" else None,
                exempt=exempt,
            ):
                if any(c.span[1] <= hit.start < c.span[2] for c in found):
                    continue
                claim(hit.start, hit.end, "inner_state", f"{THINK_REF}{hit.record.ref}")
    if beat.channel == "say" and not message and beat.speaker not in (PLAYER, NARRATOR):
        for recall in find_recalls(beat.text):
            claim(recall.start, recall.end, "recall", None, recalled=recall.content)
    return found


def detect_render(beats: Sequence[DetectBeat], position: Position, env: DetectionEnv) -> Detection:
    """One render's detection, layers (a) and (b), over every beat (see the module docstring).
    ``position`` is the render's ``(turn, beat)``; each beat is normalized at its own beat."""
    turn = turn_of(position)
    claims: list[DetectedClaim] = []
    found: list[BeatDetection] = []
    truncated = False
    for beat in beats:
        made, record = _detect_beat(beat, (turn, beat.index), env, message=False)
        claims += made
        found.append(record)
        index = env.protected_for(beat.speaker)
        truncated = truncated or bool(index is not None and index.truncated)
    return Detection(tuple(claims), tuple(found), truncated)


def detect_message(
    text: str,
    position: Position,
    env: DetectionEnv,
    *,
    speaker: str = NARRATOR,
    declared: Sequence[DeclaredClaim] = (),
) -> Detection:
    """The composed message's detection (FR-VERIFY-14; #152): the same layers over the final
    text, as ``speaker`` (the output viewpoint's character, ``narrator`` when omniscient); its
    declared claims are the verified beats' (spans are ``(None, start, end)``)."""
    beat = DetectBeat(0, MESSAGE, text, speaker, tuple(declared))
    made, record = _detect_beat(beat, position, env, message=True)
    index = env.protected_for(speaker)
    return Detection(tuple(made), (record,), bool(index is not None and index.truncated))


def detect(
    render: Sequence[DetectBeat] | str,
    speaker: str,
    position: Position,
    level: str,
    env: DetectionEnv,
    *,
    declared: Sequence[DeclaredClaim] = (),
) -> Detection:
    """``detect_render`` for a render's beats, ``detect_message`` for a composed message's
    text. ``level`` is the story's ``verification.level`` (#129): layers (a) and (b) run at every
    level, so it does not change what is found here; layer (c) is the Orchestrator's."""
    del level
    if isinstance(render, str):
        return detect_message(render, position, env, speaker=speaker, declared=declared)
    return detect_render(render, position, env)


def detect_seed(text: str, env: DetectionEnv, *, channel: str = "narration") -> Detection:
    """A seed's (or a definition field's) detection at publish and genesis (#149): speaker
    ``narrator``, position 0, no protected content, unresolved names reported."""
    beat = DetectBeat(0, channel, text, NARRATOR)
    seed_env = replace(env, protected_for=lambda _speaker: None)
    made, record = _detect_beat(beat, (0, 0), seed_env, message=True, seed=True)
    return Detection(tuple(made), (record,))


def unresolved(detection: Detection) -> list[DetectedClaim]:
    """The claims whose entity did not resolve (a seed's ``seed_unnormalizable``)."""
    return [
        c
        for c in detection.claims
        if c.unnormalized is not None and c.unnormalized.reason is VerdictReason.UNRESOLVED_ENTITY
    ]


def merge(
    detection: Detection, extracted: Sequence[DetectedClaim], *, overlap: float = 0.5
) -> Detection:
    """Add layer (c)'s claims: an extraction claim overlapping a claim of the same beat by at
    least ``overlap`` of the longer span (or with the same shape) is that claim, merged (the
    earlier layer's polarity and time stand; an extraction proposition fills a detector claim
    that had none); every other one is added. Priority: declared > detector > extraction."""
    claims = list(detection.claims)
    for new in extracted:
        target = None
        for i, old in enumerate(claims):
            if old.beat != new.beat:
                continue
            a0, a1 = old.span[1], old.span[2]
            b0, b1 = new.span[1], new.span[2]
            longer = max(1, a1 - a0, b1 - b0)
            shared = max(0, min(a1, b1) - max(a0, b0))
            same_shape = (
                old.proposition is not None
                and new.proposition is not None
                and shape_of(old.proposition) == shape_of(new.proposition)
            )
            if old.layer == "declared" and not same_shape:
                continue
            if same_shape or shared / longer >= overlap:
                target = i
                break
        if target is None:
            claims.append(new)
            continue
        old = claims[target]
        update: dict[str, Any] = {"merged": tuple(dict.fromkeys((*old.merged, "extraction")))}
        if old.proposition is None and new.proposition is not None and old.layer != "declared":
            update |= {"proposition": new.proposition, "unnormalized": None}
        claims[target] = replace(old, **update)
    claims.sort(key=lambda c: (-1 if c.beat is None else c.beat, c.layer != "declared", c.span[1]))
    return detection.with_claims(claims)


__all__ = [
    "DETECTOR_CATEGORIES",
    "ELAPSED",
    "ELAPSED_PATTERNS",
    "FLAGGED_MENTION_KINDS",
    "GATING_EXEMPT",
    "INCOMPLETE",
    "LAYERS",
    "MENTION_FLAG_CHANNELS",
    "MESSAGE",
    "RISK_CATEGORIES",
    "SCENE_CHANNELS",
    "STRUCTURED_CHANNELS",
    "THINK_REF",
    "UNCOVERED_MENTION",
    "BeatDetection",
    "Category",
    "DeclaredClaim",
    "DetectBeat",
    "DetectedClaim",
    "Detection",
    "DetectionEnv",
    "Layer",
    "Span",
    "counts_of",
    "detect",
    "detect_message",
    "detect_render",
    "detect_seed",
    "elapsed_spans",
    "merge",
    "no_item",
    "parse_number",
    "parse_quantities",
    "quantity_spans",
    "render_quantity",
    "shape_hash",
    "shape_of",
    "tables",
    "unresolved",
]
