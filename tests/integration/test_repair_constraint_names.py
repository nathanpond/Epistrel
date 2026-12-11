"""#1024 (FR-REPAIR-1: "regenerate under corrected constraints"): a regeneration's
``do_not_assert`` constraint names every entity in the contradicted claim, including a place
the turn itself introduced (minted by ``core.verify.introduce``, not yet an entity row), and
never by its id. Played end to end with the stub adapter over #144's key room: Bobby is in the
study, and Jenni says he is in the cellar.

#1194: the same holds under every delivery: ``whole``, progressive with no early delivery
(``off``), ``lead`` and ``stream`` (where the first beat's early extraction mints the cellar and
its claims are the whole render's even when the lead stops), and the minted place is written
the same way under each.

No part marker: FR-REPAIR-1's part is I-12's (M4); this guards a defect found in M12.
"""

from __future__ import annotations

import re
from contextlib import AbstractContextManager, nullcontext

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator.structured import progressive
from tests import multi_support as ms
from tests import perception_support as ps
from tests.auth_support import auth_settings
from tests.event_support import rows
from tests.fixtures.key_room import key_room
from tests.progressive_support import forced_progressive
from tests.respond_support import body, respond, respond_client
from tests.structured_turn_support import beat, claim

pytestmark = pytest.mark.integration

ULID = re.compile(r"\b[0-9A-HJKMNP-TV-Z]{26}\b")
CELLAR = "Do not assert that Bobby located_at the cellar."


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


DELIVERIES = ("whole", "off", progressive.LEAD, progressive.STREAM)


def _delivery(monkeypatch: pytest.MonkeyPatch, delivery: str) -> AbstractContextManager[object]:
    """``whole`` runs the story's own delivery; the others force a progressive turn (#1194)."""
    if delivery == "whole":
        return nullcontext()
    early = None if delivery == "off" else delivery
    return forced_progressive(monkeypatch, early=early)


@pytest.mark.parametrize("delivery", DELIVERIES)
@pytest.mark.parametrize("placed", [False, True], ids=["introduced", "placed"])
async def test_regeneration_constraint_names_the_place(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    placed: bool,
    delivery: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The cellar is a place the turn introduces (``introduced``; before #1024 the constraint
    read "Bobby located_at <its id>") or one already placed (``placed``, the complement): the
    regeneration's constraints name it, and no constraint line carries an id, under every
    delivery (#1194). The cellar is an entity row only when it was placed: the repaired claim
    was the only one naming the introduced place."""
    with _delivery(monkeypatch, delivery):
        story_id = await _played(stub_settings, engine, placed=placed)
    cellars = await rows(
        engine,
        "SELECT id FROM entities WHERE story_id = :s AND canonical_name = 'the cellar'",
        s=story_id,
    )
    assert len(cellars) == (1 if placed else 0), cellars


async def _played(stub_settings: Settings, engine: AsyncEngine, *, placed: bool) -> str:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        room = await key_room(client, engine)
        if placed:
            await ps.place_entity(engine, room.story_id, "the cellar")
        stub.reset()
        said = beat(
            "say",
            "Bobby is in the cellar.",
            intent="sincere",
            propositions=[claim("Bobby", "located_at", "the cellar")],
        )
        ms.renders_for(stub, "Jenni", ms.render(said))
        answer = await respond(
            client,
            room.story_id,
            body(room.cal, "Where is Bobby?", render_character_ids=[room.jenni]),
        )
        assert answer.status_code == 200, answer.text
        (prompt,) = [
            "\n".join(m.content for m in c.messages)
            for c in stub.calls
            if c.purpose == "regeneration"
        ]
        constraints = [line for line in prompt.splitlines() if line.startswith("- Do not")]
        assert f"- {CELLAR}" in constraints, constraints
        assert not [line for line in constraints if ULID.search(line)], constraints
        return room.story_id
