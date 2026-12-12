"""#1197 (#1178, ADR-263; FR-VERIFY-12, FR-VERIFY-13): a played structured turn denies a claim
whose argument its speaker cannot know, whatever the claim's wording.

``test_u_22__m12_what_a_speaker_cannot_know`` checks the rule through
``tests.detection_support.detect_turn``, which hands the verifier ``unknowable_of`` itself.
Here the turn is played through ``respond`` with the stub, so the rule reaches the verifier only
through the pipeline's own check.

Marcus holds "the spare key", a fact only he may read; the key is placed nowhere in the scene.
Maren's render says "The thing's in the tavern." with a declared claim placing the spare key
in the tavern: its words match no protected term, but its subject is an entity she cannot know,
so the claim is denied ``protected_content`` and repaired, and the line is never committed.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.propositions import store
from epistrel.core.propositions.model import Interval, Proposition
from epistrel.core.propositions.vocabulary import CORE_BY_NAME
from epistrel.core.visibility import Visibility
from tests import canon_support
from tests.auth_support import auth_settings
from tests.respond_support import body, respond, respond_client
from tests.structured_turn_support import (
    beat,
    claim,
    history,
    place,
    render,
    structured_story,
    turn_report,
)

pytestmark = pytest.mark.integration

HOLDS = CORE_BY_NAME["holds"].id
LINE = "The thing's in the tavern."
"""Maren's line: it names neither the key nor any protected form of it."""
REPAIRED = "I could not tell you where anything is."


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def _regenerations(stub: Any) -> list[Any]:
    return [c for c in stub.calls if c.purpose == "regeneration"]


async def test_m12_1197_unknowable_claim_in_a_played_turn(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """FR-VERIFY-12, FR-VERIFY-13: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren", "Marcus")
        async with engine.begin() as conn:
            spare = await store.add_entity(conn, story, "item", "the spare key")
        await place(engine, story, "the tavern")
        await canon_support.commit(
            engine,
            story,
            Proposition(
                subject_id=ids["Marcus"],
                predicate_id=HOLDS,
                object_id=spare,
                valid_time=Interval.of(0, None),
            ),
            visibility=Visibility(scope="characters", characters=(ids["Marcus"],)),
        )
        stub = epistrel.models.stub
        stub.reset()
        placed = claim("the spare key", "located_at", "the tavern")
        stub.script(
            "generation", [render(beat("say", LINE, intent="sincere", propositions=[placed]))]
        )
        stub.script("regeneration", [json.dumps({"text": REPAIRED})] * 4)
        response = await respond(
            client,
            story,
            body(ids["Wren"], "Seen anything?", render_character_ids=[ids["Maren"]]),
        )
        assert response.status_code == 200, response.text
        report = await turn_report(engine, story)
        items = await history(client, story, "omniscient")
        regenerations = _regenerations(stub)
    denied = report.get("verify", {}).get("denied", [])
    assert [d["reason"] for d in denied] == ["protected_content"], denied
    assert regenerations, "the denied claim is repaired"
    texts = [i["text"] for i in items]
    assert LINE not in texts
    assert REPAIRED in texts
