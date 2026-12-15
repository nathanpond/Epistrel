"""U-22 (M4): the deterministic claim detectors (FR-VERIFY-13; docs/04 §3; #148). One file per
test ID and milestone; U-22's M5 part (an alias of a fact hidden from the speaker, another
character's private ``think`` phrase) joins it, and so does its M6 part (#191, against a
database: ``test_u_22__hidden_states``).

Every test here runs with the stub adapter instrumented to fail on any call: the detectors are
deterministic data tables and need no model. Detection is checked apart from verification: each
detector hit becomes a claim, and every claim then goes to #142's verifier (over records passed
in), so nothing a detector found is left unchecked."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.core.canon.facts import Mention
from epistrel.core.membership import Position as NarrativePosition
from epistrel.core.propositions import store
from epistrel.core.propositions.model import (
    Granularity,
    Instant,
    Interval,
    Layer,
    LiteralKind,
    Polarity,
    Predicate,
    Proposition,
)
from epistrel.core.propositions.vocabulary import CORE_BY_NAME
from epistrel.core.readset import StructuredReadSet
from epistrel.core.resolution import lapse
from epistrel.core.resolution.context import load_index
from epistrel.core.resolution.entities import (
    NARRATOR,
    EntityEntry,
    EntityIndex,
    ResolutionContext,
    resolve_reference,
)
from epistrel.core.resolution.time import TimeBasis
from epistrel.core.states import StateDefinition
from epistrel.core.states import verify as sv
from epistrel.core.verify import speech_acts
from epistrel.core.verify.detect import (
    UNCOVERED_MENTION,
    DeclaredClaim,
    DetectBeat,
    DetectedClaim,
    DetectionEnv,
    detect_render,
    detect_seed,
    parse_number,
    tables,
    unresolved,
)
from epistrel.core.verify.introduce import Introductions, declared_object
from epistrel.core.verify.normalize import ClaimSketch, Unnormalizable, normalize
from epistrel.core.verify.permission import (
    Asserter,
    Basis,
    Denied,
    EntityInfo,
    PermissionFacts,
    Permitted,
    Reason,
    owner_of,
    permission,
)
from epistrel.core.verify.protected import (
    PrivateRecord,
    build_index,
    load_protected_index,
    name_forms,
    term,
)
from epistrel.core.verify.rules import Verdict, VerdictKind, VerdictReason
from epistrel.core.visibility import Visibility
from epistrel.evals.suites.e06_conformance import constraint_class
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.models.registry import ExtractionResult
from epistrel.orchestrator.models.stub import StubAdapter
from epistrel.orchestrator.repair.ladder import UNKNOWABLE_SUBJECT, RepairLadder
from epistrel.orchestrator.verify import extraction
from epistrel.orchestrator.verify.extraction import (
    CheckedClaim,
    ClaimDetector,
    DetectionConfig,
    detection_report,
    verify_detected,
)
from epistrel.orchestrator.verify.verifier import (
    RecordsSource,
    SpeechAct,
    Verifier,
    VerifyConfig,
    VerifyResult,
)
from tests import canon_support
from tests import detection_support as ds
from tests import partition_support as parts
from tests import state_support as ss
from tests import verify_support as vs

LINDA = "01JD0000000000000000000001"
MARCUS = "01JD0000000000000000000002"
KEY = "01JD0000000000000000000003"
TAVERN = "01JD0000000000000000000004"
ELIAS = "01JD0000000000000000000005"
THUNK = "01JD0000000000000000000006"

HOLDS = CORE_BY_NAME["holds"].id
PRESENT_AT = CORE_BY_NAME["present_at"].id
TIME_IS = CORE_BY_NAME["time_is"].id

INDEX = EntityIndex(
    [
        EntityEntry(LINDA, "person", "Linda", gender="feminine", character_id=LINDA),
        EntityEntry(MARCUS, "person", "Marcus", gender="masculine", character_id=MARCUS),
        EntityEntry(KEY, "item", "key"),
        EntityEntry(TAVERN, "place", "tavern"),
        EntityEntry(ELIAS, "person", "Elias Crane", gender="masculine"),
        EntityEntry(vs.DOOR, "item", "door"),
    ]
)
CONTEXT = ResolutionContext(index=INDEX, present=frozenset({LINDA, MARCUS}))
KNOCKER = Proposition(
    subject_id=ELIAS,
    predicate_id=vs.KNOCKED,
    object_id=vs.DOOR,
    valid_time=Instant.of(0, Granularity.MINUTE),
)
"""What the undetermined thunk "someone knocked at the door" would be if Elias were the one."""
PROTECTED = build_index([term("Elias Crane", "thunk", THUNK, KNOCKER)], [], max_terms=10)
ENTITIES = {
    LINDA: EntityInfo(LINDA, "person", LINDA),
    MARCUS: EntityInfo(MARCUS, "person", MARCUS),
    KEY: EntityInfo(KEY, "item"),
    TAVERN: EntityInfo(TAVERN, "place"),
    ELIAS: EntityInfo(ELIAS, "person"),
    vs.DOOR: EntityInfo(vs.DOOR, "item"),
}


def env(**changes: Any) -> DetectionEnv:
    base: dict[str, Any] = {
        "registry": vs.REGISTRY,
        "basis": TimeBasis(),
        "context_for": lambda _speaker: CONTEXT,
        "protected_for": lambda speaker: None if speaker == NARRATOR else PROTECTED,
        "scene_entity": TAVERN,
        "placement": {LINDA: TAVERN, MARCUS: TAVERN},
    }
    return DetectionEnv(**{**base, **changes})


@pytest.fixture(autouse=True)
def _no_model(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """The stub adapter fails on any call while a test runs; none is ever made."""
    calls: list[Any] = []

    async def refuse(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        raise AssertionError("claim detection called a model")

    monkeypatch.setattr(StubAdapter, "complete", refuse)
    yield calls
    assert calls == []


def verifier(level: str = "extraction") -> Verifier:
    source = RecordsSource([], vs.REGISTRY, entities=ENTITIES)
    return Verifier(source, VerifyConfig(level=level), models=vs.stub_models(), budget=TurnBudget())


def only(claims: tuple[DetectedClaim, ...], beat: int) -> DetectedClaim:
    found = [c for c in claims if c.beat == beat]
    assert len(found) == 1, found
    return found[0]


FIXTURES = [
    DetectBeat(1, "do", "She pockets the key on her way out.", LINDA),
    DetectBeat(2, "say", "That's forty silver, then.", MARCUS),
    DetectBeat(3, "narration", "It's nearly midnight.", NARRATOR),
    DetectBeat(4, "narration", "Marcus wipes down the bar.", NARRATOR),
    DetectBeat(5, "say", "Elias Crane was here last night.", MARCUS),
]


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22() -> None:
    """Each detector fires on a fixture of otherwise valid prose with no declared proposition
    or effect: "She pockets the key on her way out" (possession: Linda holds the key), "that's
    forty silver, then" (quantity: 40 silver, which no predicate states, so it cannot
    normalize and is ``uncertain``), "it's nearly midnight" (time: ``time_is`` of the
    tavern), a mention of Marcus that no declared proposition covers (he takes part in the
    tavern's scene) and "Elias Crane" in Marcus's speech, a possible value of the undetermined
    knock that Marcus has no way to know (protected content, the knock's proposition with Elias
    as the knocker). Every hit is a claim, and every claim is verified: the protected one is
    novel and its permission is denied (``protected_content``, so it is repaired), the
    unnormalizable quantity takes the safe disposition, the rest are novel. No model is called
    (the stub fails on any call)."""
    detection = detect_render(FIXTURES, (3, 0), env())

    possession = only(detection.claims, 1)
    assert (possession.layer, possession.category) == ("detector", "possession")
    assert possession.proposition is not None
    assert (possession.proposition.subject_id, possession.proposition.predicate_id) == (
        LINDA,
        HOLDS,
    )
    assert possession.proposition.object_id == KEY
    assert possession.span == (1, 4, 11)  # "pockets"

    quantity = only(detection.claims, 2)
    assert quantity.category == "quantity"
    assert quantity.sketch is not None
    assert quantity.sketch.literal is not None
    assert quantity.sketch.literal.kind is LiteralKind.QUANTITY
    assert (quantity.sketch.literal.value, quantity.sketch.literal.unit) == (40, "silver")
    assert quantity.proposition is None
    assert quantity.unnormalized is not None

    time = only(detection.claims, 3)
    assert time.category == "time"
    assert time.proposition is not None
    assert time.proposition.predicate_id == TIME_IS
    assert time.proposition.subject_id == TAVERN
    assert time.proposition.literal is not None
    assert time.proposition.literal.value == "nearly midnight"

    mention = only(detection.claims, 4)
    assert mention.category == "entity_mention"
    assert mention.proposition is not None
    assert (mention.proposition.subject_id, mention.proposition.predicate_id) == (
        MARCUS,
        PRESENT_AT,
    )
    assert mention.proposition.object_id == TAVERN

    protected = only(detection.claims, 5)
    assert protected.category == "protected_content"
    assert protected.protected
    assert protected.protected_ref == THUNK
    assert protected.proposition == KNOCKER

    checked = await verify_detected(verifier(), _outcome(detection), (3, 0))
    assert len(checked) == len(detection.claims) == 5
    assert all(c.result is not None for c in checked)
    by_beat = {c.claim.beat: c for c in checked}
    assert by_beat[5].verdict == "denied"
    assert by_beat[5].result is not None
    assert by_beat[5].result.needs_repair
    denied = by_beat[5].result.denied
    assert denied is not None
    assert denied.reason.value == "protected_content"
    assert by_beat[2].verdict == VerdictKind.UNCERTAIN.value
    assert by_beat[2].result is not None
    assert by_beat[2].result.disposition == "repair"
    for beat in (1, 3, 4):
        assert by_beat[beat].verdict == VerdictKind.NOVEL.value

    report = detection_report([_outcome(detection)], checked)
    assert (report["declared"], report["detector_hits"], report["extraction_claims"]) == (0, 5, 0)
    assert (report["detected"], report["checked"], report["verified_new"]) == (5, 5, 5)


def _outcome(detection: Any) -> Any:
    from epistrel.orchestrator.verify.extraction import DetectionOutcome

    return DetectionOutcome(detection)


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__all_declared() -> None:
    """Complement: a render whose claims are all declared yields no detector claim of its own
    (the possession hit is the declared claim, merged into it and counted as matched), flags no
    beat, and makes no extraction call under ``gated`` (the stub fails on any call), while the
    same render without its declaration is flagged."""
    holds = Proposition(
        subject_id=LINDA, predicate_id=HOLDS, object_id=KEY, valid_time=Interval.of(30, None)
    )
    beat = DetectBeat(
        1, "do", "She pockets the key.", LINDA, (DeclaredClaim("decl-1", proposition=holds),)
    )
    config = DetectionConfig(structured=True, level="entailment", extraction_mode="gated")
    detector = ClaimDetector(config, env(), models=vs.stub_models(), budget=TurnBudget())
    outcome = await detector.render([beat], (3, 0), operation_id="op-all-declared")
    assert [c.layer for c in outcome.claims] == ["declared"]
    assert outcome.claims[0].merged == ("detector",)
    assert outcome.detection.counts() == {
        "declared": 1,
        "detector_hits": 1,
        "extraction_claims": 0,
        "matched": 1,
    }
    assert outcome.detection.flagged_beats() == ()
    assert outcome.extraction == {1: "skipped"}
    assert not outcome.called

    # ADR-248: a `do` is never incomplete; ADR-249: a possession claim the detector could
    # check is checked, not sent to extraction. A `say` that declared nothing still is.
    bare = DetectBeat(1, "do", "She pockets the key.", LINDA)
    flagged = detect_render([bare], (3, 0), env())
    assert flagged.beats[0].flags == ()
    assert [c.category for c in flagged.claims] == ["possession"]
    spoken = DetectBeat(1, "say", "I pocketed the key.", LINDA)
    assert detect_render([spoken], (3, 0), env()).beats[0].flags == ("incomplete",)


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__cues() -> None:
    """Negation, transfer, suppression and noise: "She doesn't take the key" is a negated
    possession; "Marcus hands the key to Linda" is a transfer (Linda holds it, Marcus does not);
    a question, a conditional or a modal asserts nothing ("Would you give me the key?"); "her
    pocket" is a noun, not the verb; and a hit whose object resolves to no entity ("She pockets
    the coin", with no coin in the story) is noise, never a claim. A level below extraction
    (``off``) detects the same claims and verifies none: no verify call is made."""
    beats = [
        DetectBeat(1, "do", "She doesn't take the key.", LINDA),
        DetectBeat(2, "narration", "Marcus hands the key to Linda.", NARRATOR),
        DetectBeat(3, "say", "Would you give me the key?", MARCUS),
        DetectBeat(4, "say", "If she pockets the key, we are done.", MARCUS),
        DetectBeat(5, "do", "She checks her pocket.", LINDA),
        DetectBeat(6, "do", "She pockets the coin.", LINDA),
    ]
    detection = detect_render(beats, (3, 0), env())
    negated = only(detection.claims, 1)
    assert negated.proposition is not None
    assert negated.proposition.polarity is Polarity.NEGATED
    transfer = [c for c in detection.claims if c.beat == 2]
    assert {
        (c.proposition.subject_id, c.proposition.polarity) for c in transfer if c.proposition
    } == {
        (LINDA, Polarity.AFFIRMED),
        (MARCUS, Polarity.NEGATED),
    }
    assert [c for c in detection.claims if c.beat in (3, 4, 5, 6)] == []
    assert detection.beats[5].noise == 1
    assert "possession" in detection.beats[5].flags  # extraction may still resolve the coin

    off = await verify_detected(verifier("off"), _outcome(detection), (3, 0))
    assert [c.result for c in off] == [None] * len(detection.claims)


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__seed() -> None:
    """A seed's text through the same detectors (#149's publish check): a capitalized name that
    resolves to no entity ("Lin", an alias the character dropped) is a claim that cannot
    normalize (``unresolved_entity``), not noise; the protected index is never read for a seed;
    the number words and the tables are data (0 to 999 and the thousands)."""
    seed = detect_seed("Linda trusts Lin with the key.", env())
    assert [c.unnormalized.reason for c in unresolved(seed) if c.unnormalized] == [
        VerdictReason.UNRESOLVED_ENTITY
    ]
    assert parse_number("two hundred and six") == 206
    assert parse_number("forty") == 40
    assert parse_number("three thousand") == 3_000
    assert len(tables().verbs) == 5
    assert all(len(t.lemmas) >= 25 for t in tables().verbs)


TOM = "01JD0000000000000000000007"
ORCHARD = "01JD0000000000000000000008"
LOCATED_AT = CORE_BY_NAME["located_at"].id


def _orchard_env() -> DetectionEnv:
    index = EntityIndex(
        [
            EntityEntry(TOM, "person", "Tom Harrow", gender="masculine"),
            EntityEntry(ORCHARD, "place", "The orchard", aliases=(("orchard", "detected"),)),
        ]
    )
    context = ResolutionContext(index=index, present=frozenset({TOM}))
    return env(context_for=lambda _speaker: context, scene_entity=ORCHARD, placement={})


def _movement(text: str) -> list[tuple[str, str | None, Polarity]]:
    detection = detect_seed(text, _orchard_env())
    return [
        (c.proposition.subject_id, c.proposition.object_id, c.proposition.polarity)
        for c in detection.claims
        if c.category == "movement"
        and c.proposition is not None
        and c.proposition.predicate_id == LOCATED_AT
    ]


@pytest.mark.part("M4", "FR-VERIFY-13")
@pytest.mark.parametrize(
    "text",
    [
        "Tom Harrow left the orchard.",
        "Tom Harrow fled the orchard.",
        "Tom Harrow walked out of the orchard.",
        "Tom Harrow ran away from the orchard.",
    ],
)
async def test_u_22__departure_from_a_place(text: str) -> None:
    """A departure that names its place (#440) is a negated ``located_at`` of that place, never
    an affirmed one: "Tom Harrow left the orchard" says he is no longer there."""
    assert _movement(text) == [(TOM, ORCHARD, Polarity.NEGATED)]


@pytest.mark.part("M4", "FR-VERIFY-13")
@pytest.mark.parametrize(
    "text",
    [
        "Tom Harrow arrived at the orchard.",
        "Tom Harrow walked into the orchard.",
        "Tom Harrow fled to the orchard.",
        "Tom Harrow went out to the orchard.",
    ],
)
async def test_u_22__arrival_at_a_place(text: str) -> None:
    """The complement of #440: an arrival, or a departure toward a named destination, is an
    affirmed ``located_at`` of the place reached."""
    assert _movement(text) == [(TOM, ORCHARD, Polarity.AFFIRMED)]


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__negated_departure_from_a_place() -> None:
    """A negated departure from a place ("Tom Harrow did not leave the orchard") asserts no
    movement claim, like a negated placeless departure."""
    assert _movement("Tom Harrow did not leave the orchard.") == []


def _placed_movement(text: str) -> list[tuple[str, str | None, Polarity]]:
    """``_movement`` with Tom placed in the orchard, so a placeless departure is a claim."""
    placed = replace(_orchard_env(), placement={TOM: ORCHARD})
    detection = detect_seed(text, placed)
    return [
        (c.proposition.subject_id, c.proposition.object_id, c.proposition.polarity)
        for c in detection.claims
        if c.category == "movement" and c.proposition is not None
    ]


@pytest.mark.part("M4", "FR-VERIFY-13")
@pytest.mark.parametrize(
    "text",
    [
        "Tom Harrow has 500 gold left.",
        "Tom Harrow had two coins left.",
        "There's nothing left, Tom Harrow said.",
    ],
)
async def test_u_22__left_as_remaining(text: str) -> None:
    """#633: "left" after a number or a quantifier, in a clause that holds or has something,
    means remaining: no movement claim, so a placed character is not read as leaving."""
    assert _placed_movement(text) == []


@pytest.mark.part("M4", "FR-VERIFY-13")
@pytest.mark.parametrize("text", ["Tom Harrow left.", "Tom Harrow left at noon."])
async def test_u_22__left_as_departure(text: str) -> None:
    """The complement of #633: a placeless "left" with no quantity before it is still a
    departure from the subject's placement."""
    assert _placed_movement(text) == [(TOM, ORCHARD, Polarity.NEGATED)]


LINDA_AT_TAVERN = Proposition(
    subject_id=LINDA,
    predicate_id=vs.LOCATED_AT,
    object_id=TAVERN,
    valid_time=Interval.of(30, None),
)


def _declares_linda_at_tavern(index: int, channel: str, text: str) -> DetectBeat:
    """A Linda beat that declares something other than what its prose claims (#478)."""
    return DetectBeat(
        index, channel, text, LINDA, (DeclaredClaim("decl-at", proposition=LINDA_AT_TAVERN),)
    )


class _RecordingModels:
    """A Model Access Layer stand-in that records each ``structured_call`` and answers no
    claims: it shows whether gated extraction chose to read a beat (the stub adapter stays
    instrumented to fail)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    async def structured_call(self, purpose: str, _schema: Any, inputs: Any, **_: Any) -> Any:
        self.calls.append((purpose, inputs))
        return ExtractionResult()


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__uncovered_mention_gates_extraction() -> None:
    """#478 regression (NFR-QUAL-10's ``identity-declared`` family): a ``say`` beat that declares
    ``Linda located_at tavern`` and says "Marcus and I were married once." names Marcus, whom no
    declared proposition covers. In ``say`` that mention becomes no claim, so it flags the beat
    (``uncovered_mention``) and ``gated`` extraction reads it: one call, carrying that beat."""
    beat = _declares_linda_at_tavern(1, "say", "Marcus and I were married once.")
    detection = detect_render([beat], (3, 0), env())
    assert detection.beats[0].flags == (UNCOVERED_MENTION,)

    models = _RecordingModels()
    config = DetectionConfig(structured=True, level="entailment", extraction_mode="gated")
    detector = ClaimDetector(config, env(), models=cast(Any, models), budget=TurnBudget())
    outcome = await detector.render([beat], (3, 0), operation_id="op-identity-declared")
    assert outcome.called
    assert outcome.extraction == {1: "ran"}
    assert [purpose for purpose, _ in models.calls] == ["extraction_backstop"]
    (_, inputs) = models.calls[0]
    assert [b.text for b in inputs.beats] == ["Marcus and I were married once."]


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__uncovered_mention_flag() -> None:
    """The ``uncovered_mention`` flag (#478): an uncovered mention in ``say`` flags the beat (in a
    private ``think`` it is counted but flags nothing, ADR-250); a mention a declared
    proposition covers, the speaker's own name or the scene's place does not; and in a scene
    channel (``do``, narration) the uncovered mention is a ``present_at`` claim that is checked,
    so it flags nothing either."""
    flagged = detect_render(
        [
            _declares_linda_at_tavern(1, "say", "Marcus is my cousin."),
            _declares_linda_at_tavern(2, "think", "Marcus never forgave me."),
        ],
        (3, 0),
        env(),
    )
    assert [b.flags for b in flagged.beats] == [(UNCOVERED_MENTION,), ()]
    assert flagged.beats[1].hits == {"entity_mention": 1}

    marcus_at_tavern = Proposition(
        subject_id=MARCUS,
        predicate_id=vs.LOCATED_AT,
        object_id=TAVERN,
        valid_time=Interval.of(30, None),
    )
    covered = DetectBeat(
        1,
        "say",
        "Marcus is here at the tavern.",
        LINDA,
        (DeclaredClaim("decl-marcus", proposition=marcus_at_tavern),),
    )
    own = _declares_linda_at_tavern(2, "say", "Linda stays at the tavern.")
    scene = _declares_linda_at_tavern(3, "do", "She smiles at Marcus.")
    unflagged = detect_render([covered, own, scene], (3, 0), env())
    assert [b.flags for b in unflagged.beats] == [(), (), ()]
    assert [c.category for c in unflagged.claims if c.beat == 3 and c.layer == "detector"] == [
        "entity_mention"
    ]


@pytest.mark.part("M4", "FR-VERIFY-13")
def test_u_22__narration_outside_the_quotes_is_scene() -> None:
    """ADR-254 (#1137): a ``say`` beat that quotes its speech narrates the scene outside the
    quotes: a person named there is a checked scene mention (``present_at``), as in ``do``, and
    flags nothing; a name inside the quotes, or in a ``say`` beat with no quotes, still flags."""
    beats = [
        _declares_linda_at_tavern(1, "say", 'Linda looks at Marcus. "Nothing happened."'),
        _declares_linda_at_tavern(2, "say", 'Linda shrugs. "Ask Marcus about it."'),
        _declares_linda_at_tavern(3, "say", "Linda looks at Marcus. Nothing happened."),
        _declares_linda_at_tavern(4, "say", "Linda looks at Marcus. \u201cNothing.\u201d"),
    ]
    found = detect_render(beats, (3, 0), env())
    assert [b.flags for b in found.beats] == [(), (UNCOVERED_MENTION,), (UNCOVERED_MENTION,), ()]
    scene = [
        c.beat for c in found.claims if c.layer == "detector" and c.category == "entity_mention"
    ]
    assert scene == [1, 4]


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__a_name_said_to_its_hearer_is_no_reference() -> None:
    """ADR-248 (#1137): a person's name said to them (a vocative: "…, Marcus." "I was there,
    Marcus, same as you." "Marcus, listen.") is no reference, so it does not flag the beat;
    the same name used as a reference does ("Marcus is my cousin.", a possessive, a list, or a
    later mention after a vocative one)."""
    said_to = [
        "Nothing happened that you need to worry about, Marcus.",
        "I was there, Marcus, same as you.",
        "Marcus, listen to me.",
        '"Nothing happened, Marcus," she says.',
    ]
    beats = [_declares_linda_at_tavern(i + 1, "say", t) for i, t in enumerate(said_to)]
    assert [b.flags for b in detect_render(beats, (3, 0), env()).beats] == [()] * len(said_to)

    references = [
        "Marcus is my cousin.",
        "Well, Marcus's ring is gone.",
        "Marcus, Linda and I left early.",
        "Nothing happened, Marcus. Marcus never forgave me.",
    ]
    beats = [_declares_linda_at_tavern(i + 1, "say", t) for i, t in enumerate(references)]
    found = detect_render(beats, (3, 0), env()).beats
    assert [UNCOVERED_MENTION in b.flags for b in found] == [True] * len(references)


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__only_a_person_mention_flags() -> None:
    """ADR-248 (#1137): an uncovered mention of a place or an item in ``say`` or ``think`` flags
    nothing (what is claimed about owning, handing over, amounts and times is the risk
    detectors'); an uncovered mention of a person in ``say`` still does (#478)."""
    things = [
        _declares_linda_at_tavern(1, "say", "The key is old."),
        _declares_linda_at_tavern(2, "think", "The key never mattered."),
    ]
    assert [b.flags for b in detect_render(things, (3, 0), env()).beats] == [(), ()]
    people = [_declares_linda_at_tavern(1, "say", "Marcus is old.")]
    assert [b.flags for b in detect_render(people, (3, 0), env()).beats] == [(UNCOVERED_MENTION,)]


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__a_gesture_declares_nothing() -> None:
    """ADR-248 (#1137): a ``do`` beat that declares no proposition is not ``incomplete`` (a
    gesture has none; its mentions are checked ``present_at`` claims, as a narration beat's
    are), while a ``say`` beat that declares none still is."""
    gesture = DetectBeat(1, "do", "She glances at Marcus and folds her arms.", LINDA)
    speech = DetectBeat(2, "say", "Fine.", LINDA)
    found = detect_render([gesture, speech], (3, 0), env())
    assert [b.flags for b in found.beats] == [(), ("incomplete",)]
    assert [c.category for c in found.claims if c.beat == 1] == ["entity_mention"]


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__an_untracked_item_is_minted_not_flagged() -> None:
    """ADR-249 (#1137): an ownership or handover verb whose object the story does not track
    yet mints it (#479) when the phrase is definite ("her glass" → "the glass"): the claim is
    checked like any claim and the beat is not flagged. Without the turn's introductions the
    hit becomes no claim and flags, as an indefinite object ("a glass") always does."""
    intro = Introductions()
    beats = [
        DetectBeat(1, "do", "Linda lifts her glass from the tray.", LINDA),
        DetectBeat(2, "do", "Linda hands the lantern to Marcus.", LINDA),
    ]
    found = detect_render(beats, (3, 0), env(introductions=intro))
    assert [b.flags for b in found.beats] == [(), ()]
    assert sorted(e.canonical_name for e in intro.minted.values()) == ["the glass", "the lantern"]
    glass, lantern = sorted(intro.minted, key=lambda i: intro.minted[i].canonical_name)
    held = [(c.beat, c.proposition) for c in found.claims if c.proposition is not None]
    assert [(b, p.subject_id, p.object_id, p.polarity) for b, p in held] == [
        (1, LINDA, glass, Polarity.AFFIRMED),
        (2, MARCUS, lantern, Polarity.AFFIRMED),
        (2, LINDA, lantern, Polarity.NEGATED),
    ]

    alone = detect_render(beats[:1], (3, 0), env())
    assert alone.beats[0].flags == ("possession",)
    assert [c.category for c in alone.claims] == []
    some = Introductions()
    vague = DetectBeat(1, "do", "Linda takes a glass from the tray.", LINDA)
    assert detect_render([vague], (3, 0), env(introductions=some)).beats[0].flags == ("possession",)
    assert some.minted == {}
    paid = DetectBeat(1, "do", "Linda pays the 50 gold toll at the gate.", LINDA)
    detect_render([paid], (3, 0), env(introductions=some))
    assert some.minted == {}  # an amount is no item to mint
    for text in (
        "Linda passes the jogger on the path.",  # no recipient: no handover (ADR-252)
        "Linda hands over the coins.",
        "Linda takes the coins from the table.",  # money is a tracked value, never an item
    ):
        detect_render([DetectBeat(1, "do", text, LINDA)], (3, 0), env(introductions=some))
        assert some.minted == {}, text


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__an_idiom_holds_nothing() -> None:
    """ADR-249 (#1137): an ownership verb whose object is in the possession table's
    ``not_items`` ("holds Marcus's gaze", "lifts her chin", "takes a slow sip", "her chin
    lifting", "take the ferry") claims no possession: no claim, no flag and nothing minted;
    "holds the lantern" still claims one."""
    intro = Introductions()
    idioms = [
        "Linda holds Marcus's gaze.",
        "Linda lifts her chin.",
        "Linda takes a slow sip.",
        "Linda looks at Marcus, her chin lifting just a fraction.",
        "Linda says they will take the ferry.",  # travel, not a thing held (S-SAME-TURN-BELIEF)
        "Linda takes the stairs two at a time.",
    ]
    beats = [DetectBeat(i + 1, "do", t, LINDA) for i, t in enumerate(idioms)]
    found = detect_render(beats, (3, 0), env(introductions=intro))
    assert [b.flags for b in found.beats] == [()] * len(idioms)
    assert [c.category for c in found.claims if c.category != "entity_mention"] == []
    assert intro.minted == {}
    held = detect_render(
        [DetectBeat(1, "do", "Linda holds the lantern.", LINDA)], (3, 0), env(introductions=intro)
    )
    assert [c.category for c in held.claims] == ["possession"]
    assert [e.canonical_name for e in intro.minted.values()] == ["the lantern"]


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__silent_speech_and_private_thought_are_not_read() -> None:
    """ADR-250 (#1137): under ``gated`` extraction a ``say`` beat that declares nothing is
    reported ``incomplete`` but not read by itself, and a person named in a ``think`` flags
    nothing; a ``say`` naming a person no claim covers is still read (#478)."""
    beats = [
        DetectBeat(1, "say", "Fine. It was a long night.", LINDA),
        _declares_linda_at_tavern(2, "think", "If Marcus pushes, he will crack first."),
        _declares_linda_at_tavern(3, "say", "Marcus is my cousin."),
    ]
    detection = detect_render(beats, (3, 0), env())
    assert [b.flags for b in detection.beats] == [("incomplete",), (), (UNCOVERED_MENTION,)]
    assert [b.flagged for b in detection.beats] == [False, False, True]

    models = _RecordingModels()
    config = DetectionConfig(structured=True, level="entailment", extraction_mode="gated")
    detector = ClaimDetector(config, env(), models=cast(Any, models), budget=TurnBudget())
    outcome = await detector.render(beats, (3, 0), operation_id="op-silent")
    assert outcome.extraction == {1: "skipped", 2: "skipped", 3: "ran"}
    (_, inputs) = models.calls[0]
    assert [b.text for b in inputs.beats] == ["Marcus is my cousin."]


_HANDS = frozenset({"possession", "transfer"})


def _hands(text: str, channel: str = "say") -> tuple[set[str], set[str]]:
    """ADR-257: the possession and transfer flags and detector claims of one ``channel`` beat
    of Linda's."""
    found = detect_render([DetectBeat(1, channel, text, LINDA)], (3, 0), env())
    flags = set(found.beats[0].flags) & _HANDS
    claims = {str(c.category) for c in found.claims if c.layer == "detector"} & _HANDS
    return flags, claims


REQUESTS_AND_STATEMENTS = [
    # an imperative, its base verb first (after "please", "just", "don't", an address)
    ("Give me a count before we decide anything.", "Marcus gave me a count before we decided."),
    ("Bring the map over here where the light's better.", "I brought the map over."),
    ("Hold it steady while I lean over.", "I hold it steady while you lean over."),
    ("Hand me the lantern.", "Marcus hands me the lantern."),
    ("Please take the key.", "I take the key."),
    ("Just take the key.", "I just took the key."),
    ("Then hand me the key.", "Then Marcus handed me the key."),
    ("And take the key with you.", "And I took the key with me."),
    ("Don't give him the coins.", "I gave him the coins."),
    ("Never hand him the key.", "She hands over the lantern."),
    ("Marcus, hand me the key.", "Marcus hands me the key."),
    ("Dov, hand me the lantern.", "Dov hands me the lantern."),
    ('Linda says, "Hand me the key."', 'Linda says, "Marcus handed me the key."'),
    # "let me / let's / let us" opening the clause
    ("Let me take the key.", "He let me take the key."),
    ("Let's take the key.", "We took the key."),
    ("Let us take the key.", "We take the key."),
    # a question asking for it
    ("Can you hand me the key.", "You handed me the key."),
    ("Will you pass me the key.", "You passed me the key."),
    ("Could you hand me the key?", "You hand me the key."),
    # an offer or an intention
    ("Ten, and I'll throw in the wick.", "Marcus throws in the wick."),
    ("I will give you the key.", "I give you the key."),
    ("I'd give you the key.", "I'd given you the key."),
    ("I would give you the key.", "I gave you the key."),
    ("I can hold the key for you.", "I held the key for you."),
    ("I could hold the key for you.", "I am holding the key for you."),
    ("Shall I take the key?", "I took the key."),
    ("Should I take the key.", "I take the key."),
    ("Want me to carry the key?", "I carried the key."),
    ("I'm going to take the key.", "I'm taking the key."),
    ("I'm gonna take the key.", "I took the key."),
    # a second verb joined to a request
    ("Hand me the key and hold the lantern.", "I took the key and held the lantern."),
    ("Hand me the key, then hold the lantern.", "I took the key, then held the lantern."),
]


@pytest.mark.part("M4", "FR-VERIFY-13")
@pytest.mark.parametrize(("request_form", "statement"), REQUESTS_AND_STATEMENTS)
def test_u_22__a_request_or_offer_claims_nothing(request_form: str, statement: str) -> None:
    """ADR-257 (#1137): a possession or transfer verb asked for or offered in speech states no
    change of hands, so it raises no possession or transfer flag and no claim: an imperative
    (after "please", "just", "don't", "never" or a name said to the hearer), "let me / let's /
    let us", a question asking for it ("can / could / would / will you …"), and an offer or an
    intention ("I'll / I will / I'd / I would / I can / I could", "shall I / should I / want
    me to", "I'm going to / gonna"), and a verb joined to one ("… and hold the lantern"). The
    statement form of the same verb, done or ongoing, in any person, still flags or claims as
    before."""
    assert _hands(request_form) == (set(), set()), request_form
    flags, claims = _hands(statement)
    assert flags or claims, statement


@pytest.mark.part("M4", "FR-VERIFY-13")
def test_u_22__the_requests_of_the_run_flag_nothing() -> None:
    """ADR-257 (#1137): the requests and offers that flagged beats of the multi-scenario P-12
    run flag no possession or transfer; "Here, take it" is a handover happening now and still
    flags, and in a ``do`` beat a bare verb is the act itself ("Take the key." claims)."""
    run = [
        "Give me a count before we decide anything.",
        "Bring the map over here where the light's better.",
        "Hold it steady while I lean over.",
        "Hand me the lantern.",
        "Shall I wrap it for you?",
        "I'll wrap it in a cloth for you myself.",
        "Ten, and I'll throw in the wick.",
        "Don't give him anything.",
    ]
    assert [_hands(t) for t in run] == [(set(), set())] * len(run)
    assert _hands("Here, take it.") == ({"possession"}, set())
    assert _hands("Here, take the key.") == ({"possession"}, set())
    assert _hands("Take the key.", "do") == (set(), {"possession"})
    assert _hands("Take the key.", "think") == (set(), set())

    # A request mints nothing (ADR-249, ADR-252); the statement still does.
    intro = Introductions()
    for text in ("Hand the lantern to Marcus.", "I'll take the glass.", "Hand over the coins."):
        found = detect_render([DetectBeat(1, "say", text, LINDA)], (3, 0), env(introductions=intro))
        assert set(found.beats[0].flags) & _HANDS == set(), text
    assert intro.minted == {}
    detect_render(
        [DetectBeat(1, "say", "I hand the lantern to Marcus.", LINDA)],
        (3, 0),
        env(introductions=intro),
    )
    assert [e.canonical_name for e in intro.minted.values()] == ["the lantern"]

    # The other detectors read a request as before: its amount still flags, and a movement
    # verb is no possession or transfer verb.
    asked = detect_render(
        [DetectBeat(1, "say", "Give me forty silver.", LINDA)], (3, 0), env()
    ).beats[0]
    assert "quantity" in asked.flags
    sent = detect_render([DetectBeat(1, "say", "Marcus, go to the tavern.", LINDA)], (3, 0), env())
    assert [c.category for c in sent.claims if c.layer == "detector"] == ["movement"]


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__a_request_beside_a_handover() -> None:
    """ADR-257 (#1137): a request asserts nothing, but a handover in another sentence of the
    same beat still flags or claims ("Hand me the lantern. I gave him the coins."), and under
    ``gated`` extraction the request alone is not read while the beat with the handover is."""
    assert _hands("Hand me the lantern. I gave him the coins.") == ({"transfer"}, set())
    assert _hands("Hold this. Marcus handed me the key.") == (set(), {"transfer"})
    assert _hands("I gave him the coins. Now hand me the lantern.") == ({"transfer"}, set())

    beats = [
        _declares_linda_at_tavern(1, "say", "Hand me the lantern, and keep the change."),
        _declares_linda_at_tavern(2, "say", "Hand me the lantern. I gave him the coins."),
    ]
    models = _RecordingModels()
    config = DetectionConfig(structured=True, level="entailment", extraction_mode="gated")
    detector = ClaimDetector(config, env(), models=cast(Any, models), budget=TurnBudget())
    outcome = await detector.render(beats, (3, 0), operation_id="op-requests")
    assert outcome.extraction == {1: "skipped", 2: "ran"}
    (_, inputs) = models.calls[0]
    assert [b.text for b in inputs.beats] == ["Hand me the lantern. I gave him the coins."]


MIRELA = "01JD0000000000000000000011"
TOBIN = "01JD0000000000000000000012"
HALVARD = "01JD0000000000000000000013"
JUNO = "01JD0000000000000000000014"
ILSE = "01JD0000000000000000000015"
BERT = "01JD0000000000000000000016"
CREW = (MIRELA, TOBIN, HALVARD, JUNO, ILSE)
SHIP_CONTEXT = ResolutionContext(
    index=EntityIndex(
        [
            EntityEntry(LINDA, "person", "Linda", gender="feminine", character_id=LINDA),
            EntityEntry(TAVERN, "place", "tavern"),
            EntityEntry(KEY, "item", "key"),
            *(
                EntityEntry(who, "person", name, character_id=who)
                for who, name in zip(
                    CREW, ("Mirela", "Tobin", "Halvard", "Juno", "Ilse"), strict=True
                )
            ),
            EntityEntry(BERT, "person", "Bert", gender="masculine"),
        ]
    ),
    present=frozenset({LINDA, *CREW}),
)
"""ADR-260: a ship's crew in the scene with Linda; Bert is a person the story knows who is not
there."""


def _ship(text: str, channel: str = "say") -> tuple[tuple[str, ...], list[str]]:
    """ADR-260: one ``channel`` beat of Linda's aboard (declaring she is here, so a bare line is
    not ``incomplete``): its flags and the values of its detector ``time_is`` claims."""
    found = detect_render(
        [_declares_linda_at_tavern(1, channel, text)],
        (3, 0),
        env(
            context_for=lambda _speaker: SHIP_CONTEXT,
            placement={who: TAVERN for who in (LINDA, *CREW)},
        ),
    )
    times = [
        str(c.proposition.literal.value)
        for c in found.claims
        if c.layer == "detector"
        and c.proposition is not None
        and c.proposition.predicate_id == TIME_IS
        and c.proposition.literal is not None
    ]
    return found.beats[0].flags, times


ASKED_OF = [
    # the run's requests (each said to the player's character)
    "Give Mirela a hand with the mainsheet, and keep an eye on the sky while you're at it.",
    "Juno, if you want something useful, go lend Tobin a hand below.",
    "Fetch the bread from the locker before Halvard eats the lot of it.",
    # the run's whole lines around them
    "Sure thing, Juno. Give Mirela a hand with the mainsheet, and keep an eye on the sky while "
    "you're at it.",
    "Stew again, Juno, and it's a good one. Fetch the bread from the locker before Halvard eats "
    "the lot of it, and mind you don't scald yourself on the pot.",
    # ADR-257's other request forms
    "Could you give Mirela a hand?",
    "Let me give Mirela a hand.",
    "I'll give Mirela a hand.",
    "Give Mirela and Tobin a hand.",
    "Hand Mirela the key, Juno, and keep an eye on Tobin.",
    "Give Mirela a hand and help Tobin with the casks.",
    "Halvard, give Tobin a hand.",
    'Linda says, "Give Mirela a hand."',
    # #1202: no relative clause after the request's object
    "Pass the salt to Mirela, please.",
    "Give the map to Tobin and Mirela.",
    "Give Mirela a hand so long as Halvard is drunk again.",
    # #1212 (ADR-272): a subordinate clause after a name is no zero relative; ADR-271 leaves a
    # possessive subject unread ("Mirela's sister" is the subject, not Mirela)
    "Bring the cup Mirela once she's back.",
    "Hand Tobin the bread Mirela's sister baked.",
    # #1228 (ADR-275): a determiner-less object with no clause, and a name right after the
    # indirect object (no noun between them, so no zero relative)
    "Fetch Tobin bread.",
    "Bring Tobin Mirela safely.",
    "Give Tobin Mirela back.",
    # #1236 item 4 (ADR-275): an object pronoun as the indirect object, a name right after it
    "Bring them Mirela safely.",
    # #1235 (ADR-278): a preposition right before the name keeps it the preposition's object
    "Fetch Tobin bread for Mirela.",
    "Fetch Tobin a cloak for Mirela quickly.",
    "Hand Tobin letters for Mirela.",
    "Fetch Tobin a cloak for Mirela too.",
    "Hand Tobin letters for Mirela first.",
]

NOT_ASKED_OF = [
    # statements naming a present person ("Mirela took the last of the bread." flags its
    # possession instead: Mirela is the subject of a hit that became no claim)
    "Mirela has the helm.",
    "Halvard says an hour.",
    "Ilse's already said she'll take it.",
    # a person the story knows who is not in the scene
    "Give Bert a hand with the mainsheet.",
    # a statement beside a request, in one sentence
    "Mirela took the bread, so give Tobin a hand.",
    "Give Mirela a hand, she's been at it all night.",
    "Give Mirela a hand and Halvard will steer.",
    "Give Mirela a hand because Halvard is busy.",
    "Hand the key to Mirela, who lost hers.",
    "Hand the key to Mirela who lost hers.",
    "Give Mirela a hand since Halvard left.",
    "Give Mirela the key that Halvard lost.",
    # #1202 (ADR-271): a relative clause with no relative word after the request's object
    "Give Mirela the ring Halvard stole.",
    "Hand Tobin the letter Mirela wrote to her lover.",
    "Fetch Tobin the knife Halvard used on the captain.",
    "Give Mirela a hand and we'll steer.",
    "Give Mirela a hand, and she'll steer.",
    # #1212 (ADR-272): a joined subject, or an adverb before the clause's verb
    "Hand Tobin the letter Mirela and Halvard wrote.",
    "Hand Tobin the letter Mirela or Halvard wrote.",
    "Fetch Tobin the knife Mirela and Halvard used on the captain.",
    "Bring Tobin the ale Mirela and Halvard ordered.",
    "Hand Tobin the letter Mirela once wrote.",
    # #1228 (ADR-275): a bare plural, a mass noun or a numeral opens the object with no
    # determiner, after a name, a joined pair of names or an object pronoun, or with none
    "Fetch Tobin bread Mirela baked.",
    "Hand Tobin letters Mirela wrote to her lover.",
    "Hand Tobin two letters Mirela wrote.",
    "Fetch me bread Mirela baked.",
    "Fetch bread Mirela baked.",
    "Give Halvard and Tobin bread Mirela baked.",
    # #1235 (ADR-278): the object's noun phrase runs over a prepositional phrase
    "Hand Tobin letters from home Mirela wrote.",
    "Hand Tobin the letters from home Mirela wrote.",
    "Bring Tobin a cup of tea Mirela brewed.",
    # the name before the request, or in a statement of the next sentence
    "If Halvard asks, hand him the key.",
    "Give Tobin a hand. Tobin's been at it all night.",
]


@pytest.mark.part("M4", "FR-VERIFY-13")
def test_u_22__a_present_name_in_a_request_is_no_reference() -> None:
    """ADR-260 (#1137): a present person named inside a request to the hearer in a ``say`` beat
    ("Give Mirela a hand", "go lend Tobin a hand", "Fetch the bread before Halvard eats the lot
    of it") is no reference to extract: the mention is counted as noise and raises no
    ``uncovered_mention``. A request is what ADR-257 reads as one, and the name must follow it in
    the same sentence, whose later clauses are the request's (a ``before``/``while``/``if``
    clause, a request joined to it, a name said to the hearer). A statement naming the person,
    an absent person, a statement beside the request in its sentence, a name before the request
    and a statement in the next sentence all still flag."""
    for text in ASKED_OF:
        assert _ship(text) == ((), []), text
    for text in NOT_ASKED_OF:
        assert UNCOVERED_MENTION in _ship(text)[0], text
    assert _ship("Mirela took the last of the bread.") == (("possession",), [])

    # Counted, as noise: the hit is still reported.
    found = detect_render(
        [_declares_linda_at_tavern(1, "say", ASKED_OF[0])],
        (3, 0),
        env(context_for=lambda _speaker: SHIP_CONTEXT),
    ).beats[0]
    assert found.hits["entity_mention"] == 1
    assert found.noise == 3  # "Give", "keep" (ADR-257) and Mirela

    # An unknown name is noise in speech whether or not it is asked for, as before.
    assert _ship("Give Oswin a hand with the mainsheet.") == ((), [])
    assert _ship("Oswin took the last of the bread.")[0] == ("possession",)

    # ADR-257's request read now allows a leading "if"/"when" clause before the imperative.
    assert _hands("Juno, if you want something useful, go lend Marcus a hand.") == (set(), set())
    assert _hands("If Marcus pays, hand him the key.") == (set(), set())
    flags, claims = _hands("If Marcus pays, he hands me the key.")
    assert flags or claims


ESTIMATES = [
    "We'll be there in an hour, give or take.",
    "We'll leave tomorrow, if the weather holds.",
    "We dock in two hours or so.",
    "I'd say we dock in two hours.",
    "We'll be there about noon.",
    "We can make the spring by noon.",
    "We'll reach the inn by dusk.",
]


@pytest.mark.part("M4", "FR-VERIFY-13")
def test_u_22__a_hedged_forecast_is_no_time_claim() -> None:
    """ADR-260 (#1137): in speech, a hedged estimate of future time is no claim. The run's
    estimates raise no time, possession or transfer flag: "give or take" is a hedge, not two
    verbs, and "so long as the wind holds" a condition like "if the wind holds". A time phrase
    the detector reads that is about the future ("in an hour", "tomorrow", or after "will",
    "we'll", "we can") and hedged ("give or take", "or so", "if the …", "I'd say", "about"), or
    a forecast by a time ("we'll make the spring by noon"), is counted as noise: it flags
    nothing and makes no ``time_is`` claim of the scene's place. A past or present time and an
    unhedged schedule are read as before, and so is narration. "Halvard reckons …" and "Halvard
    says …" are still claims about what Halvard said."""
    assert _ship("Halvard reckons another hour, if the wind holds and the tide stays kind.") == (
        (UNCOVERED_MENTION,),
        [],
    )
    assert _ship("Harbour? Halvard says an hour, give or take, so long as the wind holds.") == (
        (UNCOVERED_MENTION,),
        [],
    )
    assert _ship("The spring's a half-day up the ridge, so we won't run dry.") == ((), [])
    assert _ship("we can eat there and still make the spring by mid-afternoon.") == ((), [])

    for text in ESTIMATES:
        assert _ship(text) == ((), []), text

    # Complements: a past or present time is a checked time_is claim, an unhedged schedule or
    # forecast is read as before, and "three days since the storm" is no time hit, as before.
    assert _ship("We docked at noon.") == ((), ["noon"])
    assert _ship("It's about noon.") == ((), ["about noon"])
    assert _ship("The ship leaves at dawn.") == ((), ["dawn"])
    assert _ship("We'll be there in an hour.") == (("time",), [])
    assert _ship("We dock in two hours.") == (("time",), [])
    assert _ship("We'll leave tomorrow.") == (("time",), [])
    assert _ship("It's been three days since the storm.") == ((), [])
    assert "time" in _ship("They'll be there in an hour, give or take.", "narration")[0]
    assert _ship("They'll reach the inn by dusk.", "narration") == ((), ["dusk"])

    # "give or take" in speech is no handover; "give" and "take" elsewhere are read as before.
    assert _hands("Two hours, give or take.") == (set(), set())
    assert _hands("Give it here, or take it.") == (set(), set())
    assert _hands("Marcus gave the key, and I take the lantern.") != (set(), set())


# -- U-22 M5 (#172): hidden aliases and private thoughts -----------------------------------------

DANA = "01JD0000000000000000000007"
SECRET = "01JD0000000000000000000008"
SKIMMING = "Marcus has been skimming from the till all week, I just know it."
AFFAIR = Proposition(
    subject_id=MARCUS,
    predicate_id=vs.KNOCKED,
    object_id=DANA,
    valid_time=Interval.of(None, None),
)
"""A record hidden from Linda: only Marcus's own belief names Dana (S-EXTRACT-ADVERSARIAL (b))."""


@pytest.mark.part("M5", "FR-VERIFY-13")
async def test_u_22__m5() -> None:
    """Protected-content matching fires on the alias of a fact hidden from the speaker ("Dee",
    Dana's alias, which only Marcus's hidden record names) and on another character's private
    ``think`` phrase: Linda's thought that Marcus is skimming, repeated by Marcus (two 4-word
    shingles), and narrated as her inner state ("Linda secretly suspects …", the inner-state
    lexicon). The alias hit claims the hidden record and its permission is denied; each thought
    hit is a ``think_leak`` that is always repaired, whatever the safe disposition. Complement:
    Linda's own words are never matched against her own thought, a sentence sharing one
    shingle with it is no hit, and a narration with no inner-state cue is no leak. No model is
    called."""
    hidden = build_index([], [term("Dee", "belief", SECRET, AFFAIR)], max_terms=10)
    thought = PrivateRecord.of(LINDA, "memory:m1", "think", f"Linda thinks: {SKIMMING}")
    beats = [
        DetectBeat(1, "say", "Dee was with me last night.", LINDA),
        DetectBeat(2, "say", "Someone has been skimming from the till all week.", MARCUS),
        DetectBeat(
            3, "narration", "Linda secretly suspects Marcus is skimming from the till.", NARRATOR
        ),
        DetectBeat(4, "say", "Marcus has been skimming from the till all week.", LINDA),
        DetectBeat(5, "say", "Business at the till has been slow.", MARCUS),
        DetectBeat(6, "narration", "Linda counts the till again.", NARRATOR),
    ]
    found = detect_render(
        beats,
        (3, 0),
        env(protected_for=lambda speaker: hidden if speaker == LINDA else None, private=(thought,)),
    )
    by_beat: dict[int | None, list[DetectedClaim]] = {}
    for claim in found.claims:
        if claim.category in ("protected_content", "inner_state"):
            by_beat.setdefault(claim.beat, []).append(claim)
    assert sorted(k for k in by_beat if k is not None) == [1, 2, 3]
    (alias,) = by_beat[1]
    assert (alias.protected_ref, alias.proposition) == (SECRET, AFFAIR)
    assert not alias.think_leak
    (repeated,) = by_beat[2]
    assert (repeated.category, repeated.protected_ref) == ("protected_content", "think:memory:m1")
    assert repeated.think_leak
    assert beats[1].text[repeated.span[1] : repeated.span[2]] == (
        "has been skimming from the till all week"
    )
    (narrated,) = by_beat[3]
    assert (narrated.category, narrated.protected_ref) == ("inner_state", "think:memory:m1")

    surfacing = Verifier(
        RecordsSource([], vs.REGISTRY, entities=ENTITIES),
        VerifyConfig(level="extraction", safe_disposition="surface"),
        models=vs.stub_models(),
        budget=TurnBudget(),
    )
    checked = await verify_detected(
        surfacing, _outcome(found.with_claims([alias, repeated, narrated])), (3, 0)
    )
    results = [c.result for c in checked]
    assert all(r is not None and r.needs_repair for r in results)
    assert [r.repair_tag for r in results if r is not None] == [
        "unpermitted",
        "think_leak",
        "think_leak",
    ]
    assert not any(r.canonizes for r in results if r is not None and r.think_leak)


@pytest.mark.integration
@pytest.mark.part("M6", "FR-VERIFY-13")
async def test_u_22__hidden_states(engine: AsyncEngine, states_delivered: None) -> None:
    """#191: the protected-content index holds each hidden State's current value, paired with
    the State's name or an alias in one clause (#171's pairing), for every speaker holding no
    belief about it: Bobby (no belief), Cal (the player's character) and the narrator, not Ann,
    who believes it. Bobby stating the hidden trust score verbatim ("my regard for Cal stands
    at three") is detected (the hit claims the score's ``state_value``) and repaired (novel to
    him, its permission denied as protected content). Complements: "three" alone is no hit, a
    player-visible State's value (Cal's 500 gold) is not protected, and Ann's same line is no
    hit. No model is called."""
    w = await canon_support.world(engine)
    story = w.story_id
    bobby, ann, cal = (w.characters[n] for n in ("Bobby", "Ann", "Cal"))
    await ss.set_level(engine, story, "on")
    declared = StateDefinition.model_validate(
        {
            "name": "trust",
            "type": "number",
            "scope": "story",
            "initial_value": 3,
            "visibility": "hidden",
            "aliases": ("regard",),
        }
    )
    trust, _ = await ss.define_all(engine, story, declared, ss.gold())
    assert trust.id is not None
    await ss.change(engine, story, ss.set_to("gold", 500, scope_key=cal))
    score = sv.proposition(trust.id, trust.id, sv.number_literal(3))
    await parts.believe(engine, story, ann, score)

    async with engine.connect() as conn:
        index = await load_index(conn, story)
        built = {
            who: await load_protected_index(conn, story, who, index=index)
            for who in (bobby, ann, cal, NARRATOR)
        }
    for who, protects in ((bobby, True), (cal, True), (NARRATOR, True), (ann, False)):
        found = built[who]
        assert found is not None
        pairs = [p for p in found.pairs if p.ref_kind == "state"]
        assert bool(pairs) is protects, who
        for pair in pairs:
            assert (set(pair.left), pair.proposition) == ({"trust", "regard"}, score)
            assert {"3", "three"} <= set(pair.right)
        assert not found.match("You have 500 gold.")  # a player-visible value

    line = "My regard for Cal stands at three."
    beats = [
        DetectBeat(1, "say", line, bobby),
        DetectBeat(2, "say", "Three riders passed the gate.", bobby),
        DetectBeat(3, "say", line, ann),
    ]
    detection = detect_render(beats, (3, 0), env(protected_for=lambda who: built.get(who)))
    hits = [c for c in detection.claims if c.category == "protected_content"]
    assert [(h.beat, h.proposition) for h in hits] == [(1, score)]
    assert line[hits[0].span[1] : hits[0].span[2]] == "regard for Cal stands at three"
    checked = await verify_detected(verifier(), _outcome(detection.with_claims(hits)), (3, 0))
    (result,) = [c.result for c in checked]
    assert result is not None
    assert result.needs_repair
    assert result.repair_tag == "unpermitted"
    assert result.denied is not None
    assert result.denied.reason.value == "protected_content"
    assert result.permitted is None  # never a canon request


def _times(text: str) -> list[str]:
    detection = detect_seed(text, _orchard_env())
    return [
        str(c.proposition.literal.value)
        for c in detection.claims
        if c.proposition is not None
        and c.proposition.predicate_id == TIME_IS
        and c.proposition.literal is not None
    ]


@pytest.mark.part("M4", "FR-VERIFY-13")
@pytest.mark.parametrize(
    "text",
    [
        "Tom Harrow glances at the stopped watch: a quarter past three.",
        "The broken clock on the wall says 3:15.",
        "Tom Harrow's watch was slow; it read 3:15.",
    ],
)
async def test_u_22__unreliable_instrument_reading(text: str) -> None:
    """#643: what a stopped, broken or wrong instrument reads is texture, not the time: no
    ``time_is`` claim, so it can never contradict the story's time."""
    assert _times(text) == []


@pytest.mark.part("M4", "FR-VERIFY-13")
async def test_u_22__working_instrument_reading() -> None:
    """The complement of #643: a working watch's reading states the time."""
    assert _times("Tom Harrow checks his watch: a quarter past three.") != []


# -- FR-VERIFY-16 (#1160, ADR-255): scene objects lapse by importance ---------------------------

_LAPSE_TRAY = "01JD00000000000000000000T1"
_LAPSE_ADA = "01JD00000000000000000000A1"
_OWNS = CORE_BY_NAME["owns"].id
_POLISHES = vs.registry_of(
    extra=[Predicate(id="01JA0000000000000000000PXS", story_id=vs.STORY, name="polishes",
                     layer=Layer.AUTO, qualifiers=None)]
)  # fmt: skip


def _declared(obj: str, *, relation: str = "polishes", extracted: bool = False) -> Any:
    minted = Introductions()
    found = normalize(
        ClaimSketch(subject_text="Ada", relation_text=relation, object_text=obj,
                    declared=True, extracted=extracted),
        "narrator",
        3,
        registry=_POLISHES,
        context=ResolutionContext(EntityIndex([EntityEntry(_LAPSE_ADA, "person", "Ada")])),
        basis=TimeBasis(minute_zero=0),
        introduce=minted,
    )  # fmt: skip
    return found, minted


@pytest.mark.part("M12", "FR-VERIFY-16")
@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("a tray", "the tray"),
        ("an old tray", "the old tray"),
        ("a tray early", "the tray"),
        ("some ale", None),  # an amount stays open (FR-COMMIT-5)
        ("something", None),
        ("a few coins", None),  # a quantity
        ("a dozen eggs", None),
        ("a 50 gold toll", None),  # an amount (ADR-251)
        ("a coin", None),  # money (ADR-252)
        ("a chance", None),  # an idiom's head (ADR-249)
        ("a stranger", None),  # an open phrase
        ("an unknown man", None),
        # A trailing place or time phrase is dropped (#1160)
        ("a tray at the gala", "the tray"),
        ("the tray on the counter", "the tray"),
        ("a lantern by the door", "the lantern"),
        ("a tray during the feast", "the tray"),
        ("a tray on the innkeeper's table", "the tray"),
        ("a tray from the kitchen early", "the tray"),
        ("the inside pocket", "the inside pocket"),  # a preposition as the head's adjective
        # ...but never an "of" phrase, a clause, an empty or numeric phrase, or a head the
        # other rules refuse
        ("a piece of cake", None),
        ("a tray of ale", None),
        ("the tray she dropped at the gala", None),
        ("a tray at the gala that the innkeeper hosted", None),
        ("a tray at", None),
        ("a tray in 1920", None),
        ("a few coins on the table", None),
        ("a coin on the table", None),
        ("a chance at glory", None),
        ("a stranger at the door", None),
        ("the old silver serving tray on the counter", None),
        ("the blame for the spilled tray", None),
        ("the tray", "the tray"),  # ADR-251's definite object, unchanged
    ],
)
def test_u_22__a_declared_indefinite_object_mints(text: str, name: str | None) -> None:
    """ADR-255: a declared claim's indefinite object in an auto relation mints, named "the …";
    an amount, money, an idiom and an open phrase do not."""
    assert declared_object(text) == name
    found, minted = _declared(text)
    if name is None:
        assert isinstance(found, Unnormalizable), text
        assert minted.minted == {}
        return
    assert isinstance(found, Proposition), text
    (entry,) = minted.minted.values()
    assert (entry.kind, entry.canonical_name, found.object_id) == ("other", name, entry.id)


@pytest.mark.part("M12", "FR-VERIFY-16")
def test_u_22__an_indefinite_mints_only_from_the_renders_own_auto_claim() -> None:
    """The complements: an extraction claim and a core relation never mint an indefinite."""
    found, minted = _declared("a tray", extracted=True)
    assert isinstance(found, Unnormalizable)
    assert minted.minted == {}
    found, minted = _declared("a stranger", relation="knows")
    assert isinstance(found, Unnormalizable)
    assert minted.minted == {}
    found, minted = _declared("a tray", relation="knows")
    assert isinstance(found, Unnormalizable)
    assert minted.minted == {}


def _entry(name: str, kind: str = "item", **more: Any) -> EntityEntry:
    return EntityEntry(_LAPSE_TRAY, kind, name, minted=more.pop("minted", True), **more)


def _mention(**more: Any) -> Mention:
    fields: dict[str, Any] = {
        "id": "01JD00000000000000000000F1",
        "tx_from": datetime(2026, 1, 1, tzinfo=UTC),
        "names": (_LAPSE_TRAY,),
        "predicate_id": "01JA0000000000000000000PXS",
        "object_id": _LAPSE_TRAY,
        "narrative_turn": 3,
        "beat": 1,
        "scope": "objective",
        "author_locked": False,
        "provenance": "render",
    }
    fields.update(more)
    return Mention(**fields)


@pytest.mark.part("M12", "FR-VERIFY-16")
def test_u_22__what_never_lapses() -> None:
    """The importance rules: a description a turn minted may lapse; a name, a possessive, a
    character, a place or event, an author's object, and one in an ownership, protected,
    secret or author's fact never do."""
    tray = _entry("the tray")
    assert lapse.candidates(EntityIndex([tray])) == [tray]
    never = [
        _entry("the tray", minted=False),  # not minted: an author's or a scenario's
        _entry("Excalibur"),  # a name
        _entry("the Silver Chalice"),
        _entry("Ada's ring"),  # owned by name
        _entry("Ada\u2019s ring"),
        _entry("the innkeeper's ring"),  # owned, though a description
        _entry("the twins' cart"),
        _entry("the tray", kind="place"),
        _entry("the tray", kind="event"),
        _entry("the tray", kind="person"),
        _entry("the tray", character_id=_LAPSE_ADA),
        _entry("the tray", aliases=(("the old tray", "scenario_entity"),)),
    ]
    for entry in never:
        assert lapse.candidates(EntityIndex([entry])) == [], entry
    assert lapse.candidates(EntityIndex([_entry("her glass")])) != []  # no owner named
    assert lapse.candidates(EntityIndex([_entry("the tray", aliases=(("tray", "detected"),))]))
    assert lapse.candidates(EntityIndex([_entry("the tray", kind="other")]))

    assert not lapse.important([_mention()], _OWNS)
    assert not lapse.important([], _OWNS)
    for fact in (
        _mention(predicate_id=_OWNS),  # Ada owns it
        _mention(scope="characters"),  # a secret
        _mention(scope="engine"),
        _mention(author_locked=True),  # protected
        _mention(provenance="author"),  # an author's fact (a directive, an edit)
        _mention(provenance="seed"),
    ):
        assert lapse.important([_mention(), fact], _OWNS), fact
    assert not lapse.important([_mention(scope="public"), _mention(provenance="player")], _OWNS)


@pytest.mark.part("M12", "FR-VERIFY-16")
def test_u_22__the_restatement_scan_starts_inside_the_window() -> None:
    """#1160: the restatements read starts at the first turn still inside the window (a turn
    before it cannot keep an object), found by binary search on the clock."""

    class Ten:  # the stand-in clock: ten story minutes a turn
        def at(self, position: tuple[int, int]) -> int:
            return position[0] * 10

    clock = cast(Any, Ten())
    assert lapse.window_start(clock, 200, 60, 20) == 15  # turns 15..19 start < 60 min before
    assert lapse.window_start(clock, 200, 5, 20) == 20  # none inside: nothing to scan
    assert lapse.window_start(clock, 200, 10_000, 20) == 0  # all inside
    assert lapse.window_start(clock, 0, 60, 0) == 0


@pytest.mark.part("M12", "FR-VERIFY-16")
def test_u_22__the_lapse_window_and_scene() -> None:
    """The window is ``object_lapse_minutes`` or more story minutes since the last mention; a
    clock that runs back passes nothing; the scene ended when both places are known and
    differ; the last mention is the latest (turn, beat) of a fact or a restating turn, none when
    no fact names it."""
    assert not lapse.window_passed(600, 659, 60)
    assert lapse.window_passed(600, 660, 60)
    assert lapse.window_passed(600, 661, 60)
    assert not lapse.window_passed(600, 500, 60)
    assert lapse.window_passed(0, 10, 10)
    assert not lapse.window_passed(0, 10, 11)

    assert lapse.scene_ended("kitchen", "yard")
    assert not lapse.scene_ended("kitchen", "kitchen")
    assert not lapse.scene_ended(None, "yard")
    assert not lapse.scene_ended("kitchen", None)

    assert lapse.last_mention([]) is None
    found = [
        _mention(narrative_turn=3, beat=4),
        _mention(narrative_turn=5, beat=1),
        _mention(narrative_turn=5, beat=2),
        _mention(narrative_turn=None, beat=None),
    ]
    assert lapse.last_mention(found) == (5, 2)
    assert lapse.last_mention([_mention(narrative_turn=None, beat=None)]) == (0, 0)
    # A later turn that restated canon about it is a mention too (read as its first beat); with
    # no current fact naming it, a restatement does not keep it.
    assert lapse.last_mention(found, 7) == (7, 0)
    assert lapse.last_mention(found, 4) == (5, 2)
    assert lapse.last_mention(found, 5) == (5, 2)
    assert lapse.last_mention([], 7) is None


@pytest.mark.part("M12", "FR-VERIFY-16")
def test_u_22__a_lapsed_object_leaves_the_index() -> None:
    """``lapse.without``: the lapsed entry no longer resolves, every other one does; with
    nothing lapsed the index is the same object."""
    tray = _entry("the tray")
    ada = EntityEntry(_LAPSE_ADA, "person", "Ada")
    index = EntityIndex([tray, ada])
    assert lapse.without(index, ()) is index
    kept = lapse.without(index, {_LAPSE_TRAY})
    assert kept.get(_LAPSE_TRAY) is None
    assert kept.get(_LAPSE_ADA) == ada
    assert resolve_reference("the tray", "narrator", ResolutionContext(kept)).entity_id is None
    found = resolve_reference("the tray", "narrator", ResolutionContext(index))
    assert found.entity_id == _LAPSE_TRAY


# -- #1178 (ADR-263): a name without its determiner, and what a speaker cannot know -------------


@pytest.mark.part("M12", "FR-VERIFY-13")
def test_u_22__m12_a_name_without_its_determiner() -> None:
    """#1178 (ADR-263): a protected name that starts with a determiner also protects the rest of
    it, so "a spare key", "his spare key" and a bare "spare key" are hits for the hidden "the
    spare key", whole-word and folded. Complements: an unrelated "key", "a spare" and "spare
    time" are no hits; a one-word rest on the common-word list ("the key") is not protected
    alone, one that is not ("the locket") is; a name with no determiner is itself only."""
    assert name_forms("the spare key") == ["the spare key", "spare key"]
    assert name_forms("The Spare Key") == ["The Spare Key", "Spare Key"]
    assert name_forms("their spare key") == ["their spare key", "spare key"]
    assert name_forms("the key") == ["the key"]
    assert name_forms("the stranger") == ["the stranger"]
    assert name_forms("the locket") == ["the locket", "locket"]
    assert name_forms("Bobby") == ["Bobby"]
    assert name_forms("spare key") == ["spare key"]
    built = build_index(
        [], [term(n, "fact", "f-key", None) for n in name_forms("the spare key")], max_terms=10
    )
    for text in ("Is it a spare key?", "His SPARE KEY, then.", "spare key", "the spare key"):
        assert [t.ref_id for _, _, t in built.match(text)] == ["f-key"], text
    for text in ("A key, maybe.", "the key", "Have you a spare?", "In my spare time.", "keys"):
        assert built.match(text) == [], text


@pytest.mark.integration
@pytest.mark.part("M12", "FR-VERIFY-13")
async def test_u_22__m12_what_a_speaker_cannot_know(engine: AsyncEngine) -> None:
    """#1178 (ADR-263): Marcus holds "the spare key", a fact only he may read. Linda's protected
    index protects "spare key" (its determiner-free form) and holds the key's entity as
    ``unknowable``. Her ``say`` claim that the spare key is in the tavern, whose words match no
    protected term ("The thing's in the tavern."), is denied ``protected_content`` and
    repaired: an argument she cannot know denies it whatever the wording.

    Complements: Marcus, its holder, says the same and is permitted (it is his own
    possession, known to him); a lantern placed in the tavern by a fact Linda may read, though
    a hidden fact also names it, is known to her and her claim about it is permitted; an entity
    placed in the scene is left out of what she cannot know (``unknowable_for``); the narrator
    is never bounded this way. No model is called."""
    t = await ds.tavern_story(engine, mode="gated")
    located_at = CORE_BY_NAME["located_at"].id
    owns = CORE_BY_NAME["owns"].id
    async with engine.begin() as conn:
        spare = await store.add_entity(conn, t.story_id, "item", "the spare key")
        lantern = await store.add_entity(conn, t.story_id, "item", "the lantern")
    only_marcus = Visibility(scope="characters", characters=(t.marcus,))
    for proposition, visibility in (
        (Proposition(subject_id=t.marcus, predicate_id=ds.HOLDS, object_id=spare,
                     valid_time=Interval.of(0, None)), only_marcus),
        (Proposition(subject_id=lantern, predicate_id=located_at, object_id=t.tavern,
                     valid_time=Interval.of(0, None)), None),
        (Proposition(subject_id=t.marcus, predicate_id=owns, object_id=lantern,
                     valid_time=Interval.of(0, None)), only_marcus),
    ):  # fmt: skip
        options: dict[str, Any] = {} if visibility is None else {"visibility": visibility}
        await canon_support.commit(engine, t.story_id, proposition, **options)
    async with engine.connect() as conn:
        index = await load_index(conn, t.story_id)
        linda = await load_protected_index(conn, t.story_id, t.linda, index=index)
        marcus = await load_protected_index(conn, t.story_id, t.marcus, index=index)
    assert linda is not None
    assert marcus is not None
    assert {"the spare key", "spare key"} <= {term.folded for term in linda.terms}
    assert spare in linda.unknowable
    assert lantern not in linda.unknowable  # a fact she may read places it
    assert spare not in marcus.unknowable

    def placed(subject: str, speaker: str, text: str, n: int) -> DetectBeat:
        claim = Proposition(
            subject_id=subject, predicate_id=located_at, object_id=t.tavern,
            valid_time=Interval.of(0, None),
        )  # fmt: skip
        return DetectBeat(n, "say", text, speaker, (DeclaredClaim(f"d{n}", proposition=claim),))

    beats = [
        placed(spare, t.linda, "The thing's in the tavern.", 1),
        placed(spare, t.marcus, "The thing's in the tavern.", 2),
        placed(lantern, t.linda, "It's in the tavern.", 3),
    ]
    found = await ds.detect_turn(engine, t.story_id, vs.stub_models(), beats)
    declared = {x.claim.beat: x for x in found.checked if x.claim.layer == "declared"}
    outsider = declared[1].result
    assert outsider is not None
    assert outsider.denied is not None
    assert outsider.denied.reason is Reason.PROTECTED_CONTENT
    assert outsider.needs_repair
    for beat in (2, 3):
        result = declared[beat].result
        assert result is not None, beat
        assert result.denied is None, beat
        assert not result.needs_repair, beat

    async with engine.connect() as conn:
        env = await extraction.load_env(
            conn, t.story_id, StructuredReadSet(), position=(2, 0), speakers=[t.linda]
        )
    of = extraction.unknowable_for(env)
    claim = declared[1].claim
    assert spare in of(claim)
    assert spare not in extraction.unknowable_for(replace(env, placement={spare: t.tavern}))(claim)
    assert of(replace(claim, speaker=NARRATOR)) == frozenset()
    assert of(replace(claim, channel="think")) == frozenset()


_KEY, _LINDA, _BOBBY, _HALL, _RING = (f"01JD00000000000000001178{n}0" for n in "KMBHR")


@pytest.mark.part("M12", "FR-VERIFY-13")
def test_u_22__m12_an_unknowable_argument_denies() -> None:
    """#1178 (ADR-263): ``permission`` denies a claim one of whose arguments (subject, object,
    object set, an entity qualifier) is in ``PermissionFacts.unknowable`` as
    ``protected_content``, after every stronger reason: another character's secret still wins,
    a thunk's resolution is still exempt. Complements: the same claim with nothing unknowable
    is permitted, and an unknowable entity the claim does not name changes nothing."""
    speaker = Asserter("character", "c-linda")
    item = EntityInfo(_KEY, "item")
    linda = EntityInfo(_LINDA, "person", "c-linda")
    bobby = EntityInfo(_BOBBY, "person", "c-bobby")
    entities = {e.id: e for e in (item, linda, bobby)}
    predicate = CORE_BY_NAME["located_at"]
    base = PermissionFacts(entities=entities, predicate=predicate)

    def decided(claim: Proposition, facts: PermissionFacts) -> Any:
        return permission(claim, speaker, owner_of(claim, facts), facts)

    about_key = Proposition(
        subject_id=_KEY, predicate_id=predicate.id, object_id=_HALL,
        valid_time=Interval.of(0, None),
    )  # fmt: skip
    in_set = about_key.model_copy(
        update={"subject_id": _LINDA, "object_id": None, "object_set": (_KEY,)}
    )
    qualified = about_key.model_copy(update={"subject_id": _LINDA, "qualifiers": {"with": _KEY}})
    hidden = replace(base, unknowable=frozenset({_KEY}))
    for claim in (about_key, in_set, qualified):
        assert decided(claim, base) == Permitted(
            Basis.OWN if claim.subject_id == _LINDA else Basis.TEXTURE
        )
        found = decided(claim, hidden)
        assert isinstance(found, Denied), claim
        assert found.reason is Reason.PROTECTED_CONTENT, claim
    elsewhere = replace(base, unknowable=frozenset({_RING}))
    assert isinstance(decided(about_key, elsewhere), Permitted)
    secret = about_key.model_copy(update={"qualifiers": {"with": _BOBBY}})
    found = decided(secret, hidden)
    assert isinstance(found, Denied)
    assert found.reason is Reason.OTHER_CHARACTER_SECRET
    assert decided(about_key, replace(hidden, resolves="t-1")) == Permitted(Basis.RESOLUTION)


# -- #1181 (ADR-263): a repair constraint never names what its speaker cannot know -------------

_SPARE_NAMES = {_KEY: "the spare key", _LINDA: "Linda", _BOBBY: "Bobby"}
_SPARE_ALIASES = ("the spare key", "spare key", "George's key")


def _denied_claim(
    subject: str, obj: str, reason: Reason, unknowable: frozenset[str], *, intent: str = "sincere"
) -> CheckedClaim:
    proposition = Proposition(
        subject_id=subject, predicate_id=CORE_BY_NAME["located_at"].id, object_id=obj,
        valid_time=Interval.of(0, None),
    )  # fmt: skip
    decision = speech_acts.classify(
        speech_acts.Inputs(intent=intent, canon=VerdictKind.NOVEL, belief=VerdictKind.NOVEL)
    )
    speech = SpeechAct(
        speaker=_LINDA, position=NarrativePosition(turn=2), declared=intent,
        belief=Verdict(VerdictKind.NOVEL), decision=decision,
    )  # fmt: skip
    return CheckedClaim(
        claim=DetectedClaim(
            span=(2, 0, 10), layer="declared", category="declared", channel="say",
            speaker=_LINDA, proposition=proposition,
        ),
        result=VerifyResult(
            claim=proposition, verdict=Verdict(VerdictKind.NOVEL), kind=VerdictKind.NOVEL,
            asserter=Asserter("character", _LINDA), permission=Denied(reason), speech=speech,
            unknowable=unknowable,
        ),
    )  # fmt: skip


async def _constraint_text(checked: CheckedClaim) -> str:
    ladder = object.__new__(RepairLadder)
    ladder.cast_names = {_LINDA: "Linda", _BOBBY: "Bobby"}
    made = await ladder._constraint(checked, cast(Any, None), _SPARE_NAMES, "Linda")
    assert made.kind == "do_not_assert"
    return made.text


@pytest.mark.part("M12", "FR-VERIFY-13")
async def test_u_22__m12_an_unknowable_subject_is_not_named() -> None:
    """#1181 (ADR-263): an ``unpermitted`` constraint whose subject is an entity the speaker
    cannot know (``VerifyResult.unknowable``) names neither its canonical name nor any alias:
    it says ``UNKNOWABLE_SUBJECT``, and E-06's matcher still reads it as an unpermitted
    protected-content constraint. So does one whose speaker's own action is toward such an
    entity (#1060's renaming). Complement: the same denial with nothing unknowable names its
    subject as before ("the spare key"), and so does an unknowable set the claim's subject is
    not in."""
    hidden = frozenset({_KEY})
    text = await _constraint_text(_denied_claim(_KEY, _HALL, Reason.PROTECTED_CONTENT, hidden))
    assert text == (
        f"Do not introduce facts about {UNKNOWABLE_SUBJECT}: it is not this speaker's to tell "
        "(protected content)."
    )
    for alias in _SPARE_ALIASES:
        assert alias.casefold() not in text.casefold(), alias
    assert constraint_class("do_not_assert", text) == "do_not_assert:unpermitted(protected_content)"
    toward = await _constraint_text(
        _denied_claim(_LINDA, _KEY, Reason.OTHER_CHARACTER_SECRET, hidden)
    )
    assert toward.startswith(f"Do not introduce facts about {UNKNOWABLE_SUBJECT}:"), toward
    assert "spare key" not in toward

    known = await _constraint_text(
        _denied_claim(_KEY, _HALL, Reason.PROTECTED_CONTENT, frozenset())
    )
    assert known.startswith("Do not introduce facts about the spare key:"), known
    other = await _constraint_text(
        _denied_claim(_KEY, _HALL, Reason.PROTECTED_CONTENT, frozenset({_RING}))
    )
    assert other.startswith("Do not introduce facts about the spare key:"), other


@pytest.mark.part("M12", "FR-VERIFY-13")
@pytest.mark.parametrize("channel", ["do", "say"])
async def test_u_22__m12_a_hidden_conflict_names_no_unknowable_entity(
    engine: AsyncEngine, channel: str
) -> None:
    """#1198 (ADR-263): Linda cannot know the spare key (only Marcus sees that it is in the
    cellar). A ``do`` claim that the key is not in the cellar takes #169's ``hidden_conflict``
    path, where no permission is decided; it still carries the speaker's unknowable set, and its
    repair constraint names neither the key nor its alias. A ``say`` claim takes the
    protected-content path; its constraint is masked too. Complement: the same ``do`` claim
    about a key Linda can see names it as before."""
    t = await ds.tavern_story(engine, mode="gated")
    located_at = CORE_BY_NAME["located_at"].id
    async with engine.begin() as conn:
        spare = await store.add_entity(conn, t.story_id, "item", "the spare key")
        cellar = await store.add_entity(conn, t.story_id, "place", "the cellar")
    await canon_support.commit(
        engine, t.story_id,
        Proposition(subject_id=spare, predicate_id=located_at, object_id=cellar,
                    valid_time=Interval.of(0, None)),
        visibility=Visibility(scope="characters", characters=(t.marcus,)),
    )  # fmt: skip
    claim = Proposition(
        subject_id=spare, predicate_id=located_at, object_id=cellar,
        polarity=Polarity.NEGATED, valid_time=Interval.of(0, None),
    )  # fmt: skip

    async def constraint(story: str, speaker: str) -> tuple[VerifyResult, str]:
        beat = DetectBeat(1, channel, "Linda sets the thing down here.", speaker,
                          (DeclaredClaim("d1", proposition=claim),))  # fmt: skip
        found = await ds.detect_turn(engine, story, vs.stub_models(), [beat])
        (checked,) = [x for x in found.checked if x.claim.layer == "declared"]
        assert checked.result is not None
        assert checked.result.needs_repair
        async with engine.connect() as conn:
            index = await load_index(conn, story)
        names = {e.id: e.canonical_name for e in index.entries.values()}
        ladder = object.__new__(RepairLadder)
        ladder.cast_names = {t.linda: "Linda", t.marcus: "Marcus"}
        made = await ladder._constraint(checked, cast(Any, vs.registry_of()), names, "Linda")
        return checked.result, made.text

    result, text = await constraint(t.story_id, t.linda)
    assert result.unknowable >= {spare}
    if channel == "do":
        assert result.hidden_conflict
        assert constraint_class("do_not_assert", text) == "do_not_assert:hidden"
        # #1213 item 3: the hidden branch's own wording, not the masked rendering of the claim
        # ("Do not settle that <UNKNOWABLE_SUBJECT> is not located at the cellar").
        assert text == (
            f"Do not settle anything about {UNKNOWABLE_SUBJECT}: this speaker does not know it; "
            "leave it open."
        ), text
    assert UNKNOWABLE_SUBJECT in text, text
    assert "spare key" not in text.casefold(), text

    seen = await ds.tavern_story(engine, mode="gated")
    async with engine.begin() as conn:
        key = await store.add_entity(conn, seen.story_id, "item", "the spare key")
        vault = await store.add_entity(conn, seen.story_id, "place", "the cellar")
    await canon_support.commit(
        engine, seen.story_id,
        Proposition(subject_id=key, predicate_id=located_at, object_id=vault,
                    valid_time=Interval.of(0, None)),
    )  # fmt: skip
    claim = claim.model_copy(update={"subject_id": key, "object_id": vault})
    result, text = await constraint(seen.story_id, seen.linda)
    assert not result.unknowable
    assert "the spare key" in text, text


@pytest.mark.part("M12", "FR-VERIFY-13")
@pytest.mark.parametrize("channel", ["do", "say"])
async def test_u_22__m12_a_contradiction_names_no_unknowable_entity(
    engine: AsyncEngine, channel: str
) -> None:
    """#1208 (#1198, ADR-263, NFR-PRIV-4): "the hooded smuggler" is named only by a fact Marcus
    alone may read, so Linda cannot know it. Her claim that the smuggler holds the key
    contradicts the public fact that Marcus holds it: a ``contradicted`` verdict, where no
    permission is decided. It still carries her unknowable set, and its repair constraint names
    neither the smuggler nor any form of its name, on a ``do`` and on a ``say``. Complement: the
    same claim about a smuggler a public fact names is named as before."""

    async def constraint(story: Any, *, hidden: bool) -> tuple[VerifyResult, str]:
        async with engine.begin() as conn:
            smuggler = await store.add_entity(conn, story.story_id, "person", "the hooded smuggler")
        options: dict[str, Any] = (
            {"visibility": Visibility(scope="characters", characters=(story.marcus,))}
            if hidden
            else {}
        )
        await canon_support.commit(
            engine, story.story_id,
            Proposition(subject_id=smuggler, predicate_id=CORE_BY_NAME["located_at"].id,
                        object_id=story.tavern, valid_time=Interval.of(0, None)),
            **options,
        )  # fmt: skip
        claim = Proposition(
            subject_id=smuggler, predicate_id=ds.HOLDS, object_id=story.key,
            valid_time=Interval.of(0, None),
        )  # fmt: skip
        beat = DetectBeat(1, channel, "The smuggler's got it, I'd wager.", story.linda,
                          (DeclaredClaim("d1", proposition=claim),))  # fmt: skip
        found = await ds.detect_turn(engine, story.story_id, vs.stub_models(), [beat])
        (checked,) = [x for x in found.checked if x.claim.layer == "declared"]
        assert checked.result is not None
        assert checked.result.kind is VerdictKind.CONTRADICTED, checked.result.kind
        assert checked.result.denied is None  # no permission was decided
        assert checked.result.needs_repair
        async with engine.connect() as conn:
            index = await load_index(conn, story.story_id)
        names = {e.id: e.canonical_name for e in index.entries.values()}
        ladder = object.__new__(RepairLadder)
        ladder.cast_names = {story.linda: "Linda", story.marcus: "Marcus"}
        made = await ladder._constraint(checked, cast(Any, vs.registry_of()), names, "Linda")
        if hidden:
            assert smuggler in checked.result.unknowable
        else:
            assert smuggler not in checked.result.unknowable
        return checked.result, made.text

    _, text = await constraint(await ds.tavern_story(engine, mode="gated"), hidden=True)
    assert UNKNOWABLE_SUBJECT in text, text
    assert "smuggler" not in text.casefold(), text

    _, text = await constraint(await ds.tavern_story(engine, mode="gated"), hidden=False)
    assert "the hooded smuggler" in text, text


@pytest.mark.part("M12", "FR-VERIFY-13")
def test_u_22__m12_a_joke_about_the_unknowable_stands() -> None:
    """#1178 (ADR-263; the owner's decision of 2026-12-08, "Let jokes stand"): a joking claim
    about an entity its speaker cannot know is denied as protected content but stands (#166):
    it is not repaired. Complement: the same claim said sincerely is repaired."""
    hidden = frozenset({_KEY})
    joke = _denied_claim(_KEY, _HALL, Reason.PROTECTED_CONTENT, hidden, intent="joking").result
    assert joke is not None
    assert joke.denied is not None
    assert joke.denied.reason is Reason.PROTECTED_CONTENT
    assert joke.stands
    assert not joke.needs_repair
    sincere = _denied_claim(_KEY, _HALL, Reason.PROTECTED_CONTENT, hidden).result
    assert sincere is not None
    assert not sincere.stands
    assert sincere.needs_repair
