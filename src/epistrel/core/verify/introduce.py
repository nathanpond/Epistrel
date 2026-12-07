"""New places and objects: the ids a turn mints for things no entity holds yet (FR-VERIFY-11,
FR-PROP-6; docs/02 §4.9; #144, #479).

A render may introduce incidental scene texture (FR-VERIFY-11): "the inn", "a cracked window".
When a claim names a place or object that no entity holds, ``normalize`` asks the turn's
``Introductions`` for an id instead of answering ``uncertain(unresolved_entity)``. The claim
then normalizes, is checked like any other (``novel`` on first mention), and passes
#144's permission check. Only a permitted claim that is canonized creates the entity:
``core.canon.canonize`` receives the minted ids its claim uses (``introduces``) and writes each
one, with this id, in the turn's commit. From then on the entity is in the story's index, so
later claims about it resolve to it and are checked against it (a contradiction is caught like
any other). A denied, uncertain or repaired claim creates nothing. Its minted id lives only in
this turn's memory and in the turn's own records of the claim.

**When an id is minted** (``Introductions.resolve``, the guard rails of the owner's decision on
#479), all of the following hold:

- **Nothing the story holds matches.** ``normalize`` asks only after #139's resolver found no
  entity for the argument in the story's index: no mention at all (``no_mention``), or a
  capitalized name that matches no alias (``unknown_name``). An ambiguous name, a pronoun
  with no antecedent and a relational description that found nobody are never minted.
- **The slot is a place or object.** The predicate's argument type on that side is ``place``
  or ``item`` (``MINTED_KINDS``), or (#198, FR-CLOCK-19) ``event``: a plan a ``scheduled``
  claim creates is a new event entity, created only if the plan is canonized. Literal slots
  (quantities, durations, dates), ``person``, ``organization``, ``any`` and unregistered
  predicates (no argument types) never mint.
- **Not an indefinite.** "something", "a mug", "some ale" leave the argument open
  (``normalize.open_phrase``, FR-COMMIT-5); they are never minted in a typed slot (a declared
  claim's untyped object may be, below).
- **Reuse within the turn.** The name is first resolved, with the same resolver, against the
  entities this turn has already minted. A hit of the same kind reuses that id. A hit of
  another kind, or an ambiguous one, mints nothing. So "the inn" twice in one turn is one
  entity, and so is "the old inn" after "the inn" (a descriptor match).

The name is the claim's text with underscores read as spaces (an extraction model writes
``the_inn``; ``entity_name``) and surrounding quotes and punctuation stripped. Paraphrases
that share no word ("the inn" and "Crossroads Inn") still mint two entities. Merging them is
later work (#481).

**A declared claim's untyped object** (ADR-251, #1137): a declared claim whose relation has no
object type (``any``) and that the story registered for it (an ``auto`` predicate, #131; a
core relation such as ``knows`` never mints this way) and whose object names nothing the
story holds mints that object as kind ``other`` when its text is a short definite noun phrase
(``declared_object``: "the gala early" → "the gala"; never a clause such as "the gala ended
uneventfully"). Its first claim passes as new; the thing is tracked and checked afterwards. A
detected or extracted claim never mints in such a slot. FR-VERIFY-16 (#1160, ADR-255): an
indefinite one mints too ("spilled a tray" → "the tray"), unless it is an open phrase ("a
stranger"), a quantity ("a few", "a dozen"), an amount, money or an idiom's head
(``detect.no_item``); "some ale" and "something" stay open. A trailing place or time
phrase is dropped first ("a tray at the gala" → "the tray"; never "of", never in a clause).

**Minted objects lapse** (FR-VERIFY-16): ``canonize.introduce`` marks each entity it creates
(``entities.minted``), and a minted ``item`` or ``other`` that nothing makes important drops out
of later turns' name index once its window passes or its scene ends
(``core.resolution.lapse``), so the same name then mints a fresh object.

Nothing here reads the database or calls a model. Log lines carry counts only (invariant 3).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from epistrel.core.canon.canonize import NewEntity
from epistrel.core.ids import new_ulid
from epistrel.core.propositions.model import Proposition
from epistrel.core.resolution.entities import (
    EntityEntry,
    EntityIndex,
    ResolutionContext,
    descriptors_of,
    resolve_reference,
)
from epistrel.core.verify.normalize import OPEN_PHRASES, open_phrase

MINTED_KINDS: frozenset[str] = frozenset({"place", "item", "event"})
"""The argument types whose unresolved argument mints an entity: a place or an object, and
(#198) an event: a new plan ("the bank errand") a ``scheduled`` claim creates."""
MINTED_DETAILS: frozenset[str] = frozenset({"no_mention", "unknown_name"})
"""The resolver results that mean "no entity holds this name" (see the module docstring)."""

OTHER_KIND = "other"
"""The kind a declared claim's untyped object is minted as (ADR-251)."""
_DEFINITE = frozenset(
    {"the", "her", "his", "my", "your", "their", "its", "our", "this", "that", "these", "those"}
)
_TRAILING = frozenset(
    {
        "early", "late", "tonight", "today", "yesterday", "tomorrow", "again", "before",
        "after", "now", "then", "here", "there", "already", "too", "afterwards", "ago",
    }
)  # fmt: skip
_CLAUSE_WORDS = frozenset(
    {
        "is", "was", "were", "are", "be", "been", "being", "has", "had", "have", "did", "does",
        "do", "not", "that", "which", "who", "whom", "what", "when", "where", "why", "how",
        "nothing", "something", "anything", "everything", "and", "or", "but", "if", "to", "of",
    }
)  # fmt: skip
_INDEFINITE_ARTICLES = frozenset({"a", "an"})
"""FR-VERIFY-16 (#1160): the articles a declared indefinite object may start with ("some"
stays open: "some ale" is an amount)."""
_QUANTIFIERS = frozenset(
    {
        "few", "couple", "dozen", "score", "lot", "lots", "bit", "handful", "bunch", "little",
        "several", "many", "much", "number", "pair", "piece", "unknown", "mysterious", "unseen",
        "certain", "other", "another", "same",
    }
)  # fmt: skip
"""Words that make an indefinite an amount or an open reference, never an object to mint."""
_PLACE_OR_TIME = frozenset(
    {
        "at", "in", "on", "near", "by", "under", "behind", "beside", "inside", "outside", "from",
        "during", "after", "before",
    }
)  # fmt: skip
"""#1160 (ADR-255): the prepositions of a trailing place or time phrase a declared object drops
("a tray at the gala" mints "the tray"). Never "of": "a piece of cake" is not a piece."""
_MAX_WORDS = 3
_EDGES = "\"'`.,;:!?()[]{} \t\n"
_SPACES = re.compile(r"\s+")


def entity_name(text: str) -> str:
    """``text`` as an entity name: underscores read as spaces, whitespace collapsed,
    surrounding quotes and punctuation stripped."""
    return _SPACES.sub(" ", text.replace("_", " ")).strip(_EDGES)


def declared_object(text: str) -> str | None:
    """ADR-251: a declared claim's untyped object as a name to mint ("the gala"), or ``None``
    when it is no short definite noun phrase: it must start with "the" or a possessive, hold
    one to three words after it once a trailing adverb is dropped ("early", "-ly"), and none of
    them may read as a clause (a verb form in ``-ed``, a copula, a wh-word, an indefinite).
    FR-VERIFY-16 (#1160, ADR-255): "a"/"an" may start it too ("a tray" → "the tray"), unless
    the phrase is an open one (``normalize.OPEN_PHRASES``: "a stranger"), a quantity or an
    open reference ("a few", "a dozen", "an unknown"), an amount, money or an idiom's head
    (``detect.no_item``: "a chance"). A trailing place or time phrase is dropped first ("a
    tray at the gala", "the tray on the counter" → "the tray"; never an "of" phrase, nor one in
    a phrase holding a clause word)."""
    from epistrel.core.verify.detect import no_item  # here: detect imports this module

    words = entity_name(text).casefold().split()
    while words and (words[-1] in _TRAILING or words[-1].endswith("ly")):
        words.pop()
    head = _without_place(words)
    if head is None or len(head) < 2:
        return None
    words = head
    indefinite = words[0] in _INDEFINITE_ARTICLES
    if not indefinite and words[0] not in _DEFINITE:
        return None
    nouns = words[1:]
    if len(nouns) > _MAX_WORDS:
        return None
    for word in nouns:
        if word in _CLAUSE_WORDS or word in _DEFINITE or not word.replace("-", "").isalpha():
            return None
        if len(word) > 4 and word.endswith("ed"):
            return None
    if indefinite and (
        " ".join(words) in OPEN_PHRASES
        or any(w in _QUANTIFIERS or w in _INDEFINITE_ARTICLES for w in nouns)
        or no_item(nouns)
    ):
        return None
    return "the " + " ".join(nouns)


def _clause_word(word: str) -> bool:
    """Whether ``word`` reads as part of a clause: a copula, a wh-word, "of"… or a verb form in
    ``-ed``."""
    return word in _CLAUSE_WORDS or (len(word) > 4 and word.endswith("ed"))


def _without_place(words: list[str]) -> list[str] | None:
    """``words`` without a trailing place or time phrase (#1160, ADR-255): cut at the first
    ``_PLACE_OR_TIME`` preposition after the head's first noun ("a tray at the gala" → "a
    tray"). The phrase it cuts must be plain words with no clause word in it ("the tray she
    dropped at the gala" is a clause, ``None``); with no such preposition, ``words`` as they
    are."""
    cut = next((i for i, w in enumerate(words) if i >= 2 and w in _PLACE_OR_TIME), None)
    if cut is None:
        return words
    tail = words[cut + 1 :]
    if not tail:
        return None
    for word in words:
        if _clause_word(word):
            return None
    for word in tail:
        if not word.replace("-", "").replace("'", "").replace("\u2019", "").isalpha():
            return None
    return words[:cut]


def _declared_name(text: str, detail: str) -> str | None:
    if detail not in MINTED_DETAILS:
        return None
    name = declared_object(text)
    return name if name is not None and descriptors_of(name) else None


@dataclass(slots=True)
class Introductions:
    """One turn's minted ids (see the module docstring): shared by every normalization of
    the turn (declared, detected, extracted and the composed message's) and read at its
    commit."""

    minted: dict[str, EntityEntry] = field(default_factory=dict)
    _index: EntityIndex = field(default_factory=lambda: EntityIndex(()))

    def resolve(self, text: str, kind: str, detail: str, speaker: str) -> str | None:
        """The id for ``text`` in a ``kind`` slot that the story's index could not resolve
        (``detail``: the resolver's code): a minted one reused, a new one, or ``None`` when
        the guard rails say no (see the module docstring)."""
        if kind not in MINTED_KINDS or detail not in MINTED_DETAILS:
            return None
        name = entity_name(text)
        if not name or open_phrase(name) or not descriptors_of(name):
            return None
        return self._mint(name, kind, speaker)

    def declarable(self, text: str, detail: str) -> bool:
        """ADR-251: whether a declared claim's untyped object would mint (``resolve_declared``):
        the resolver found no entity of that name and the text is a short definite noun
        phrase."""
        return _declared_name(text, detail) is not None

    def resolve_declared(self, text: str, detail: str, speaker: str) -> str | None:
        """ADR-251: the id for a declared claim's untyped object (``declared_object``), minted
        as ``other`` or reused, or ``None``."""
        name = _declared_name(text, detail)
        return None if name is None else self._mint(name, OTHER_KIND, speaker)

    def _mint(self, name: str, kind: str, speaker: str) -> str | None:
        if self.minted:
            mention = resolve_reference(name, speaker, ResolutionContext(self._index))
            if mention.entity_id is not None:
                found = self.minted.get(mention.entity_id)
                return found.id if found is not None and found.kind == kind else None
            if mention.uncertain() is not None and mention.candidates:
                return None  # ambiguous among this turn's own: never a guess
        entry = EntityEntry(new_ulid(), kind, name, descriptors=descriptors_of(name))
        self.minted[entry.id] = entry
        self._index = EntityIndex(self.minted.values())
        return entry.id

    def names(self) -> dict[str, str]:
        """Each minted id's name (a claim that names one renders with it)."""
        return {i: e.canonical_name for i, e in self.minted.items()}

    def introduces(self, claim: Proposition) -> tuple[NewEntity, ...]:
        """The minted entities ``claim`` names, in argument order: what its canonization
        creates (``core.canon.canonize``'s ``introduces``)."""
        ids = [claim.subject_id, claim.object_id, *(claim.object_set or ())]
        ids += [v for v in claim.qualifiers.values() if isinstance(v, str)]
        found = [self.minted[i] for i in dict.fromkeys(i for i in ids if i in self.minted)]
        return tuple(NewEntity(e.id, e.canonical_name) for e in found)


__all__ = [
    "MINTED_DETAILS",
    "MINTED_KINDS",
    "OTHER_KIND",
    "Introductions",
    "declared_object",
    "entity_name",
]
