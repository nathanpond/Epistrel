"""#1112 (ADR-236; FR-RESP-1, FR-MULTI-11, FR-RESP-13): progressive delivery's rules, pure.

- ``test_the_delivery_setting``: ``delivery`` is a prospective story setting (``whole`` by
  default) applied at genesis like ``directive_support``; ``progressive`` with a
  ``simultaneous`` interaction mode is refused (the story's own, a scenario value kept
  ``inactive``, a scenario's defaults), and the complement: ``whole`` with ``simultaneous``,
  and ``progressive`` with ``sequential``, are accepted.
- ``test_a_settled_beat_is_a_fixed_overlay``: a follow-up narrator beat that would turn the
  first primary's ``do`` into an attempt (the author rule) is itself the one reconciled away
  under ``progressive`` (``fixed``), and still overrides under ``whole``; a later primary's
  ``do`` loses to a settled one either way; two settled beats, or the input and a settled beat,
  are never paired again.
- ``test_the_audience_filter_is_forward_only``: a later beat's declared wall does not hide an
  earlier part's knock (heard through the open door) under ``progressive``; under ``whole`` it
  does (complement).
- ``test_the_message_is_the_assembly_of_its_parts``: each part's deterministic assembly,
  joined, is the turn's assembly.
- ``test_progressive_is_never_simultaneous``: a simultaneous turn of a progressive story runs
  ``whole``; a ``whole`` story never runs progressive.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from epistrel.core.catalog.scenario_models import StorySettingsDefaults
from epistrel.core.epistemic import audience as audience_rules
from epistrel.core.epistemic import perception
from epistrel.core.genesis.settings_map import SETTING_CAPABILITIES
from epistrel.core.propositions import registry
from epistrel.core.propositions.model import Interval, Polarity, Proposition
from epistrel.core.propositions.vocabulary import ADJACENT_TO, HOLDS, LOCATED_AT
from epistrel.core.settings_schema import ConfigClass, StorySettings, setting_class
from epistrel.core.turns.assembly import AssemblyBeat, deterministic_assembly
from epistrel.orchestrator.structured import progressive
from epistrel.orchestrator.structured.reconcile import Commitment, reconcile_turn

BOBBY, JENNI = "01JE00000000000000000000B0", "01JE00000000000000000000J0"
KEY, STUDY, HALL = (
    "01JE00000000000000000000K0",
    "01JE00000000000000000000S0",
    "01JE00000000000000000000H0",
)


def _p(subject: str, predicate: str, obj: str, **qualifiers: str) -> Proposition:
    return Proposition(
        subject_id=subject,
        predicate_id=predicate,
        object_id=obj,
        qualifiers=qualifiers,
        valid_time=Interval.of(None, None),
        polarity=Polarity.AFFIRMED,
    )


def _c(
    beat: int, kind: str, who: str | None, p: Proposition, *, author: bool = False, render: int = 0
) -> Commitment:
    return Commitment(beat, kind, who, author, render, p, f"c{beat}")


# -- the setting ---------------------------------------------------------------------------------


def test_the_delivery_setting() -> None:
    assert StorySettings().delivery == "whole"
    assert StorySettings(delivery="progressive").delivery == "progressive"
    assert setting_class(StorySettings, "delivery") == ConfigClass.prospective
    assert SETTING_CAPABILITIES["delivery"] is None  # applied at genesis, like directive_support
    assert StorySettingsDefaults().delivery is None
    with pytest.raises(ValidationError):
        StorySettings.model_validate({"delivery": "streaming"})
    refused = [
        {"delivery": "progressive", "interaction_mode": "simultaneous"},
        {
            "delivery": "progressive",
            "inactive": {
                "interaction_mode": {"value": "simultaneous", "capability": "multi_character"}
            },
        },
    ]
    for document in refused:
        with pytest.raises(ValidationError) as caught:
            StorySettings.model_validate(document)
        assert caught.value.errors()[0]["type"] == "delivery_mode_conflict"
    with pytest.raises(ValidationError) as caught:
        StorySettingsDefaults.model_validate(
            {"delivery": "progressive", "interaction_mode": "simultaneous"}
        )
    assert caught.value.errors()[0]["type"] == "delivery_mode_conflict"
    # Complement: each alone, or progressive with sequential, is accepted.
    for document in (
        {"delivery": "whole", "interaction_mode": "simultaneous"},
        {"delivery": "progressive", "interaction_mode": "sequential"},
        {"delivery": "progressive"},
    ):
        StorySettings.model_validate(document)
        StorySettingsDefaults.model_validate(document)


def test_progressive_is_never_simultaneous() -> None:
    story = StorySettings(delivery="progressive")
    assert progressive.is_progressive(story, simultaneous=False)
    assert not progressive.is_progressive(story, simultaneous=True)
    assert not progressive.is_progressive(StorySettings(), simultaneous=False)
    assert progressive.refuses_simultaneous(story)
    assert not progressive.refuses_simultaneous(StorySettings())


# -- the fixed overlay ---------------------------------------------------------------------------


def test_a_settled_beat_is_a_fixed_overlay() -> None:
    reg = registry.core_registry()
    pocketed = _c(2, "do", "bobby", _p(BOBBY, HOLDS, KEY))
    narrated = _c(5, "narration", None, _p(KEY, LOCATED_AT, HALL), author=True)
    # Whole: the follow-up narrator is the author and overrides the primary's do.
    whole = reconcile_turn([pocketed, narrated], registry=reg)
    (pair,) = whole.pairs
    assert (pair.winner_beat, pair.loser_beat, pair.rule, pair.action) == (
        5,
        2,
        "author",
        "attempt",
    )
    assert whole.attempts == (2,)
    # Progressive: beat 2 settled, so the narrator's later beat is the one reconciled away.
    fixed = reconcile_turn([pocketed, narrated], registry=reg, fixed={2})
    (pair,) = fixed.pairs
    assert (pair.winner_beat, pair.loser_beat, pair.rule, pair.action) == (
        2,
        5,
        "earlier_beat",
        "canon_dropped",
    )
    assert fixed.attempts == ()
    assert fixed.dropped_requests == frozenset({(5, "c5")})

    # A later primary's do loses to a settled one (an attempt), whichever mode.
    locked = _c(4, "do", "jenni", _p(JENNI, HOLDS, KEY), render=1)
    for found in (
        reconcile_turn([pocketed, locked], registry=reg),
        reconcile_turn([pocketed, locked], registry=reg, fixed={2}),
    ):
        (pair,) = found.pairs
        assert (pair.winner_beat, pair.loser_beat, pair.action) == (2, 4, "attempt")

    # Two settled beats were reconciled when the later settled: never again.
    assert reconcile_turn([pocketed, locked], registry=reg, fixed={2, 4}).pairs == ()
    # The player's input and a settled beat: never paired again either.
    said = _c(1, "input", None, _p(KEY, LOCATED_AT, STUDY), author=True)
    assert reconcile_turn([said, pocketed], registry=reg, fixed={2}).pairs == ()
    (pair,) = reconcile_turn([said, pocketed], registry=reg).pairs
    assert (pair.winner_beat, pair.rule) == (1, "author")


# -- the forward-only audience filter ------------------------------------------------------------


def test_the_audience_filter_is_forward_only() -> None:
    """Cal is in the hall, Bobby in the study next door (an open door). Bobby's knock (beat 2,
    the first part) reaches Cal as a sound; a later narration (beat 3) declares a wall between
    the rooms. Forward-only, the wall never re-filters the knock; filtered whole, it hides it."""
    scene = perception.SceneState(
        location=HALL,
        placements={"cal": HALL, "bobby": STUDY},
        characters=frozenset({"cal", "bobby"}),
        places=frozenset({STUDY, HALL}),
        adjacency={perception.pair(STUDY, HALL): "door_open"},
    )
    knock = audience_rules.AudienceBeat(
        kind="do",
        beat=2,
        character_id="bobby",
        text="Bobby knocks on the desk.",
        qualifiers=perception.Qualifiers(),
    )
    wall = audience_rules.AudienceBeat(
        kind="narration",
        beat=3,
        character_id=None,
        text="A wall stands between the rooms.",
        qualifiers=perception.Qualifiers(),
    )
    declared = {3: [_p(STUDY, ADJACENT_TO, HALL, barrier="wall")]}
    names = {"bobby": "Bobby"}
    forward = progressive.forward_filter(
        [knock, wall],
        "character:cal",
        scene=scene,
        declared=declared,
        bounds=[2],
        level=perception.FULL,
        names=names,
    )
    assert [(s.beat.beat, s.fidelity) for s in forward.seen] == [(2, "envelope"), (3, "content")]
    assert forward.audience_filter == "full"
    # Complement: filtered as one whole turn, the later wall hides the earlier knock.
    whole = audience_rules.filter_for_viewpoint(
        [knock, wall],
        "character:cal",
        scene=perception.with_declared(scene, declared[3]),
        level=perception.FULL,
        names=names,
    )
    assert [s.beat.beat for s in whole.seen] == [3]
    assert [b.beat for b in whole.withheld] == [2]
    # No bounds: the forward filter is the whole filter.
    same = progressive.forward_filter(
        [knock, wall],
        "character:cal",
        scene=scene,
        declared=declared,
        bounds=[],
        level=perception.FULL,
        names=names,
    )
    assert same == whole


# -- the message -------------------------------------------------------------------------------


def test_the_message_is_the_assembly_of_its_parts() -> None:
    shown = [
        AssemblyBeat("narration", "The study is quiet.", None, 2),
        AssemblyBeat("say", "Who took the key?", "bobby", 3),
        AssemblyBeat("do", "Jenni shrugs.", "jenni", 4),
        AssemblyBeat("say", "  ", "jenni", 5),
        AssemblyBeat("narration", "Rain starts.", None, 6),
    ]
    names = {"bobby": "Bobby", "jenni": "Jenni"}
    parts = [
        progressive.Part(0, "bobby", tuple(shown[:2])),
        progressive.Part(1, "jenni", tuple(shown[2:4])),
    ]
    bounds = progressive.boundaries(parts)
    assert bounds == [3, 5]
    found = progressive.message_parts(shown, bounds, names, "character:cal")
    assert found == [
        'The study is quiet.\n\nBobby: "Who took the key?"',
        "*Jenni shrugs.*",
        "Rain starts.",
    ]
    assert progressive.assembled(found) == deterministic_assembly(shown, names, "character:cal")
    # An empty part (every beat dropped) leaves no bound.
    assert progressive.boundaries([progressive.Part(0, "bobby", ()), *parts]) == [3, 5]
