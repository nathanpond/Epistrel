"""#1122: the renders' steering line holds its fixed lines and the queued steers within
``RESOLUTION_STEERING_MAX`` (``directives.fit_steers``, ``structured.pipeline._steering``).

Complements asserted: a steer of exactly ``steer_limit()`` beside every fixed line reaches the
line whole and nothing is cut; steers that fit together are joined as before (the text a model
call sends is unchanged when nothing is cut)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import ValidationError

from epistrel.api.routes.directives import router
from epistrel.orchestrator import directives
from epistrel.orchestrator.commit import directed
from epistrel.orchestrator.models.registry import RESOLUTION_STEERING_MAX, GenerationInputs
from epistrel.orchestrator.structured import pipeline
from epistrel.orchestrator.structured import prompt as prompts


def _read(*steers: str, deferred: bool = True, flagged: bool = True) -> Any:
    return SimpleNamespace(
        deferred=deferred,
        flagged=flagged,
        steers=tuple((f"d{i}", text) for i, text in enumerate(steers)),
    )


def _validate(line: str) -> None:
    """The line passes ``GenerationInputs.resolution_steering``'s validation (#1122's 500 was
    this field's ``max_length``)."""
    GenerationInputs.__pydantic_validator__.validate_assignment(
        cast(Any, GenerationInputs).model_construct(), "resolution_steering", line
    )


def test_the_field_refuses_a_longer_line() -> None:
    _validate("x" * RESOLUTION_STEERING_MAX)
    with pytest.raises(ValidationError):
        _validate("x" * (RESOLUTION_STEERING_MAX + 1))


def _text(n: int, word: str = "rain") -> str:
    """Exactly ``n`` characters of ``word``s separated by spaces (no trailing space)."""
    text = " ".join([word] * (n // (len(word) + 1) + 2))[:n]
    return text if not text.endswith(" ") else text[:-1] + "x"


def test_the_limit_is_what_the_fixed_lines_leave() -> None:
    fixed = (
        len(prompts.RESOLUTION_STEERING)
        + len(prompts.KNOWLEDGE_STEERING)
        + len(prompts.TIME_STEERING)
        + len(directives.DIRECTION_PREFIX)
        + len(directives.NARRATOR_STEERING)
        + 4  # the spaces joining the five parts
    )
    assert directives.steer_limit() == RESOLUTION_STEERING_MAX - fixed == 1_288
    route = next(r for r in router.routes if getattr(r, "operation_id", "") == "apply_directive")
    assert f"{directives.steer_limit()} characters" in str(getattr(route, "description", ""))


def test_a_steer_at_the_limit_reaches_the_line_whole() -> None:
    steer = _text(directives.steer_limit())
    read = _read(steer)
    line = pipeline._steering(read, narrator=True, establish_time=True)
    assert len(line) == RESOLUTION_STEERING_MAX
    assert steer in line
    assert not pipeline._steers_cut(read, establish_time=True)
    _validate(line)  # validates: no 500


def test_a_steer_over_the_limit_is_cut_at_a_word() -> None:
    steer = _text(directives.steer_limit() + 1, "storm")
    read = _read(steer)
    line = pipeline._steering(read, narrator=True, establish_time=True)
    assert len(line) <= RESOLUTION_STEERING_MAX
    assert steer not in line
    assert pipeline._steers_cut(read, establish_time=True)
    _validate(line)


def test_steers_that_fit_alone_but_not_together_keep_the_oldest_whole() -> None:
    limit = directives.steer_limit()
    first, second, third = _text(limit, "calm"), _text(limit, "loud"), _text(limit, "dark")
    room = directives.steer_room((prompts.RESOLUTION_STEERING,), narrator=False)
    kept, cut = directives.fit_steers([("a", first), ("b", second), ("c", third)], room)
    assert cut
    assert kept[0] == ("a", first)
    assert len(" ".join(t for _, t in kept)) <= room
    # The first steer that does not fit is cut at a word boundary; the rest are dropped.
    assert all(i in {"a", "b", "c"} for i, _ in kept)
    if len(kept) == 3:
        assert third.startswith(kept[2][1])
        assert kept[2][1].endswith("dark")
    assert "c" not in {i for i, _ in kept[:2]}


def test_a_steer_with_no_word_that_fits_is_dropped() -> None:
    kept, cut = directives.fit_steers([("a", "short"), ("b", "x" * 50)], 20)
    assert (kept, cut) == ([("a", "short")], True)


@pytest.mark.parametrize(
    ("text", "room", "expected"),
    [
        ("one two three", 13, "one two three"),
        ("one two three", 12, "one two"),
        ("one two three", 7, "one two"),
        ("one two three", 6, "one"),
        ("one two three", 2, ""),
        ("one two three", 0, ""),
    ],
)
def test_cut_at_word(text: str, room: int, expected: str) -> None:
    assert directives.cut_at_word(text, room) == expected


def test_steers_that_fit_are_joined_as_before() -> None:
    read = _read("Make it tense.", "Keep it short.", deferred=False, flagged=True)
    line = pipeline._steering(read, narrator=True, establish_time=True)
    assert line == " ".join(
        (
            prompts.KNOWLEDGE_STEERING,
            "Author direction for this reply: Make it tense. Keep it short. "
            + directives.NARRATOR_STEERING,
            prompts.TIME_STEERING,
        )
    )
    assert not pipeline._steers_cut(read, establish_time=True)
    assert pipeline._steering(_read(deferred=False, flagged=False)) == ""


def test_a_long_directed_decision_never_overflows() -> None:
    """#1236 item 1: the decision alone is longer than ``RESOLUTION_STEERING_MAX`` (a directed
    regeneration's text may run to ``directives.TEXT_MAX``), so only ``_steering``'s last-resort
    word cut keeps the line valid; a decision that fits beside the fixed lines never reaches it."""
    said = _text(RESOLUTION_STEERING_MAX + 100, "word")
    assert len(said) <= directives.TEXT_MAX
    token = directed.DECISION.set("Author decision: " + said + ".")
    try:
        line = pipeline._steering(_read("Make it tense."), narrator=True, establish_time=True)
    finally:
        directed.DECISION.reset(token)
    assert len(line) <= RESOLUTION_STEERING_MAX
    _validate(line)
