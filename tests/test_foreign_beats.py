"""#1092 (FR-MULTI-9; invariant 3): on the schema alone, a character render's beat attributed to
someone else is corrected once, then dropped (``render.drop_foreign_beats``); a beat naming the
renderer by name gets its id; and a failed render's structural errors become content-free codes
(``render.structural_codes``, ``render.failure_record``).

- Before the correction was sent, the foreign beat is refused with ``FOREIGN_ACTOR`` and the
  correction text; after it, the beat is dropped, its reaction goes with it and a later
  reaction follows its beat to the new index.
- An answer with only foreign beats is still refused after the correction (nothing to keep).
- Complement: the renderer named by name passes (its id), nothing dropped; the narrator's render
  keeps the plain refusal.
- The codes keep a JSON path and the rule, never a remedy naming the cast or a quoted input; a
  cut-off answer (``finish_reason: length``) is told from a bad one.
- ``render.render_beats``: a render the call budget could not afford before any answer fails
  with ``budget_exhausted``, never ``invalid_structure``; complements: a structural failure,
  and a budget cut after a structural failure, are still ``invalid_structure``.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, cast

import pytest

from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.models.access import ModelAccessLayer
from epistrel.orchestrator.models.adapter import ModelParams
from epistrel.orchestrator.models.errors import ModelUnavailable
from epistrel.orchestrator.models.registry import GenerationInputs
from epistrel.orchestrator.models.structured import Uncertain, UncertainReason, parse
from epistrel.orchestrator.structured import copies
from epistrel.orchestrator.structured.pipeline import _beats_of
from epistrel.orchestrator.structured.render import (
    FOREIGN_ACTOR,
    FOREIGN_ACTOR_CORRECTION,
    INVALID_STRUCTURE,
    RENDER_UNAFFORDED,
    RenderedBeats,
    failure_record,
    render_beats,
    render_schema,
    structural_codes,
)

CAST = {"c1": "Jasper Vale", "c2": "Flynn Ross"}


def _host() -> type[RenderedBeats]:
    return render_schema(
        actor_id="c1", player_id=None, cast_ids=list(CAST), cast_names=CAST, max_beats=6
    )


def _answer(*actors: str | None, reactions: list[dict[str, object]] | None = None) -> str:
    beats = []
    for n, actor in enumerate(actors):
        beat: dict[str, object] = {"kind": "say", "text": f"Line {n}."}
        if actor is not None:
            beat["actor_character_id"] = actor
        beats.append(beat)
    found: dict[str, object] = {"beats": beats}
    if reactions is not None:
        found["reactions"] = reactions
    return json.dumps(found)


def test_refused_with_the_correction_before_it_was_sent() -> None:
    failure = parse(_answer(None, "c2"), _host())
    assert not isinstance(failure, RenderedBeats)
    assert FOREIGN_ACTOR in failure.codes
    assert FOREIGN_ACTOR_CORRECTION in failure.problem
    assert "beats.1.actor_character_id: not the rendering character" in failure.problem


def test_dropped_after_the_correction() -> None:
    reactions: list[dict[str, object]] = [
        {"character_id": "c2", "text": "A nod.", "reacts_to": 1},
        {"character_id": "c2", "text": "A shrug.", "reacts_to": 2},
    ]
    found = parse(
        _answer(None, "Flynn", "c1", reactions=reactions), _host(), frozenset({FOREIGN_ACTOR})
    )
    assert isinstance(found, RenderedBeats)
    assert [b.text for b in found.beats] == ["Line 0.", "Line 2."]
    assert found.foreign_beats_dropped == 1
    assert [(r.text, r.reacts_to) for r in found.reactions] == [("A shrug.", 1)]


def test_nothing_left_is_still_refused() -> None:
    failure = parse(_answer("c2", "player"), _host(), frozenset({FOREIGN_ACTOR}))
    assert not isinstance(failure, RenderedBeats)
    assert "beats.0.actor_character_id: not the rendering character" in failure.problem


def test_the_renderer_by_name_is_its_own_and_the_narrator_keeps_the_plain_refusal() -> None:
    found = parse(_answer("Jasper", "jasper vale", None), _host())
    assert isinstance(found, RenderedBeats)
    assert [b.actor_character_id for b in found.beats] == ["c1", "c1", None]
    assert found.foreign_beats_dropped == 0
    narrator = render_schema(actor_id=None, player_id=None, cast_ids=list(CAST), max_beats=6)
    answer = json.dumps({"beats": [{"kind": "narration", "text": "x", "actor_character_id": "c2"}]})
    failure = parse(answer, narrator, frozenset({FOREIGN_ACTOR}))
    assert not isinstance(failure, RenderedBeats)
    assert FOREIGN_ACTOR not in failure.codes


@pytest.mark.parametrize(
    ("failures", "codes"),
    [
        (
            [
                "the object: Value error, beats.1.actor_character_id: not the rendering character."
                f" {FOREIGN_ACTOR_CORRECTION}"
            ],
            ["beats.1.actor_character_id: not the rendering character"],
        ),
        (
            [
                "beats.0.visibility: an unknown character (name a cast member by id or full "
                "name: c1 (Jasper Vale), c2 (Flynn Ross))"
            ],
            ["beats.0.visibility: an unknown character"],
        ),
        (
            ["beats.0.kind: Input should be 'say', 'think' or 'do'; beats: at most 6 beats"],
            ["beats.0.kind: Input should be", "beats: at most 6 beats"],
        ),
        (["it is not valid JSON (Expecting value)"] * 2, ["it is not valid JSON"]),
        (
            ["beats.0.effects.0.state: not one of the story's States"],
            ["beats.0.effects.0.state: not one of the story's States"],
        ),
        (["finish_reason: length"], ["finish_reason: length"]),
    ],
)
def test_structural_codes_are_content_free(failures: list[str], codes: list[str]) -> None:
    assert structural_codes(failures) == codes
    assert not any(n in c for c in codes for n in ("Jasper", "Flynn", "Vale", "Ross"))


def test_failure_record() -> None:
    error = ModelUnavailable("generation", "invalid_structure", attempts=3)
    error.details["structural_errors"] = ["beats: a character's render has a say or a do beat"]
    assert failure_record(error, "c1") == {
        "render": "c1",
        "reason": "invalid_structure",
        "attempts": 3,
        "structural_errors": ["beats: a character's render has a say or a do beat"],
    }


class _Uncertain:
    """A Model Access Layer whose structured call answers ``Uncertain(reason, attempts)`` after
    recording ``failures`` (what ``structured_call`` appends per structural failure)."""

    def __init__(self, reason: UncertainReason, attempts: int, failures: list[str]) -> None:
        self.answer = Uncertain(reason, attempts)
        self.failures = failures

    async def structured_call(self, *args: Any, failures: list[str], **kwargs: Any) -> Uncertain:
        failures.extend(self.failures)
        return self.answer


async def _render(reason: UncertainReason, attempts: int, failures: list[str]) -> ModelUnavailable:
    models = cast(ModelAccessLayer, _Uncertain(reason, attempts, failures))
    with pytest.raises(ModelUnavailable) as raised:
        await render_beats(
            models,
            cast(GenerationInputs, None),
            _host(),
            variant="structured",
            params=ModelParams(),
            budget=cast(TurnBudget, None),
        )
    return raised.value


async def test_an_unafforded_render_is_a_budget_failure() -> None:
    error = await _render("budget_exhausted", 0, [])
    assert RENDER_UNAFFORDED == "budget_exhausted"
    assert error.reason == RENDER_UNAFFORDED
    assert error.details["reason"] == "budget_exhausted"
    assert error.details["attempts"] == 0
    assert "structural_errors" not in error.details
    assert error.http_status == 503
    assert error.code == "model_unavailable"


async def test_a_structural_failure_is_still_invalid_structure() -> None:
    error = await _render("schema_error", 3, ["beats: a character's render has a say or a do beat"])
    assert error.reason == INVALID_STRUCTURE
    assert error.details["structural_errors"] == [
        "beats: a character's render has a say or a do beat"
    ]
    # A budget cut after an answer failed validation is that structural failure.
    cut = await _render("budget_exhausted", 1, ["it is not valid JSON (Expecting value)"])
    assert cut.reason == INVALID_STRUCTURE
    assert cut.details["structural_errors"] == ["it is not valid JSON (Expecting value)"]


def test_a_character_render_holds_one_speaker_so_no_copy_is_found_in_it() -> None:
    """#1217 (ADR-273): a character render's beats as the turn holds them
    (``pipeline._beats_of``) all carry the rendering character's id, whatever the answer's
    ``actor_character_id`` said (a foreign beat was dropped; a character render returns no
    narration, and the narrator's beats carry none). So
    ``copies.find`` reads no copy within one render: the lead, the first render's beats, never
    held a copy, and ``find_lead`` checks none. Complement: the same sentence as another
    speaker's beat is a copy."""
    line = "The river rises before the grey dawn comes."
    answer = json.dumps(
        {
            "beats": [
                {"kind": "say", "text": line},
                {"kind": "say", "text": line, "actor_character_id": "Jasper"},
                {"kind": "do", "text": line, "actor_character_id": "c2"},
                {"kind": "say", "text": line, "actor_character_id": "c1"},
            ]
        }
    )
    found = parse(answer, _host(), frozenset({FOREIGN_ACTOR}))
    assert isinstance(found, RenderedBeats)
    assert found.foreign_beats_dropped == 1
    beats, _ = _beats_of(found, start=2, actor="c1", narrator=False)
    assert [b.character_id for b in beats] == ["c1", "c1", "c1"]
    assert all(not copies.find(b, beats) for b in beats)
    other = replace(beats[0], character_id="c2")
    assert copies.find(beats[1], [other, *beats[1:]])
