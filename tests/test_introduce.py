"""Minting ids for new places and objects at normalization (#479; ``core.verify.introduce``).

``normalize`` with the turn's ``Introductions`` gives an unresolved argument a minted id only
when the predicate's argument type on that side is ``place`` or ``item``, the story's index
found nothing by that name (``no_mention`` or ``unknown_name``), and the text is no indefinite.
A name the story already holds resolves to its entity, and a name this turn already minted
reuses that id. Literal, ``any`` and ``person`` slots, unregistered predicates, pronouns and
indefinites keep today's ``uncertain`` result. The extraction model's snake_case arguments
(``the_inn``) are read with spaces."""

from __future__ import annotations

import dataclasses
from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal

import pytest

from epistrel.core.canon.canonize import NewEntity
from epistrel.core.propositions.model import Layer, Predicate, Proposition
from epistrel.core.resolution.entities import NARRATOR, EntityEntry, EntityIndex, ResolutionContext
from epistrel.core.resolution.time import TimeBasis
from epistrel.core.resolution.types import Reason, ReasonCode, Uncertain
from epistrel.core.verify.detect import DetectedClaim
from epistrel.core.verify.introduce import (
    OTHER_KIND,
    Introductions,
    declared_object,
    entity_name,
)
from epistrel.core.verify.normalize import (
    ClaimSketch,
    Normalized,
    RegisterPredicate,
    Unnormalizable,
    normalize,
)
from epistrel.core.verify.rules import VerdictReason
from epistrel.orchestrator.models.registry import ExtractedClaim
from epistrel.orchestrator.verify.extraction import (
    extraction_sketch,
    passes,
    surfaces,
    tracked_relation,
)
from tests import verify_support as vs

BASIS = TimeBasis(minute_zero=vs.year(2020), epoch=datetime(2000, 1, 1, tzinfo=UTC))
CONTEXT = ResolutionContext(
    EntityIndex(
        [
            EntityEntry(vs.BOBBY, "person", "Bobby", "masculine"),
            EntityEntry(vs.OHIO, "place", "Ohio"),
            EntityEntry(vs.KITCHEN, "place", "the kitchen", descriptors=("kitchen",)),
        ]
    )
)


def norm(subject: str, relation: str, obj: str | None, minted: Introductions | None) -> Normalized:
    return normalize(
        ClaimSketch(subject_text=subject, relation_text=relation, object_text=obj, declared=True),
        NARRATOR,
        3,
        registry=vs.REGISTRY,
        context=CONTEXT,
        basis=BASIS,
        introduce=minted,
    )


def test_a_place_slot_mints_and_a_repeat_reuses_it() -> None:
    minted = Introductions()
    first = norm("Bobby", "located_at", "the old mill", minted)
    assert isinstance(first, Proposition)
    assert first.object_id is not None
    ((mill_id, mill),) = minted.minted.items()
    assert (first.object_id, mill.kind, mill.canonical_name) == (mill_id, "place", "the old mill")
    # The same name, and a description of it, resolve to the minted id: one entity per turn.
    for again in ("the old mill", "The Old Mill", "the mill"):
        found = norm("Bobby", "located_at", again, minted)
        assert isinstance(found, Proposition), again
        assert found.object_id == mill_id, again
    assert len(minted.minted) == 1
    assert minted.introduces(first) == (NewEntity(mill_id, "the old mill"),)


def test_an_item_slot_mints_on_either_side() -> None:
    minted = Introductions()
    held = norm("Bobby", "holds", "the brass key", minted)
    assert isinstance(held, Proposition)
    (key,) = minted.minted.values()
    assert (held.object_id, key.kind) == (key.id, "item")
    # ``held_by``'s subject is the item: the same key, by name.
    back = norm("the brass key", "held_by", "Bobby", minted)
    assert isinstance(back, Proposition)
    assert key.id in (back.subject_id, back.object_id)
    assert len(minted.minted) == 1


def test_a_name_the_story_holds_is_never_minted() -> None:
    minted = Introductions()
    for place, entity in (("Ohio", vs.OHIO), ("the kitchen", vs.KITCHEN), ("kitchen", vs.KITCHEN)):
        found = norm("Bobby", "located_at", place, minted)
        assert isinstance(found, Proposition), place
        assert found.object_id == entity, place
    assert minted.minted == {}


@pytest.mark.parametrize(
    ("subject", "relation", "obj", "reason"),
    [
        # a literal slot: a duration is never an entity
        ("Bobby", "age", "approximately eight years", VerdictReason.ARGUMENT_TYPE),
        # ``any`` and ``person`` slots
        ("the regulars", "located_at", "Ohio", VerdictReason.UNRESOLVED_ENTITY),
        ("Bobby", "knows", "the ferryman", VerdictReason.UNRESOLVED_ENTITY),
        ("the ferryman", "sibling_of", "Bobby", VerdictReason.UNRESOLVED_ENTITY),
        # indefinites leave the argument open; a pronoun with no antecedent is no name
        ("Bobby", "holds", "something", VerdictReason.UNRESOLVED_ENTITY),
        ("Bobby", "holds", "a wooden mug", VerdictReason.UNRESOLVED_ENTITY),
        ("Bobby", "located_at", "it", VerdictReason.UNRESOLVED_ENTITY),
    ],
)
def test_other_slots_and_phrases_never_mint(
    subject: str, relation: str, obj: str, reason: VerdictReason
) -> None:
    minted = Introductions()
    found = norm(subject, relation, obj, minted)
    assert isinstance(found, Unnormalizable), found
    assert found.reason is reason
    assert minted.minted == {}


def test_an_unregistered_predicate_never_mints() -> None:
    """A free-form relation has no argument types: its untracked argument stays unresolved
    (the residue of #479 measured live)."""
    minted = Introductions()
    found = norm("the inn", "has_been_in_business_for", "a hundred years", minted)
    assert found == norm("the inn", "has_been_in_business_for", "a hundred years", None)
    assert isinstance(found, Unnormalizable)
    assert minted.minted == {}
    # With every argument resolved, the relation registers as before.
    assert isinstance(norm("Bobby", "wipes_down", "the kitchen", minted), RegisterPredicate)


def test_without_introductions_nothing_changes() -> None:
    found = norm("Bobby", "located_at", "the old mill", None)
    assert isinstance(found, Unnormalizable)
    assert found.reason is VerdictReason.UNRESOLVED_ENTITY


def test_snake_case_arguments_read_with_spaces() -> None:
    sketch = extraction_sketch(
        ExtractedClaim(
            beat=0,
            span="the inn",
            subject="Maren's_husband",
            predicate="located_at",
            object="the_old_mill",
            time="last_winter",
            confidence=1.0,
        ),
        (0, 7),
    )
    assert (sketch.subject_text, sketch.object_text, sketch.time_text) == (
        "Maren's husband",
        "the old mill",
        "last winter",
    )
    assert sketch.relation_text == "located_at"
    assert entity_name("  'the_inn'. ") == "the inn"


# -- ADR-251 (#1137): a declared claim's untyped object -------------------------------------

LEFT = vs.registry_of(
    extra=[Predicate(id="01JA0000000000000000000XFT", story_id=vs.STORY, name="left",
                     layer=Layer.AUTO, qualifiers=None)]
)  # fmt: skip


def left(
    obj: str, minted: Introductions | None, *, declared: bool = True, extracted: bool = False
) -> Normalized:
    return normalize(
        ClaimSketch(subject_text="Bobby", relation_text="left", object_text=obj,
                    declared=declared, extracted=extracted),
        NARRATOR,
        3,
        registry=LEFT,
        context=CONTEXT,
        basis=BASIS,
        introduce=minted,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("the gala early", "the gala"),
        ("the gala", "the gala"),
        ("her old necklace", "the old necklace"),
        ("the_spring_gala", "the spring gala"),
        ("the gala ended uneventfully", None),  # a clause
        ("the gala was over", None),
        ("a gala", "the gala"),  # FR-VERIFY-16 (ADR-255): an indefinite mints, named "the"
        ("an old tray", "the old tray"),
        ("some ale", None),  # an amount stays open
        ("a few coins", None),
        ("a 50 gold toll", None),
        ("a coin", None),  # money (ADR-252)
        ("a chance", None),  # an idiom's head (ADR-249)
        ("a stranger", None),  # an open phrase
        ("a dozen eggs", None),
        ("an unknown man", None),
        ("a tray at the gala", "the tray"),  # #1160: a trailing place phrase is dropped
        ("the tray she dropped at the gala", None),  # a clause
        ("Ohio", None),  # no determiner
        ("the long winter of the war", None),  # too long
        ("what happened at the gala", None),
        ("the", None),
        ("the gala, and then the dinner", None),
    ],
)
def test_declared_object_is_a_short_definite_noun_phrase(text: str, name: str | None) -> None:
    assert declared_object(text) == name


def test_a_declared_claims_untyped_object_mints_as_other() -> None:
    """ADR-251: "Bobby left the gala early", declared, with ``left`` registered untyped: the
    gala is minted as ``other`` and the claim normalizes; a repeat reuses it; a clause, an
    indefinite, a detected or extracted claim and a core relation never mint."""
    minted = Introductions()
    first = left("the gala early", minted)
    assert isinstance(first, Proposition), first
    (gala,) = minted.minted.values()
    assert (gala.kind, gala.canonical_name) == (OTHER_KIND, "the gala")
    assert first.object_id == gala.id
    again = left("the gala", minted)
    assert isinstance(again, Proposition)
    assert again.object_id == gala.id
    assert len(minted.minted) == 1

    for text in ("the gala ended uneventfully", "some gala"):
        assert isinstance(left(text, Introductions()), Unnormalizable), text
    untouched = Introductions()
    assert isinstance(left("the gala", untouched, declared=False), Unnormalizable)
    assert isinstance(left("the gala", untouched, extracted=True), Unnormalizable)
    assert isinstance(left("the gala", None), Unnormalizable)
    assert isinstance(norm("Bobby", "knows", "the ferryman", untouched), Unnormalizable)
    assert untouched.minted == {}


def test_an_unregistered_relation_with_a_mintable_object_registers() -> None:
    """ADR-251: an unregistered relation whose unresolved object would mint registers untyped
    (``any``), so the second normalization mints it; without ``Introductions``, or with a
    clause for an object, it stays unresolved as before."""
    found = norm("Bobby", "left", "the gala early", Introductions())
    assert isinstance(found, RegisterPredicate), found
    assert (found.relation, found.object_type) == ("left", "any")
    assert isinstance(norm("Bobby", "left", "the gala early", None), Unnormalizable)
    assert isinstance(norm("Bobby", "left", "the gala ended", Introductions()), Unnormalizable)


# -- #1168, #1156 (ADR-266): a vague time on a weak relation surfaces ---------------------------


def timed(
    obj: str,
    *,
    relation: str = "left",
    subject: str = "Bobby",
    speaker: str = vs.BOBBY,
    context: ResolutionContext = CONTEXT,
    time: str = "about twenty years",
) -> Normalized:
    return normalize(
        ClaimSketch(subject_text=subject, relation_text=relation, object_text=obj,
                    time_text=time, declared=True),
        speaker,
        3,
        registry=LEFT,
        context=context,
        basis=BASIS,
        introduce=Introductions(),
    )  # fmt: skip


def claim_of(
    found: Normalized, layer: Literal["declared", "detector", "extraction"] = "declared"
) -> DetectedClaim:
    assert isinstance(found, Unnormalizable), found
    own = DetectedClaim(
        span=(2, 0, 10),
        layer="declared",
        category="declared",
        channel="say",
        speaker=vs.BOBBY,
        unnormalized=found,
    )
    if layer == "extraction":
        return replace(own, layer="extraction", category="extracted")
    if layer == "detector":
        return replace(own, layer="detector", category="time")
    return own


def test_a_vague_time_on_a_weak_relation_surfaces() -> None:
    """#1168: the speaker's own declared "left the gala about twenty years" (``left`` an
    auto-registered, weak relation; the gala minted this turn, ADR-251), and #1156: the same with
    a place the story holds. The time does not resolve, the claim is ``vague_time_weak`` and is
    surfaced, so the beat stands instead of being repaired."""
    for obj in ("the gala", "Ohio"):
        found = timed(obj)
        assert isinstance(found, Unnormalizable), found
        assert found.reason is VerdictReason.UNRESOLVED_TIME
        assert found.vague_time_weak
        assert surfaces(claim_of(found))
        assert surfaces(claim_of(found, layer="extraction"))


def test_a_vague_time_elsewhere_keeps_the_safe_disposition() -> None:
    """The complement: a core relation (``located_at``, which can contradict where the speaker
    was), a weak relation naming another character, a detector's time finding, a claim merged
    with one and protected content are not surfaced; a time that resolves is a proposition."""
    core = timed("Ohio", relation="located_at")
    assert isinstance(core, Unnormalizable), core
    assert core.reason is VerdictReason.UNRESOLVED_TIME
    assert not core.vague_time_weak
    assert not surfaces(claim_of(core))
    other = timed("Wren", subject="Maren", speaker=MAREN, context=CAST)
    assert isinstance(other, Unnormalizable), other
    assert other.reason is VerdictReason.UNRESOLVED_TIME
    assert not other.vague_time_weak
    assert not surfaces(claim_of(other))
    weak = timed("the gala")
    assert not surfaces(claim_of(weak, layer="detector"))
    assert not surfaces(replace(claim_of(weak), merged=("detector",)))
    assert not surfaces(replace(claim_of(weak), category="protected_content"))
    assert isinstance(timed("the gala", time="yesterday"), Proposition)


# -- #479's second part (ADR-163): what an unresolved weak-relation claim is marked ------------

WREN = "01JA00000000000000000000W1"
MAREN = "01JA00000000000000000000M1"
CAST = ResolutionContext(
    EntityIndex(
        [
            EntityEntry(MAREN, "person", "Maren", "feminine", character_id=MAREN),
            EntityEntry(WREN, "person", "Wren", "feminine", character_id=WREN),
            EntityEntry(vs.OHIO, "place", "Ohio"),
        ]
    ),
    player_id=WREN,
)


def said(subject: str, relation: str, obj: str | None, speaker: str = MAREN) -> Normalized:
    return normalize(
        ClaimSketch(subject_text=subject, relation_text=relation, object_text=obj, declared=True),
        speaker,
        3,
        registry=vs.REGISTRY,
        context=CAST,
        basis=BASIS,
        introduce=Introductions(),
    )


@pytest.mark.parametrize(
    ("subject", "relation", "obj"),
    [
        ("Maren", "looks_up_from", "wiping_down_the_bar"),  # an object no entity holds
        ("the inn", "has_been_in_business_for", "a hundred years"),  # a subject too
        ("the regulars", "needed", None),  # object-less
        ("the inn", "is_near", "Ohio"),  # the other argument is a place, not a character
        ("Maren", "talks_about", "Crossroads Inn"),  # an unknown proper name (ADR-251: no "the")
        ("Maren", "looks_up_from", "it"),  # a pronoun with no antecedent
    ],
)
def test_a_weak_relation_naming_something_untracked_is_marked(
    subject: str, relation: str, obj: str | None
) -> None:
    found = said(subject, relation, obj)
    assert isinstance(found, Unnormalizable), found
    assert (found.weak_relation, found.touches_character, found.untracked_weak) == (
        True,
        False,
        True,
    )


@pytest.mark.parametrize(
    ("subject", "relation", "obj"),
    [
        ("Wren", "looks_up_from", "some stools"),  # the player's character (an open phrase)
        ("the bar", "reminds", "Wren"),
        ("the stew", "pleases", "Maren"),  # Maren, from the narrator: another character
    ],
)
def test_a_weak_relation_touching_another_character_is_not_marked(
    subject: str, relation: str, obj: str | None
) -> None:
    found = said(
        subject, relation, obj, speaker=MAREN if "Maren" not in (subject, obj) else NARRATOR
    )
    assert isinstance(found, Unnormalizable), found
    assert found.weak_relation
    assert found.touches_character
    assert not found.untracked_weak


def test_a_composed_renders_own_character_is_not_the_narrators_other() -> None:
    """#484 (the owner's option (a)): on the composition path the narrator's "other character"
    excludes the turn's render characters, so a weak texture claim about Maren surfaces as on
    her own render's beats; Wren, not a render character, is still another."""
    composed = dataclasses.replace(CAST, composing=frozenset({MAREN}))
    sketch = ClaimSketch(
        subject_text="Maren", relation_text="wipes_down", object_text="some counters", declared=True
    )
    found = normalize(
        sketch,
        NARRATOR,
        3,
        registry=vs.REGISTRY,
        context=composed,
        basis=BASIS,
        introduce=Introductions(),
    )
    assert isinstance(found, Unnormalizable)
    assert (found.weak_relation, found.touches_character) == (True, False)
    other = normalize(
        replace_subject(sketch, "Wren"),
        NARRATOR,
        3,
        registry=vs.REGISTRY,
        context=composed,
        basis=BASIS,
        introduce=Introductions(),
    )
    assert isinstance(other, Unnormalizable)
    assert other.touches_character


def replace_subject(sketch: ClaimSketch, subject: str) -> ClaimSketch:
    return dataclasses.replace(sketch, subject_text=subject)


@pytest.mark.parametrize(
    ("subject", "relation", "obj"),
    [
        ("Maren", "knows", "the ferryman"),  # a core relation: option 2 governs it
        ("the ferryman", "located_at", "Ohio"),
    ],
)
def test_other_unresolved_claims_are_not_untracked_weak(
    subject: str, relation: str, obj: str | None
) -> None:
    found = said(subject, relation, obj)
    assert isinstance(found, Unnormalizable), found
    assert not found.untracked_weak


def test_declared_and_extraction_claims_surface_detector_findings_do_not() -> None:
    """A declared or extraction claim surfaces, merged with each other or not; a detector
    finding, a claim merged with one, and protected content keep the safe disposition
    (``extraction.surfaces``)."""
    found = said("Maren", "looks_up_from", "wiping_down_the_bar")
    assert isinstance(found, Unnormalizable)
    own = DetectedClaim(
        span=(2, 0, 10),
        layer="extraction",
        category="extracted",
        channel="do",
        speaker=MAREN,
        unnormalized=found,
    )
    assert surfaces(own)
    assert not surfaces(replace(own, layer="detector", category="possession"))
    assert surfaces(replace(own, layer="declared", category="declared"))
    assert surfaces(replace(own, merged=("extraction",), layer="declared"))
    assert not surfaces(replace(own, merged=("detector",)))
    assert not surfaces(replace(own, category="protected_content"))
    assert not surfaces(replace(own, unnormalized=said("Maren", "knows", "the ferryman")))  # type: ignore[arg-type]


# -- #978 (ADR-219): an extraction claim whose mention names nothing the story holds passes ----

KEY_A = "01JA00000000000000000000K1"
KEY_B = "01JA00000000000000000000K2"
TWO_KEYS = dataclasses.replace(
    CAST,
    index=EntityIndex(
        [
            EntityEntry(MAREN, "person", "Maren", "feminine", character_id=MAREN),
            EntityEntry(WREN, "person", "Wren", "feminine", character_id=WREN),
            EntityEntry(KEY_A, "item", "the brass key", descriptors=("key",)),
            EntityEntry(KEY_B, "item", "the iron key", descriptors=("key",)),
        ]
    ),
)


def extraction(found: Normalized, relation: str = "located_at") -> DetectedClaim:
    assert isinstance(found, Unnormalizable), found
    return DetectedClaim(
        span=(1, 0, 10),
        layer="extraction",
        category="extracted",
        channel="do",
        speaker=MAREN,
        unnormalized=found,
        sketch=ClaimSketch(subject_text="", relation_text=relation, declared=True),
    )


@pytest.mark.parametrize(
    ("subject", "relation", "obj"),
    [
        ("ring of keys", "located_at", "by the hearth"),  # the E-06 evidence: an ``any`` slot
        ("Maren", "knows", "the ferryman"),  # a person slot never mints
        ("Maren", "looks_up_from", "wiping_down_the_bar"),  # a weak relation, as #479
        ("Maren", "talks_about", "Crossroads Inn"),  # an unknown proper name (ADR-251: no "the")
        ("Maren", "looks_up_from", "it"),  # a pronoun with no antecedent
    ],
)
def test_an_untracked_mention_is_marked_and_passes(
    subject: str, relation: str, obj: str | None
) -> None:
    found = said(subject, relation, obj)
    assert isinstance(found, Unnormalizable), found
    assert (found.reason, found.touches_character, found.untracked_mention) == (
        VerdictReason.UNRESOLVED_ENTITY,
        False,
        True,
    )
    assert passes(extraction(found, relation))


@pytest.mark.parametrize(
    ("subject", "relation", "obj"),
    [
        ("the stranger", "knows", "Wren"),  # the player's character, under a core relation
        ("the stew", "pleases", "Wren"),  # and under a weak one
    ],
)
def test_a_mention_touching_another_character_does_not_pass(
    subject: str, relation: str, obj: str | None
) -> None:
    """#978: ``touches_character`` is recorded under a registered relation too."""
    found = said(subject, relation, obj)
    assert isinstance(found, Unnormalizable), found
    assert found.touches_character
    assert not found.untracked_mention
    assert not passes(extraction(found, relation))


def test_an_ambiguous_mention_does_not_pass() -> None:
    found = normalize(
        ClaimSketch(
            subject_text="the key", relation_text="located_at", object_text="Ohio", declared=True
        ),
        MAREN,
        3,
        registry=vs.REGISTRY,
        context=TWO_KEYS,
        basis=BASIS,
        introduce=Introductions(),
    )
    assert isinstance(found, Unnormalizable), found
    assert found.reason is VerdictReason.UNRESOLVED_ENTITY
    assert found.resolution is not None
    assert found.resolution.candidates
    assert not found.untracked_mention
    assert not passes(extraction(found))


def test_an_empty_mention_or_another_reason_does_not_pass() -> None:
    bare = Unnormalizable(VerdictReason.UNRESOLVED_ENTITY, "no_mention")  # no resolver ran
    assert not bare.untracked_mention
    other = said("Maren", "dead", "the world")  # an object on a predicate that takes none
    assert isinstance(other, Unnormalizable)
    assert other.reason is VerdictReason.ARGUMENT_TYPE
    assert not other.untracked_mention


@pytest.mark.parametrize(
    "relation", ["holds", "has", "carries", "owns", "consumed", "quantity", "time_is"]
)
def test_a_tracked_relation_does_not_pass(relation: str) -> None:
    assert tracked_relation(relation)
    found = said("ring of keys", "located_at", "by the hearth")
    assert not passes(extraction(found, relation))


def test_only_an_extraction_finding_of_its_own_passes() -> None:
    """A declared claim (surfaced as #479), a detector finding, a claim merged with one, and
    protected content never pass."""
    own = extraction(said("ring of keys", "located_at", "by the hearth"))
    assert passes(own)
    assert passes(replace(own, merged=("declared",)))
    assert not passes(replace(own, layer="declared", category="declared"))
    assert not passes(replace(own, layer="detector", category="possession"))
    assert not passes(replace(own, merged=("detector",)))
    assert not passes(replace(own, category="protected_content"))
    assert not passes(replace(own, unnormalized=None))


@pytest.mark.parametrize("code", [ReasonCode.UNKNOWN_NAME, ReasonCode.NO_ANTECEDENT])
def test_an_untracked_reason_with_candidates_does_not_pass(code: ReasonCode) -> None:
    """#1064 item 4: ``untracked_mention`` needs no candidates as well as an untracked reason.
    A resolution that found nothing by name or antecedent but still lists candidates is not a
    silent pass; the same resolution with none is. #1218 item 2: ``untracked_weak`` (#479's
    surfacing, a weak relation's argument) needs the same."""
    listed = Uncertain(Reason(code), candidates=("ent_a", "ent_b"))
    found = Unnormalizable(VerdictReason.UNRESOLVED_ENTITY, code.value, resolution=listed)
    assert not found.untracked_mention
    bare = dataclasses.replace(found, resolution=Uncertain(Reason(code)))
    assert bare.untracked_mention
    weak = dataclasses.replace(found, weak_relation=True)
    assert not weak.untracked_weak
    assert dataclasses.replace(weak, resolution=Uncertain(Reason(code))).untracked_weak
