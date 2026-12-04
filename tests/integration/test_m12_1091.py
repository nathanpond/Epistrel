"""#1091: a cast member's first name is that character, never a new ``person``; played end to
end through ``respond`` on the stub adapter under per-character partitions (FR-EPI-9,
FR-PROP-6).

The real-model evidence: a host's tribe announcement ("Avery, Maya, Jared and Flynn, you are
…") had the salience step list each first name as a character, and lazy modeling minted "the
Avery", "the Flynn" … as new minor characters, because its name lookup only knew whole names
and aliases. Later claims then resolved to the phantoms (their bare name an explicit alias,
outranking the cast member's implicit first-name token) and repairs asked a rewrite to drop
"facts about the Flynn".

- ``test_a_first_name_is_the_cast_member``: the repro. Mara (the host, the render character)
  addresses "Avery and Flynn" by first name; salience lists "Avery" and "Flynn"; the
  extraction claims ``Avery located_at street``. No ``person`` entity and no ``characters`` row
  is added, and the claim's subject is Avery Quill's entity.
- ``test_a_shared_first_name_is_never_a_guess``: the complement. "Alex" is Alex Kim's and Alex
  Reyes's: modeling picks neither and mints no "the Alex" (the resolver's own ``ambiguous``
  for such a claim is pinned in ``tests/test_modeling.py``).
- ``test_a_new_name_is_still_modeled``: not over-suppressed. "a fisherman named Tom", with no
  cast member Tom, is still modeled as a new person.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from tests import modeling_support as ms
from tests.auth_support import auth_settings
from tests.detection_support import claims_answer
from tests.event_support import rows
from tests.respond_support import body, respond, respond_client
from tests.structured_turn_support import ages, beat, render, turn_report

pytestmark = pytest.mark.integration


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def _extracted(span: str, subject: str, predicate: str, obj: str | None) -> dict[str, Any]:
    return {
        "beat": 0,
        "span": span,
        "subject": subject,
        "predicate": predicate,
        "object": obj,
        "time": None,
        "polarity": "affirmed",
        "confidence": 1.0,
    }


async def _people(engine: AsyncEngine, story: str) -> dict[str, Any]:
    found = await rows(
        engine,
        "SELECT id, canonical_name, descriptors, created_by_operation_id FROM entities "
        "WHERE story_id = :s AND kind = 'person'",
        s=story,
    )
    return {str(r.canonical_name): r for r in found}


async def _subject_of(engine: AsyncEngine, report: dict[str, Any]) -> str:
    """The subject of the proposition the turn's one verdict rests on."""
    ((verdict,),) = (report["verify"]["verdicts"],)
    found = await rows(
        engine,
        "SELECT subject_id FROM propositions WHERE id = ANY(:ids)",
        ids=list(verdict["evidence_ids"]),
    )
    return str(found[0].subject_id)


async def _turn(
    client: Any,
    epistrel: Any,
    engine: AsyncEngine,
    story: str,
    ids: dict[str, str],
    text: str,
    salient: tuple[str, ...],
    *claims: dict[str, Any],
    kind: str = "say",
) -> dict[str, Any]:
    stub = epistrel.models.stub
    stub.reset()
    # The age repair answers only if modeling asks (a real candidate), after the render.
    stub.script("generation", [render(beat(kind, text)), ages(**{"the Tom": 52})])
    stub.script("salience_detection", [ms.salient_characters(*salient)])
    stub.script("extraction_backstop", [claims_answer(*claims)] * 5)
    response = await respond(
        client,
        story,
        body(ids["Wren"], "And then?", render_character_ids=[ids["Mara Vance"]]),
    )
    assert response.status_code == 200, response.text
    assert text in response.json()["message"]["text"]
    return await turn_report(engine, story)


async def test_a_first_name_is_the_cast_member(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids, _ = await ms.street(
            client, engine, "Wren", "Mara Vance", "Avery Quill", "Flynn Monroe"
        )
        before = await _people(engine, story)
        say = "Avery and Flynn, you are the reef tribe."
        report = await _turn(
            client,
            epistrel,
            engine,
            story,
            ids,
            say,
            ("Avery", "Flynn"),
            _extracted("Avery and Flynn", "Avery", "located_at", "street"),
        )
        after = await _people(engine, story)
        cast = await ms.characters_of(engine, story)
    assert set(after) == set(before), sorted(set(after) - set(before))
    assert set(cast) == {"Wren", "Mara Vance", "Avery Quill", "Flynn Monroe"}
    assert report["modeling"]["modeled"] == []
    (verdict,) = report["verify"]["verdicts"]
    assert verdict["kind"] == "supported", verdict
    assert await _subject_of(engine, report) == ids["Avery Quill"]


async def test_a_shared_first_name_is_never_a_guess(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids, _ = await ms.street(
            client, engine, "Wren", "Mara Vance", "Alex Kim", "Alex Reyes"
        )
        before = await _people(engine, story)
        report = await _turn(
            client,
            epistrel,
            engine,
            story,
            ids,
            "Alex, you are the reef tribe.",
            ("Alex",),
        )
        after = await _people(engine, story)
        cast = await ms.characters_of(engine, story)
    # Neither Alex is picked, and no "the Alex" is minted.
    assert set(after) == set(before), sorted(set(after) - set(before))
    assert set(cast) == {"Wren", "Mara Vance", "Alex Kim", "Alex Reyes"}
    assert report["modeling"] == {"modeled": [], "deferred": []}


async def test_a_new_name_is_still_modeled(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids, _ = await ms.street(
            client, engine, "Wren", "Mara Vance", "Avery Quill", "Flynn Monroe"
        )
        before = await _people(engine, story)
        report = await _turn(
            client,
            epistrel,
            engine,
            story,
            ids,
            "A fisherman named Tom mends his nets by the dock.",
            ("Tom",),
        )
        after = await _people(engine, story)
        cast = await ms.characters_of(engine, story)
    assert sorted(set(after) - set(before)) == ["the Tom"]
    assert "tom" in after["the Tom"].descriptors
    assert cast["the Tom"].weight == "minor"
    assert [m["trigger"] for m in report["modeling"]["modeled"]] == ["salience"]
