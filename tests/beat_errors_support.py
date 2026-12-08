"""Synthetic render replies, one per structural rule of ``RenderedBeats._structure``, and the
whole-reply validation failure each gives (#1172: ``beat_errors`` leaves them byte-identical).

``recorded()`` reads ``tests/fixtures/m12_1172_beat_errors.json``, written from the validation
as it stood before ``beat_errors`` was factored out (``uv run python -m
tests.beat_errors_support --write``; refused when the file exists, so the record cannot be
rewritten to match a change by accident). Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from epistrel.orchestrator.models.structured import _Failure, parse
from epistrel.orchestrator.structured.render import RenderedBeats, TrackedState, render_schema

FIXTURE = Path(__file__).parent / "fixtures" / "m12_1172_beat_errors.json"

ACTOR = "c-maren"
OTHER = "c-linda"
PLAYER = "c-wren"
NAMES = {ACTOR: "Maren Hale", OTHER: "Linda Ross", PLAYER: "Wren"}
STATES = {
    "gold": TrackedState("number", "story", "player_visible"),
    "world_clock": TrackedState("clock", "story", "player_visible"),
}


def character() -> type[RenderedBeats]:
    return render_schema(
        actor_id=ACTOR,
        player_id=PLAYER,
        cast_ids=list(NAMES),
        cast_names=NAMES,
        max_beats=4,
        states=STATES,
        states_level="on",
        clock_level="on",
    )


def narrator() -> type[RenderedBeats]:
    return render_schema(
        actor_id=None,
        player_id=PLAYER,
        cast_ids=list(NAMES),
        cast_names=NAMES,
        max_beats=4,
        states=STATES,
        states_level="on",
        clock_level="on",
    )


SAY = {"kind": "say", "text": "The kettle is on."}
DO = {"kind": "do", "text": "She sets a cup down."}
NARRATION = {"kind": "narration", "text": "Rain on the glass."}
LATENT = {"kind": "latent", "text": "The cup is chipped."}
GOLD = {"kind": "change", "state": "gold", "delta": 2, "reason": "a sale"}
CLOCK = {"kind": "change", "state": "world_clock", "delta": 5, "reason": "a wait"}

CASES: dict[str, tuple[Callable[[], type[RenderedBeats]], list[Any]]] = {
    "valid_character": (character, [SAY, DO]),
    "valid_narrator": (narrator, [NARRATION, LATENT]),
    "no_beats": (character, []),
    "too_many_beats": (character, [SAY, SAY, SAY, SAY, SAY]),
    "character_kind": (character, [NARRATION, SAY]),
    "narrator_kind": (narrator, [NARRATION, SAY]),
    "empty_text": (character, [{"kind": "say", "text": "   "}]),
    "foreign_actor": (character, [{**SAY, "actor_character_id": OTHER}]),
    "player_actor": (character, [{**SAY, "actor_character_id": PLAYER}]),
    "narrator_actor": (narrator, [{**NARRATION, "actor_character_id": ACTOR}]),
    "intent_on_do": (character, [{**DO, "intent": "sincere"}]),
    "cites_on_say": (character, [{**SAY, "cites": ["e-1"]}]),
    "step_on_think": (character, [{"kind": "think", "text": "Late again.", "step": 1}, SAY]),
    "visibility_on_say": (character, [{**SAY, "visibility": {"scope": "objective"}}]),
    "visibility_none_named": (
        character,
        [{**LATENT, "visibility": {"scope": "characters", "characters": []}}, SAY],
    ),
    "visibility_unknown": (
        character,
        [{**LATENT, "visibility": {"scope": "characters", "characters": ["c-nobody"]}}, SAY],
    ),
    "visibility_objective_named": (
        character,
        [{**LATENT, "visibility": {"scope": "objective", "characters": [OTHER]}}, SAY],
    ),
    "hidden_on_say": (
        character,
        [{**SAY, "hidden": {"noticers": [OTHER], "observed": "signal"}}],
    ),
    "holder_on_do": (character, [{**DO, "holder": "canon"}]),
    "hidden_unknown": (
        character,
        [{**LATENT, "hidden": {"noticers": ["c-nobody"], "observed": "signal"}}, SAY],
    ),
    "holder_not_canon": (character, [{**LATENT, "holder": "the moon"}, SAY]),
    "effect_on_think": (character, [{"kind": "think", "text": "Two coins.", "effects": [GOLD]}]),
    "effect_unknown_state": (
        character,
        [{**DO, "effects": [{"kind": "change", "state": "silver", "delta": 1, "reason": "r"}]}],
    ),
    "clock_effect": (narrator, [{**NARRATION, "effects": [CLOCK]}]),
    "clock_and_other": (
        narrator,
        [{**NARRATION, "effects": [CLOCK, {**GOLD, "state": "copper"}]}],
    ),
    "qualifier_location_on_say": (character, [{**SAY, "location": "the kitchen"}]),
    "qualifier_aside_on_do": (character, [{**DO, "aside": True}]),
    "second_beat_fails": (character, [SAY, {**DO, "intent": "joking"}]),
    "first_of_two_failures": (
        character,
        [{**DO, "cites": ["e-2"]}, {"kind": "say", "text": " "}],
    ),
    "no_say_or_do": (character, [{"kind": "think", "text": "Quiet."}]),
    "no_narration": (narrator, [LATENT]),
    "steps_on_narrator": (
        narrator,
        [NARRATION],
    ),
    # Several rules broken by one beat: the first in order is reported.
    "intent_and_cites": (character, [{**DO, "intent": "sincere", "cites": ["e-3"]}]),
    "kind_and_empty": (character, [{"kind": "narration", "text": " ", "location": "the hall"}]),
    "scope_and_effect": (
        character,
        [{**SAY, "visibility": {"scope": "public"}, "effects": [CLOCK], "aside": True}],
    ),
    "foreign_and_step": (
        character,
        [{"kind": "think", "text": "Hm.", "actor_character_id": OTHER, "step": 1}, SAY],
    ),
}
"""Each case: the schema and the reply's ``beats``."""


def _reply(name: str) -> str:
    _, beats = CASES[name]
    document: dict[str, Any] = {"beats": beats}
    if name == "steps_on_narrator":
        document["steps"] = [{"index": 1, "kind": "act"}]
    return json.dumps(document)


def outcome(name: str) -> dict[str, Any]:
    """The whole-reply validation of a case: ``valid``, or its failure's reported fields."""
    schema, _ = CASES[name]
    found = parse(_reply(name), schema())
    if not isinstance(found, _Failure):
        return {"valid": True}
    return {
        "valid": False,
        "reason": found.reason,
        "problem": found.problem,
        "public": found.public,
        "codes": sorted(found.codes),
    }


def outcomes() -> dict[str, dict[str, Any]]:
    return {name: outcome(name) for name in CASES}


def recorded() -> dict[str, dict[str, Any]]:
    document: dict[str, dict[str, Any]] = json.loads(FIXTURE.read_text("utf-8"))
    return document


if __name__ == "__main__":
    if sys.argv[1:] != ["--write"]:
        raise SystemExit("usage: python -m tests.beat_errors_support --write")
    if FIXTURE.exists():
        raise SystemExit(f"{FIXTURE} exists: the record is the validation before #1172")
    FIXTURE.write_text(json.dumps(outcomes(), indent=1, sort_keys=True) + "\n", "utf-8")
    print(f"wrote {len(CASES)} cases to {FIXTURE}")
