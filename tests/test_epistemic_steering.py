"""#1106 (FR-TURN-8, FR-REPAIR-1; ADR-230): the standing epistemic steer in the character render.

Every character render carries ``## What you may state`` (``epistemic_steering.j2``), worded
from the codes that rewrote most character lines (``uncertain``,
``unpermitted:other_character_secret``, ``player_character``) and the repair ladder's
``_constraint`` classes. Complements: the narrator render never carries it, and the section is
short (it is sent on every render).
"""

from __future__ import annotations

from epistrel.core.epistemic.context import CharacterContext
from epistrel.core.turns import CastEntry
from epistrel.orchestrator.models import prompts
from epistrel.orchestrator.models.registry import DELIVERED, GenerationInputs
from epistrel.orchestrator.structured import prompt
from epistrel.orchestrator.structured.prompt import RenderSections

HEADING = "## What you may state"
WREN = CastEntry(id="c-wren", name="Wren", definition="A ferryman.", is_player=False)
MARCUS = CastEntry(id="c-marcus", name="Marcus", definition="The player.", is_player=True)


def _section(content: str, heading: str) -> list[str]:
    lines = content.splitlines()
    start = lines.index(heading) + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return lines[start:end]


def _character_system() -> str:
    context = CharacterContext(character_id=WREN.id, player_say="Who rowed you here?")
    inputs = prompt.character_inputs(context, RenderSections(), WREN, MARCUS, budget=10_000)
    return prompts.render(DELIVERED["generation"], inputs, "structured")[0].content


def _narrator_system() -> str:
    inputs = prompt.narrator_inputs(RenderSections(), MARCUS, say="Hello.", do=None, budget=10_000)
    return prompts.render(DELIVERED["generation"], inputs, "narrator")[0].content


def test_a_character_render_carries_the_steer_before_its_part() -> None:
    system = _character_system()
    assert system.count(HEADING) == 1
    lines = system.splitlines()
    assert lines.index(HEADING) < lines.index("## Your part")
    assert lines[lines.index("## Your part") - 1] == ""
    body = " ".join(_section(system, HEADING))
    # The three top production codes, and the ladder's think-leak and confabulation classes.
    assert "thoughts, feelings, memories, plans and past are theirs to tell" in body
    assert "The same holds for Marcus" in body
    assert "amounts, times, places and who holds what" in body
    assert "Recall only what your memories here hold." in body


def test_the_narrator_render_never_carries_it() -> None:
    system = _narrator_system()
    assert HEADING not in system
    assert "theirs to tell" not in system


def test_the_steer_is_short() -> None:
    """Every token is paid on every render: the section stays under 120 words."""
    words = " ".join(_section(_character_system(), HEADING)).split()
    assert 0 < len(words) <= 120


def test_a_lite_reply_is_unchanged() -> None:
    """Complement: Lite's one generation call (FR-LITE-7) has no structured render to steer."""
    inputs = GenerationInputs.model_validate({"player_input": {"name": "Marcus", "say": "Hi."}})
    messages = prompts.render(DELIVERED["generation"], inputs)
    assert all(HEADING not in m.content for m in messages)
