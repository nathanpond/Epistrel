"""#1107 (FR-REPAIR-1, NFR-PRIV-4; ADR-230): a regeneration carries its render's context.

The repair ladder's ``regeneration`` call (``RepairLadder._regenerate``) is built from the
inputs of the render the beat came from. Its prompt now carries that render's ``## What you
believe``, ``## Your sense of time``, ``## Your private memories`` and ``## Just now`` for a
character beat, and ``## What has happened``, ``## Awaiting the game`` and ``## The time now``
for a narrator beat, each with the render's own text. Where the render carried the step
contract, the regeneration carries one fixed line instead (``RegeneratedBeat`` has no
``steps``).

Complements: another character's private memory and beliefs never reach a character's
regeneration, and no knowledge line of a regeneration is one its render did not show (the
regeneration never sees what the original render could not).

The prompts are taken from the ladder's own ``_regenerate``, with a fake Model Access Layer
that renders through the real ``prepare`` and then fails the call.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from epistrel.core.epistemic.context import CharacterContext
from epistrel.core.propositions.registry import core_registry
from epistrel.core.repair.rungs import Constraint
from epistrel.core.turns import CastEntry
from epistrel.core.turns.beats import TurnBeat
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.models.access import build_inputs
from epistrel.orchestrator.models.adapter import Message
from epistrel.orchestrator.models.errors import ModelError
from epistrel.orchestrator.models.prompts import render
from epistrel.orchestrator.models.registry import (
    DELIVERED,
    GenerationInputs,
    InputSchema,
    Purpose,
)
from epistrel.orchestrator.repair.ladder import Context, RepairLadder
from epistrel.orchestrator.structured import prompt
from epistrel.orchestrator.structured.prompt import RenderSections

WREN = CastEntry(id="c-wren", name="Wren", definition="A ferryman.", is_player=False)
ADA = CastEntry(id="c-ada", name="Ada", definition="A smuggler.", is_player=False)
MARCUS = CastEntry(id="c-marcus", name="Marcus", definition="The player.", is_player=True)

WREN_BELIEF = "Wren believes the ferry leaves at dawn."
WREN_MEMORY = "you thought: the toll box is lighter than yesterday"
ADA_BELIEF = "Ada believes the ledger is forged."
ADA_MEMORY = "you thought: I hid the ledger under the third plank"
SECTIONS = RenderSections(
    scene="The ferry landing at dusk. Present: Wren, Ada, Marcus.",
    canon=("The ferry crosses the river.",),
)
KNOWLEDGE = ("What you believe", "Your sense of time", "Your private memories", "Just now")


class _Models:
    """The Model Access Layer's ``prepare``, recorded; every call then fails."""

    def __init__(self) -> None:
        self.prompts: list[list[Message]] = []

    def prepare(
        self, purpose: str, inputs: InputSchema, *, variant: str | None = None
    ) -> tuple[Purpose, InputSchema, list[Message]]:
        declared = DELIVERED[purpose]
        payload = build_inputs(declared, inputs)
        messages = render(declared, payload, variant)
        self.prompts.append(messages)
        return declared, payload, messages

    async def structured_call(self, *_: Any, **__: Any) -> Any:
        raise ModelError("stub: no answer")


async def _regeneration(beat: TurnBeat, base: GenerationInputs) -> str:
    """The system message the ladder's ``_regenerate`` sends for ``beat`` from ``base``."""
    models = _Models()
    ladder = object.__new__(RepairLadder)
    ladder.models = models  # type: ignore[assignment]
    ladder.params = None  # type: ignore[assignment]
    context = Context(
        registry=core_registry(),
        constraints=(Constraint("do_not_assert", "Do not assert that the toll is paid."),),
    )
    found = await ladder._regenerate(beat, base, context, TurnBudget(max_calls=10))
    assert found is None
    [messages] = models.prompts
    return messages[0].content


def _character(
    who: CastEntry,
    *,
    beliefs: Sequence[str],
    memories: Sequence[str],
    steps: bool = False,
) -> GenerationInputs:
    context = CharacterContext(
        character_id=who.id,
        beliefs=tuple(beliefs),
        private_memories=tuple(memories),
        time_belief="You think it is about six in the evening.",
        just_now=('Ada: "The river is high tonight."',),
        scene=SECTIONS.scene,
        canon=SECTIONS.canon,
        partitioned=True,
        player_say="Is the ferry still running?",
    )
    sections = RenderSections(belief_steps=steps, clock_contract=True)
    return prompt.character_inputs(context, sections, who, MARCUS, budget=10_000)


def _render(inputs: GenerationInputs, variant: str) -> str:
    return render(DELIVERED["generation"], inputs, variant)[0].content


def _section(content: str, heading: str) -> list[str]:
    lines = content.splitlines()
    start = lines.index(f"## {heading}") + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return lines[start:end]


def _knowledge_lines(content: str) -> list[str]:
    """Every non-empty line before ``## Repair`` that is not a heading."""
    before = content.split("## Repair")[0]
    return [line for line in before.splitlines() if line.strip() and not line.startswith("## ")]


def _say(who: CastEntry) -> TurnBeat:
    return TurnBeat(kind="say", beat=3, text="The toll is paid.", character_id=who.id)


async def test_a_character_regeneration_carries_its_renders_knowledge_sections() -> None:
    inputs = _character(WREN, beliefs=[WREN_BELIEF], memories=[WREN_MEMORY])
    rendered = _render(inputs, "structured")
    regenerated = await _regeneration(_say(WREN), inputs)
    for heading in KNOWLEDGE:
        assert f"## {heading}" in rendered
        assert _section(regenerated, heading) == _section(rendered, heading), heading
    assert WREN_BELIEF in _section(regenerated, "What you believe")[0]
    assert WREN_MEMORY in _section(regenerated, "Your private memories")[0]
    # #1106: the character's standing steer too, with the render's text.
    assert _section(regenerated, "What you may state") == _section(rendered, "What you may state")


async def test_a_character_regeneration_never_sees_another_characters_knowledge() -> None:
    """Complement: Ada's private memory and belief live in Ada's render inputs only; Wren's
    regeneration shows neither, and every knowledge line it shows is one Wren's render showed."""
    wren = _character(WREN, beliefs=[WREN_BELIEF], memories=[WREN_MEMORY])
    ada = _character(ADA, beliefs=[ADA_BELIEF], memories=[ADA_MEMORY])
    regenerated = await _regeneration(_say(WREN), wren)
    assert ADA_MEMORY not in regenerated
    assert ADA_BELIEF not in regenerated
    assert ADA_MEMORY in await _regeneration(_say(ADA), ada)  # the check can see one
    rendered = set(_render(wren, "structured").splitlines())
    assert [line for line in _knowledge_lines(regenerated) if line not in rendered] == []


async def test_the_step_contract_becomes_one_fixed_line() -> None:
    """Where the render had the step contract, the regeneration says its steps stand and asks
    for none (``RegeneratedBeat`` has no ``steps``); without it, no such line (complement)."""
    stepped = _character(WREN, beliefs=[WREN_BELIEF], memories=[], steps=True)
    assert "## How to change your mind" in _render(stepped, "structured")
    regenerated = await _regeneration(_say(WREN), stepped)
    assert "## How to change your mind" not in regenerated
    assert "declare no `steps`" in regenerated
    plain = _character(WREN, beliefs=[WREN_BELIEF], memories=[])
    assert "declare no `steps`" not in await _regeneration(_say(WREN), plain)


async def test_a_narrator_regeneration_carries_the_narrators_sections() -> None:
    sections = RenderSections(
        scene=SECTIONS.scene,
        working_memory=("Ada pays the toll.",),
        canon=SECTIONS.canon,
        pending_outcomes=("Give Marcus 5 coins (asked, not yet confirmed).",),
        clock_now="18:05 on day 3",
    )
    inputs = prompt.narrator_inputs(sections, MARCUS, say="Hello.", do=None, budget=10_000)
    rendered = _render(inputs, "narrator")
    beat = TurnBeat(
        kind="narration", beat=2, text="The ferry is gone.", character_id=None, narrator=True
    )
    regenerated = await _regeneration(beat, inputs)
    for heading in ("What has happened", "Awaiting the game", "The time now", "Canon"):
        assert _section(regenerated, heading) == _section(rendered, heading), heading
    assert "## What you remember" not in regenerated
    # Complement: no character's sections or steer in a narrator's regeneration.
    for heading in (*KNOWLEDGE, "What you may state"):
        assert f"## {heading}" not in regenerated
    rendered_lines = set(rendered.splitlines())
    assert [line for line in _knowledge_lines(regenerated) if line not in rendered_lines] == []


async def test_the_user_message_is_the_input_as_the_character_perceived_it() -> None:
    """#572: a whisper the character only saw happen reaches its regeneration as the render's
    envelope line, never the words."""
    context = CharacterContext(
        character_id=WREN.id,
        player_heard=("Marcus whispers something to Ada.",),
    )
    inputs = prompt.character_inputs(context, RenderSections(), WREN, MARCUS, budget=10_000)
    models = _Models()
    ladder = object.__new__(RepairLadder)
    ladder.models = models  # type: ignore[assignment]
    ladder.params = None  # type: ignore[assignment]
    await ladder._regenerate(
        _say(WREN), inputs, Context(registry=core_registry()), TurnBudget(max_calls=10)
    )
    user = models.prompts[0][-1].content
    assert user == render(DELIVERED["generation"], inputs, "structured")[-1].content
    assert user.strip() == "Marcus whispers something to Ada."
