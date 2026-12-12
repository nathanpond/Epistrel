"""#1209 (#1112, ADR-236; FR-TURN-13, FR-REPAIR-3): a progressive primary's beats are validated
for perception at that primary's settle.

Under ``progressive`` the whole-turn perception pass leaves the settled beats as they settled
(``fixed``), so the per-primary ``validate_perception`` call in ``settle_primary`` is the only
place a settled primary's qualifiers are checked.

Wren is the player; Ada and Bo are the primaries, in that order, all three in the study at
perception ``full``. Ada whispers to a character id the story does not hold (a qualifier
perception cannot honour: ``unknown_character``); Bo nods. Under ``progressive`` Ada's beat
(beat 2) is repaired at her settle: it settles, and is committed, with ``repaired_from`` rung 1
``cosmetic`` and its whisper dropped, and the beat as rendered is in the audit log as a rung-1
``render_rejected`` with one ``perception_qualifier`` constraint; each settled part is its beats
in the committed turn (``tests.progressive_support.Probe``). The same case under ``whole`` is
repaired the same way by the whole-turn pass.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.events.types import BeatSay, RenderRejected
from epistrel.core.views import audit_view
from epistrel.orchestrator.structured import progressive
from tests import multi_support as ms
from tests import perception_support as ps
from tests.auth_support import auth_settings
from tests.progressive_support import Probe
from tests.respond_support import body, respond, respond_client
from tests.story_support import WRITE
from tests.structured_turn_support import beat, structured_story, turn_report

pytestmark = pytest.mark.integration

WORDS = "Meet me by the well at midnight."
NODS = "Bo nods slowly."
STRANGER = "01JZZZZZZZZZZZZZZZZZZZZZZZ"
"""A well-formed character id the story does not hold."""


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


async def _story(client: Any, engine: AsyncEngine, delivery: str) -> tuple[str, dict[str, str]]:
    """Wren, Ada and Bo in the study, perception ``full``, per-character renders, under
    ``delivery``."""
    story, ids = await structured_story(client, "Wren", "Ada", "Bo")
    await ms.per_character(engine, story)
    await ps.perceive(engine, story, "full")
    study = await ps.place_entity(engine, story, "study")
    for name in ("Wren", "Ada", "Bo"):
        await ps.put(engine, story, ids[name], study)
    patched = await client.patch(
        f"/stories/{story}/settings", json={"delivery": delivery}, headers=WRITE
    )
    assert patched.status_code == 200, patched.text
    return story, ids


def _script(stub: Any) -> None:
    """Ada whispers to the stranger (beat 2); Bo nods (beat 3)."""
    stub.reset()
    ms.renders_for(
        stub,
        "Ada",
        ms.render(beat("say", WORDS, intent="sincere", whisper_to=[STRANGER])),
    )
    ms.renders_for(stub, "Bo", ms.render(beat("do", NODS)))


async def _play(client: Any, story: str, ids: dict[str, str]) -> None:
    answer = await respond(
        client,
        story,
        body(ids["Wren"], "Anything to tell me?", render_character_ids=[ids["Ada"], ids["Bo"]]),
    )
    assert answer.status_code == 200, answer.text


async def _assert_repaired(engine: AsyncEngine, story: str) -> None:
    """Ada's beat 2 is committed repaired at rung 1 (``cosmetic``), its whisper dropped, with a
    rung-1 ``render_rejected`` of the beat as rendered; the report lists the repair."""
    audit = await audit_view(engine, story)
    (said,) = [e.payload for e in audit if isinstance(e.payload, BeatSay)]
    assert said.text == WORDS
    assert said.repaired_from is not None
    assert (said.repaired_from.rung, said.repaired_from.repair_class) == (1, "cosmetic")
    whispered = (said.perception or {}).get("whisper_to") or []
    assert isinstance(whispered, list)
    assert STRANGER not in whispered
    rejected = [e.payload for e in audit if isinstance(e.payload, RenderRejected)]
    assert [(r.beat, r.attempt, r.rung, r.text) for r in rejected] == [(2, 0, 1, WORDS)]
    assert [(c["kind"], c["qualifier"]) for r in rejected for c in r.constraints] == [
        ("perception_qualifier", "whisper_to")
    ]
    report = await turn_report(engine, story)
    assert report["perception"]["qualifiers_repaired"] == [
        {
            "beat": 2,
            "kind": "whisper_to",
            "reason": "unknown_character",
            "character_id": STRANGER,
        }
    ]


async def test_m12_1209_progressive_primary_validated_at_settle(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _story(client, engine, "progressive")
        _script(stub)
        probe = Probe()
        with progressive.observe_settles(probe.observe):
            await _play(client, story, ids)
        await _assert_repaired(engine, story)
        # Repaired at Ada's settle: her settled part already carries the repair.
        (ada,) = [
            p for parts in probe.parts.values() for p in parts if p.character_id == ids["Ada"]
        ]
        assert [(int(b.beat), b.repaired_from) for b in ada.beats] == [(2, (1, "cosmetic"))]
        assert await probe.check(engine) == 2

        # The same case under whole: the whole-turn pass repairs it the same way.
        story, ids = await _story(client, engine, "whole")
        _script(stub)
        await _play(client, story, ids)
        await _assert_repaired(engine, story)
