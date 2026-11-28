"""#1060: ``orchestrator.verify.licensed``'s text rules (the end-to-end cases are
``tests/integration/test_m12_1060_licensed.py``)."""

from __future__ import annotations

import pytest

from epistrel.orchestrator.verify.licensed import content_words, directed, echoes, words


def test_words_drop_case_and_punctuation() -> None:
    assert words("It's time to vote.") == ["it's", "time", "to", "vote"]


@pytest.mark.parametrize(
    ("span", "inputs", "expected"),
    [
        ("It's time to vote", ["It's time to vote."], True),
        ("time to vote", ["Okay. It's TIME to vote!"], True),
        ("stands by the fire", ["", "Maren stands by the fire."], True),
        # Complements: words out of order, a word the input lacks, a part-word, nothing said.
        ("vote to time", ["It's time to vote."], False),
        ("It's time to vote now", ["It's time to vote."], False),
        ("ote", ["It's time to vote."], False),
        ("", ["It's time to vote."], False),
        ("...", ["..."], False),
        ("It's time to vote", [], False),
    ],
)
def test_an_echo_is_a_run_of_the_inputs_words(span: str, inputs: list[str], expected: bool) -> None:
    assert echoes(span, inputs) is expected


def test_content_words_skip_short_and_common_words() -> None:
    assert content_words("Maren settles onto the log beside the fire.") == {
        "maren",
        "settl",
        "beside",
        "fire",
    }


@pytest.mark.parametrize(
    ("mode", "about_actor", "steers", "expected"),
    [
        ("support", True, ["Take your place by the fire."], True),
        ("support", False, ["Take your place by the fire."], True),
        ("selfonly", True, ["Take your place by the fire."], True),
        ("selfonly", False, ["Take your place by the fire."], False),
        ("support", True, ["Keep the tone tense."], False),
        ("support", True, [], False),
    ],
)
def test_a_directive_licenses_what_its_words_bear_on(
    mode: str, about_actor: bool, steers: list[str], expected: bool
) -> None:
    span = "settles onto the log beside the fire"
    assert directed(span, steers, mode=mode, about_actor=about_actor) is expected  # type: ignore[arg-type]


# -- #1094: a cast name is never the word a licence turns on ---------------------------------

CAST = frozenset({"maren", "flynn", "wren"})


def test_content_words_skip_cast_names() -> None:
    assert content_words("Maren's lantern and Flynn", names=CAST) == {"lantern"}


@pytest.mark.parametrize(
    ("steer", "expected"),
    [
        # Names the actor, bears on nothing she does: no licence (ADR-222's "too broad").
        ("Maren, keep it short.", False),
        ("Flynn and Maren, quiet now.", False),
        # Names the actor and bears on the claim's words: the licence holds.
        ("Maren, take the idol.", True),
    ],
)
def test_a_directive_naming_the_actor_licenses_only_what_it_bears_on(
    steer: str, expected: bool
) -> None:
    span = "Maren holds the idol"
    assert directed(span, [steer], mode="support", about_actor=True, names=CAST) is expected


def test_without_the_cast_a_name_would_license() -> None:
    """The complement: the cast's names are what keep "Maren, keep it short." from licensing."""
    assert directed(
        "Maren holds the idol", ["Maren, keep it short."], mode="support", about_actor=True
    )


@pytest.mark.parametrize(
    ("span", "expected"),
    [
        ("Flynn", False),  # a bare name restates nothing
        ("Maren's", False),
        ("looks at Flynn", True),
    ],
)
def test_an_echo_needs_more_than_a_name(span: str, expected: bool) -> None:
    assert echoes(span, ["Maren looks at Flynn."], names=CAST) is expected
