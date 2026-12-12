"""#1167 (ADR-259; NFR-PERF-9, FR-MULTI-11): the opener steer in the lead's render.

Under ``delivery = progressive`` with ``early_delivery`` resolving to ``lead`` (ADR-258), the
first primary's character render asks for one short, plain opening ``say`` or ``do``, with first
mentions of anyone not in the scene, possessions and handovers, amounts and times left to the
beats after it (``structured.render.OPENER_INSTRUCTION``). It is generation steering: the lead
rule, detection and verification are unchanged.

- ``test_m12_1167_opener_template``: the structured render prints the steer after the beat rules
  when its input asks for it, and not otherwise; the narrator's render never prints it (its
  inputs never carry it).
- ``test_m12_1167_opener_in_the_lead_render``: with two primaries under ``lead`` only the first
  primary's render carries it (the second's, whose lead is never delivered early, does not); the
  Interactive preset's default (``early_delivery`` null: ``stream`` since ADR-265, the same
  prompt) carries it too.
- ``test_m12_1167_no_opener_without_a_lead`` (complement): ``early_delivery: off``, ``whole``
  delivery, and the Interactive preset with ``whole`` delivery send no render with it.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator.models import prompts
from epistrel.orchestrator.models.registry import DELIVERED, GenerationInputs, PlayerInput
from epistrel.orchestrator.structured.render import OPENER_INSTRUCTION
from epistrel.testing.profiles import interactive
from tests import multi_support as ms
from tests import perception_support as ps
from tests.auth_support import auth_settings
from tests.detection_support import claims_answer
from tests.respond_support import body, respond, respond_client
from tests.story_support import WRITE
from tests.structured_turn_support import beat, structured_story

pytestmark = pytest.mark.integration

SMILE = "Maren smiles at the window."
WAVE = "Linda waves from the door."
BEAT_RULES = "Give at least one `say` or `do`."
LEAD = {"delivery": "progressive", "early_delivery": "lead"}


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def _system(variant: str, opener: str, **fields: Any) -> str:
    inputs = GenerationInputs(
        player_input=PlayerInput(name="Wren", say="Well?"), opener_instruction=opener, **fields
    )
    return prompts.render(DELIVERED["generation"], inputs, variant)[0].content


def _renders(stub: Any) -> list[str]:
    """Every ``generation`` call's whole prompt, in call order."""
    return [
        "\n".join(m.content for m in c.messages) for c in stub.calls if c.purpose == "generation"
    ]


async def _patch_ok(client: Any, story: str, values: dict[str, Any]) -> None:
    patched = await client.patch(f"/stories/{story}/settings", json=values, headers=WRITE)
    assert patched.status_code == 200, patched.text


async def _room(
    client: Any, engine: AsyncEngine, values: dict[str, Any], *, preset: bool = False
) -> tuple[str, dict[str, str]]:
    """Wren (the player), Maren and Linda in one hall, rendered per character, with the story
    settings given (on the Interactive preset when ``preset``)."""
    story, ids = await structured_story(client, "Wren", "Maren", "Linda")
    if preset:
        assigned = await client.put(
            f"/stories/{story}/engine-profile",
            json={"profile_id": interactive(), "ignore_warnings": True},
            headers=WRITE,
        )
        assert assigned.status_code == 200, assigned.text
    await ms.per_character(engine, story, verification={"extraction_mode": "gated"})
    hall = await ps.place_entity(engine, story, "hall")
    for name in ("Wren", "Maren", "Linda"):
        await ps.put(engine, story, ids[name], hall)
    await _patch_ok(client, story, values)
    return story, ids


async def _play_two(client: Any, stub: Any, story: str, ids: dict[str, str]) -> None:
    stub.reset()
    ms.renders_for(stub, "Maren", ms.render(beat("do", SMILE)))
    ms.renders_for(stub, "Linda", ms.render(beat("do", WAVE)))
    stub.script("extraction_backstop", [claims_answer()] * 4)
    answer = await respond(
        client,
        story,
        body(ids["Wren"], "Well?", render_character_ids=[ids["Maren"], ids["Linda"]]),
    )
    assert answer.status_code == 200, answer.text


def test_m12_1167_opener_template() -> None:
    """NFR-PERF-9: see the module docstring."""
    for opener in ("", OPENER_INSTRUCTION):
        system = _system("structured", opener, length_target="Aim for about 40 words.")
        assert (OPENER_INSTRUCTION in system) is bool(opener), opener
        if opener:
            # After the beat rules, before the length target.
            assert system.index(BEAT_RULES) < system.index(OPENER_INSTRUCTION)
            assert system.index(OPENER_INSTRUCTION) < system.index("Aim for about 40 words.")
            assert system.count(OPENER_INSTRUCTION) == 1
        # The narrator's template has no place for it.
        assert OPENER_INSTRUCTION not in _system("narrator", opener)


async def test_m12_1167_opener_in_the_lead_render(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        for values, preset in ((LEAD, False), ({"delivery": "progressive"}, True)):
            story, ids = await _room(client, engine, values, preset=preset)
            await _play_two(client, stub, story, ids)
            (maren,) = ms.render_prompts(stub, "Maren")
            (linda,) = ms.render_prompts(stub, "Linda")
            assert OPENER_INSTRUCTION in maren, values
            assert OPENER_INSTRUCTION not in linda, values
            assert sum(OPENER_INSTRUCTION in p for p in _renders(stub)) == 1, values


@pytest.mark.parametrize(
    ("values", "preset"),
    [
        ({"delivery": "progressive", "early_delivery": "off"}, False),
        ({"delivery": "progressive", "early_delivery": "off"}, True),
        ({}, False),
        ({}, True),
    ],
    ids=["off", "interactive-off", "whole", "interactive-whole"],
)
async def test_m12_1167_no_opener_without_a_lead(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    values: dict[str, Any],
    preset: bool,
) -> None:
    """NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _room(client, engine, values, preset=preset)
        await _play_two(client, stub, story, ids)
        assert ms.render_prompts(stub, "Maren")
        assert ms.render_prompts(stub, "Linda")
        assert not [p for p in _renders(stub) if OPENER_INSTRUCTION in p]
