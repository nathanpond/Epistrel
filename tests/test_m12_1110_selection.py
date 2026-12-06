"""#1110 (ADR-232; FR-MULTI-6,9,10): addressed primary selection and ``max_primaries``.

Pure: ``orchestrator.structured.multi.select_primaries`` over a cast, the player's input and
the story's settings, with the name matching of ``core.epistemic.modeling.addressed`` (#1091's
resolution: a canonical name, else one word of a person's multi-word name; a word two names
share is neither). No model call is possible here: the functions take no model layer.

- the issue's test plan: "Maren, what do you think?" with requested [Maren, Wren, Ethan] under
  ``addressed`` gives [Maren], Wren and Ethan demoted; no name gives the first requested one;
  ``max_primaries: 2`` caps at two;
- a name that is also an ordinary word (Will, Hope) is not taken for one unless it is used as
  a name (a vocative, a capital mid-sentence, ``@``);
- request order, not mention order; the turn actor kept; a fixed ``primary``, a request's
  override and a ``player_authority`` request never demoted or cut;
- complement: ``requested`` with no cap selects nothing (``None``: the turn is as before), and
  the report carries no ``selected``/``demoted`` key;
- the settings: validated (unknown values refused), inactive values read, and the defaults.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from epistrel.core.catalog.scenario_models import StorySettingsDefaults
from epistrel.core.epistemic.modeling import EntityInfo, addressed
from epistrel.core.genesis.settings_map import SETTING_CAPABILITIES
from epistrel.core.settings_schema import StorySettings
from epistrel.core.turns import CastEntry
from epistrel.orchestrator.structured import multi

PLAYER = CastEntry("p", "Cal", "", True)
MAREN = CastEntry("m", "Maren", "", False)
WREN = CastEntry("w", "Wren", "", False)
ETHAN = CastEntry("e", "Ethan", "", False)
WILL = CastEntry("wi", "Will", "", False)
HOPE = CastEntry("h", "Hope", "", False)
CAST = (PLAYER, MAREN, WREN, ETHAN, WILL, HOPE)
REQUESTED = (MAREN, WREN, ETHAN)


def _select(
    say: str | None,
    requested: tuple[CastEntry, ...] = REQUESTED,
    *,
    do: str | None = None,
    selection: str = multi.ADDRESSED,
    cap: int | None = None,
    cast: tuple[CastEntry, ...] = CAST,
    actor: str = PLAYER.id,
    keep: tuple[str, ...] = (),
) -> tuple[list[str], list[str]]:
    found = multi.select_primaries(
        requested,
        cast=cast,
        say=say,
        do=do,
        actor_id=actor,
        selection=selection,
        cap=cap,
        keep=keep,
    )
    assert found is not None
    return [c.id for c in found.selected], list(found.demoted)


# -- the issue's test plan ------------------------------------------------------------------


def test_the_addressed_character_is_the_only_primary() -> None:
    """Maren is addressed: she renders; Wren and Ethan can only react (demoted)."""
    assert _select("Maren, what do you think?") == (["m"], ["w", "e"])


def test_no_name_gives_the_first_requested_character() -> None:
    assert _select("What does everyone think?") == (["m"], ["w", "e"])
    assert _select(None, do="I sit down.") == (["m"], ["w", "e"])


def test_max_primaries_caps_at_two() -> None:
    """All three named; the cap keeps the first two in request order."""
    assert _select("I look at Maren, Wren and Ethan.", cap=2) == (["m", "w"], ["e"])
    # Complement: unbounded renders all three.
    assert _select("I look at Maren, Wren and Ethan.") == (["m", "w", "e"], [])


# -- name matching ---------------------------------------------------------------------------


def test_a_name_that_is_an_ordinary_word_is_not_taken_for_one() -> None:
    """Will and Hope are names and words: the word is no address, the name is."""
    requested = (MAREN, WILL, HOPE)
    # Sentence-initial "Will" is the modal verb; Maren is the vocative.
    assert _select("Will you tell me what happened, Maren?", requested) == (["m"], ["wi", "h"])
    # Lower case is the word, wherever it stands.
    assert _select("I will ask around. I hope it works.", requested) == (["m"], ["wi", "h"])
    assert _select("hope, maybe.", requested) == (["m"], ["wi", "h"])
    assert _select("Hope you are well.", requested) == (["m"], ["wi", "h"])
    # Complement: used as names they are addressed.
    assert _select("Will, what happened?", requested) == (["wi"], ["m", "h"])
    assert _select("I ask Hope about it.", requested) == (["h"], ["m", "wi"])
    assert _select("@will over here", requested) == (["wi"], ["m", "h"])


def test_the_forms_of_address() -> None:
    """A vocative in any sentence, ``@name``, an interaction verb's party, a name mid-text."""
    assert _select("Hi there. Wren, come here.") == (["w"], ["m", "e"])
    assert _select("@ethan what now") == (["e"], ["m", "w"])
    assert _select(None, do="I turn to Ethan.") == (["e"], ["m", "w"])
    assert _select("Tell me, Ethan.") == (["e"], ["m", "w"])


def test_request_order_not_mention_order() -> None:
    assert _select("Sit down, Ethan and Maren.") == (["m", "e"], ["w"])
    # A name opening a sentence counts only as a vocative (the documented limit).
    assert _select("Ethan and Maren sit.") == (["m"], ["w", "e"])


def test_first_names_and_shared_names_follow_1091() -> None:
    """One word of a multi-word name is its person; a word two names share is neither, so the
    first requested character renders."""
    avery = CastEntry("a", "Avery Quill", "", False)
    kim = CastEntry("k", "Alex Kim", "", False)
    reyes = CastEntry("r", "Alex Reyes", "", False)
    cast = (PLAYER, avery, kim, reyes)
    assert _select("Avery, a word?", (kim, avery), cast=cast) == (["a"], ["k"])
    assert _select("Alex, a word?", (avery, kim, reyes), cast=cast) == (["a"], ["k", "r"])
    # A shared name with only one of its owners requested is still no guess.
    assert _select("Alex, a word?", (avery, kim), cast=cast) == (["a"], ["k"])


def test_addressed_never_returns_the_speaker() -> None:
    entities = {c.id: EntityInfo(c.id, "person", c.name) for c in CAST}
    assert addressed("Cal, Maren, listen.", None, entities, speaker=PLAYER.id) == ["m"]
    assert addressed("I, Cal, ask Wren.", None, entities, speaker=PLAYER.id) == ["w"]


# -- who is never demoted ----------------------------------------------------------------------


def test_the_turn_actor_stays_a_primary() -> None:
    """A non-player actor among the requested renders, with whoever it addresses."""
    assert _select("Ethan, look.", actor=WREN.id) == (["w", "e"], ["m"])
    # Nobody else addressed: the actor alone.
    assert _select("Look.", actor=WREN.id) == (["w"], ["m", "e"])


def test_a_fixed_primary_and_a_kept_character_are_never_demoted_or_cut() -> None:
    fixed = CastEntry(
        "w", "Wren", "", False, participation_role="primary", participation_fixed=True
    )
    requested = (MAREN, fixed, ETHAN)
    assert _select("Maren, hi.", requested) == (["m", "w"], ["e"])
    assert _select("Maren, hi.", requested, keep=("e",)) == (["m", "w", "e"], [])
    # The cap never cuts them: it cuts the others.
    assert _select("Maren, hi.", requested, cap=1) == (["w"], ["m", "e"])
    # Complement: a default (unfixed) stored primary is demoted like anyone.
    loose = CastEntry("w", "Wren", "", False, participation_role="primary")
    assert _select("Maren, hi.", (MAREN, loose, ETHAN)) == (["m"], ["w", "e"])


# -- the default is today's behaviour ------------------------------------------------------------


def test_requested_selects_nothing() -> None:
    """Complement: ``requested`` with no cap returns ``None`` whatever the input, so the cast is
    untouched; with a cap it cuts in request order."""
    for say in ("Maren, what do you think?", "Nothing.", "@ethan"):
        assert (
            multi.select_primaries(
                REQUESTED,
                cast=CAST,
                say=say,
                do=None,
                actor_id=PLAYER.id,
                selection=multi.REQUESTED,
                cap=None,
            )
            is None
        )
    assert _select("Ethan, hi.", selection=multi.REQUESTED, cap=2) == (["m", "w"], ["e"])


def test_the_report_carries_selection_only_when_the_story_selects() -> None:
    plain = multi.MultiReport(mode="sequential", order=["m", "w"]).report()
    assert "selected" not in plain
    assert "demoted" not in plain
    chosen = multi.MultiReport(
        mode="sequential", order=["m"], selected=["m"], demoted=["w", "e"]
    ).report()
    assert chosen["selected"] == ["m"]
    assert chosen["demoted"] == ["w", "e"]


# -- the settings --------------------------------------------------------------------------------


def test_the_settings_are_validated() -> None:
    assert StorySettings().primary_selection == "requested"
    assert StorySettings().max_primaries is None
    assert StorySettings(primary_selection="addressed").primary_selection == "addressed"
    for bad in ({"primary_selection": "everyone"}, {"max_primaries": 0}, {"max_primaries": 7}):
        with pytest.raises(ValidationError):
            StorySettings.model_validate(bad)
    for bad in ({"primary_selection": "everyone"}, {"max_primaries": 0}):
        with pytest.raises(ValidationError):
            StorySettingsDefaults.model_validate(bad)
    assert SETTING_CAPABILITIES["primary_selection"] == "multi_character"
    assert SETTING_CAPABILITIES["max_primaries"] == "multi_character"


def test_the_settings_read_the_story_then_the_inactive_scenario_value() -> None:
    assert multi.primary_selection_of(StorySettings()) == multi.REQUESTED
    assert multi.max_primaries_of(StorySettings()) is None
    kept = StorySettings.model_validate(
        {
            "inactive": {
                "primary_selection": {"value": "addressed", "capability": "multi_character"},
                "max_primaries": {"value": 2, "capability": "multi_character"},
            }
        }
    )
    assert multi.primary_selection_of(kept) == multi.ADDRESSED
    assert multi.max_primaries_of(kept) == 2
    own = StorySettings.model_validate(
        {
            "primary_selection": "requested",
            "max_primaries": 3,
            "inactive": kept.model_extra["inactive"] if kept.model_extra else {},
        }
    )
    assert multi.primary_selection_of(own) == multi.REQUESTED
    assert multi.max_primaries_of(own) == 3
