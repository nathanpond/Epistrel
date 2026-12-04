"""A character joining a running story re-indexes only what it touches (#976; FR-ADMIN-6).

``core.erasure.index.reindex_story_subjects`` replaces the full ``reindex_story`` when a
character is added (``add_story_character``), an entity is modeled (``model_entity``), a render
introduces a character (``core.turns.beats``) or a turn models one (``modeling.model_all``).
Each test checks the complement that matters for erasure (NFR-PRIV): the incremental index is
exactly what a full re-index of the story gives (``index.rebuild`` finds nothing missing or
extra), including when the new name shares a word with an existing character, so that
character's parts change. The add's test also counts the matcher's scans: the add scans the
records for the new and changed subjects, not every subject against every record.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.erasure import index
from epistrel.core.erasure.matcher import Matcher
from epistrel.core.propositions import store
from tests.auth_support import auth_settings
from tests.event_support import rows
from tests.respond_support import body as respond_body
from tests.respond_support import respond, respond_client
from tests.story_support import WRITE, create, story_body
from tests.structured_turn_support import beat, render, structured_story

pytestmark = pytest.mark.integration

CAST = ("Ada", "Rosa Quenby", "Tom Hale", "Bea", "Cyrus", "Dottie", "Eliot", "Fay")
"""The player and seven others: Rosa's part "Quenby" is hers alone until Marisol Quenby
arrives."""
NEWCOMER = "Marisol Quenby"
NARRATIONS = ("Marisol waved from the gate.", "Quenby nodded once.", "Rosa laughed at the weather.")
"""The first names the newcomer before she exists; the second names Rosa by her part, which
the newcomer's surname takes from her; the third names Rosa by name."""
QUIET = 10
"""How many narrations naming nobody a story gets besides ``NARRATIONS`` (x4 stays within
one ingest's 50 events)."""


def quiet(count: int) -> tuple[str, ...]:
    return tuple(f"The kettle boiled, time number {n}." for n in range(count))


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@contextmanager
def scans(monkeypatch: pytest.MonkeyPatch) -> Iterator[Counter[tuple[str, ...]]]:
    """Count ``Matcher.mentions`` calls by the matcher's terms (one call scans one text for one
    subject)."""
    seen: Counter[tuple[str, ...]] = Counter()
    real = Matcher.mentions

    def counted(self: Matcher, value: str | None) -> Any:
        seen[self.terms] += 1
        return real(self, value)

    monkeypatch.setattr(Matcher, "mentions", counted)
    yield seen
    monkeypatch.setattr(Matcher, "mentions", real)


async def full_reindex_scans(
    engine: AsyncEngine, story: str, monkeypatch: pytest.MonkeyPatch
) -> Counter[tuple[str, ...]]:
    """What a full ``reindex_story`` of the story scans (rolled back)."""
    async with engine.connect() as conn:
        transaction = await conn.begin()
        with scans(monkeypatch) as seen:
            await index.reindex_story(conn, story)
        await transaction.rollback()
    return seen


async def assert_matches_full_reindex(engine: AsyncEngine, story: str) -> None:
    """The story's index is exactly what its records give with the cast as it is now."""
    async with engine.connect() as conn:
        found = await index.rebuild(conn, story)
    assert found.clean, (found.missing, found.extra)


async def narrate(
    client: Any, engine: AsyncEngine, story: str, quiet_count: int = QUIET
) -> dict[str, str]:
    """Ingest ``NARRATIONS`` and ``quiet_count`` narrations naming nobody; event ids by text."""
    events = [
        {"client_event_id": f"evt-{n}", "kind": "narration", "text": t}
        for n, t in enumerate((*NARRATIONS, *quiet(quiet_count)))
    ]
    done = await client.post(f"/stories/{story}/ingest", json={"events": events}, headers=WRITE)
    assert done.status_code in (200, 201), done.text
    found = await rows(
        engine,
        "SELECT id, payload->>'text' AS text FROM events WHERE story_id = :s "
        "AND payload->>'text' IS NOT NULL",
        s=story,
    )
    by_text = {str(r.text): str(r.id) for r in found}
    assert set(NARRATIONS) <= set(by_text), sorted(by_text)
    return by_text


async def named_in(engine: AsyncEngine, story: str, record_id: str) -> set[tuple[str, str]]:
    """``(subject_id, rule)`` of the character mentions the index holds for one event."""
    found = await rows(
        engine,
        "SELECT subject_id, rule FROM subject_references WHERE story_id = :s "
        "AND record_table = 'events' AND record_id = :r AND subject_kind = 'character' "
        "AND ref_kind = 'mentioned'",
        s=story,
        r=record_id,
    )
    return {(str(r.subject_id), str(r.rule)) for r in found}


async def character_id(engine: AsyncEngine, story: str, name: str) -> str:
    found = await rows(
        engine, "SELECT id FROM characters WHERE story_id = :s AND name = :n", s=story, n=name
    )
    assert len(found) == 1, name
    return str(found[0].id)


async def add_newcomer(
    client: Any, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch, quiet_count: int
) -> tuple[Counter[tuple[str, ...]], Counter[tuple[str, ...]]]:
    """A story of ``CAST`` with ``NARRATIONS`` and ``quiet_count`` quiet narrations, then
    Marisol Quenby added; checks what the add indexed and answers the matcher scans of a full
    re-index before the add and of the add itself."""
    created = await create(client, story_body(*CAST))
    story = created["story_id"]
    rosa = {c["name"]: c["id"] for c in created["characters"]}["Rosa Quenby"]
    events = await narrate(client, engine, story, quiet_count)
    assert (rosa, "part") in await named_in(engine, story, events[NARRATIONS[1]])
    await assert_matches_full_reindex(engine, story)
    full = await full_reindex_scans(engine, story, monkeypatch)

    with scans(monkeypatch) as seen:
        added = await client.post(
            f"/stories/{story}/characters",
            json={
                "name": NEWCOMER,
                "definition": "A courier.",
                "true_age": 40,
                "participation": {"role": "silent", "fixed": True},
            },
            headers=WRITE,
        )
    assert added.status_code == 201, added.text
    marisol = added.json()["id"]

    assert {s for s, _ in await named_in(engine, story, events[NARRATIONS[0]])} == {marisol}
    assert await named_in(engine, story, events[NARRATIONS[1]]) == set()
    assert {s for s, _ in await named_in(engine, story, events[NARRATIONS[2]])} == {rosa}
    for line in quiet(quiet_count):
        assert await named_in(engine, story, events[line]) == set()
    await assert_matches_full_reindex(engine, story)
    return full, seen


def of(found: Counter[tuple[str, ...]], name: str) -> int:
    """The scans of the subject whose terms hold ``name``."""
    return sum(n for terms, n in found.items() if name in terms)


async def test_an_added_character_reindexes_only_what_it_touches(
    stub_settings: Settings, engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Adding Marisol Quenby to a story where "Quenby" named Rosa Quenby: the narration naming
    Marisol before she existed now references her; the one naming "Quenby" no longer
    references Rosa (the word is shared now, so it is neither's part) nor Marisol; the one
    naming Rosa still does and never names Marisol; the quiet ones name nobody. The index then
    equals a full re-index. Scaling (the complement of #976's O(records x subjects)): in a
    story with four times the quiet records, a full re-index scans an unchanged character (Tom
    Hale) on every extra record, but the add scans him exactly as often as in the small story,
    and the add scans fewer texts in all than a full re-index."""
    async with respond_client(stub_settings, engine) as (client, _):
        full_small, add_small = await add_newcomer(client, engine, monkeypatch, QUIET)
        full_large, add_large = await add_newcomer(client, engine, monkeypatch, QUIET * 4)

    assert of(full_large, "Tom Hale") - of(full_small, "Tom Hale") >= QUIET * 3
    assert of(add_large, "Tom Hale") == of(add_small, "Tom Hale"), (add_small, add_large)
    assert of(add_large, "Tom Hale") < of(full_small, "Tom Hale")
    assert sum(add_large.values()) < sum(full_large.values()), (add_large, full_large)


async def test_a_modeled_entity_reindexes_to_the_full_result(
    stub_settings: Settings, engine: AsyncEngine
) -> None:
    """``model_entity`` (FR-EPI-9) on an entity named Marisol Quenby: the incremental index
    equals a full re-index, Rosa's part "Quenby" drops out and the earlier narration naming
    Marisol references her."""
    async with respond_client(stub_settings, engine) as (client, _):
        created = await create(client, story_body(*CAST))
        story = created["story_id"]
        rosa = {c["name"]: c["id"] for c in created["characters"]}["Rosa Quenby"]
        events = await narrate(client, engine, story)
        async with engine.begin() as conn:
            entity = await store.add_entity(conn, story, "person", NEWCOMER)
        modeled = await client.post(
            f"/stories/{story}/entities/{entity}/model", json={"true_age": 40}, headers=WRITE
        )
        assert modeled.status_code == 201, modeled.text

        assert {s for s, _ in await named_in(engine, story, events[NARRATIONS[0]])} == {str(entity)}
        assert await named_in(engine, story, events[NARRATIONS[1]]) == set()
        assert {s for s, _ in await named_in(engine, story, events[NARRATIONS[2]])} == {rosa}
        await assert_matches_full_reindex(engine, story)


async def test_an_introduced_character_reindexes_to_the_full_result(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """A structured render introducing Marisol Quenby (``core.turns.beats``): the incremental
    index equals a full re-index, and the narration that named "Quenby" no longer references
    Rosa Quenby."""
    async with respond_client(stub_settings, engine) as (client, lib):
        story, ids = await structured_story(client, "Wren", "Rosa Quenby")
        events = await narrate(client, engine, story)
        assert (ids["Rosa Quenby"], "part") in await named_in(engine, story, events[NARRATIONS[1]])
        lib.models.stub.script(
            "generation",
            [
                render(
                    beat("narration", "Marisol Quenby, a courier, stops beside the road."),
                    introduces=[{"name": NEWCOMER, "age": 40}],
                ),
                render(beat("do", "Rosa watches the road.")),
            ],
        )
        turn = await respond(client, story, respond_body(ids["Wren"], None, do="looks around"))
        assert turn.status_code == 200, turn.text
        marisol = await character_id(engine, story, NEWCOMER)

        assert {s for s, _ in await named_in(engine, story, events[NARRATIONS[0]])} == {marisol}
        assert await named_in(engine, story, events[NARRATIONS[1]]) == set()
        await assert_matches_full_reindex(engine, story)


async def test_a_turn_modeled_character_reindexes_to_the_full_result(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """A turn whose ``say`` addresses the person entity Marisol Quenby models her
    (``modeling.model_all``, lazy modeling by interaction): the incremental index equals a full
    re-index, and Rosa Quenby's part "Quenby" drops out."""
    from tests import modeling_support as ms

    async with respond_client(stub_settings, engine) as (client, lib):
        story, ids, _ = await ms.street(client, engine, "Wren", "Rosa Quenby")
        events = await narrate(client, engine, story)
        async with engine.begin() as conn:
            entity = await store.add_entity(conn, story, "person", NEWCOMER)
        lib.models.stub.script("generation", [render(beat("do", "Rosa waits."))])
        lib.models.stub.script("salience_detection", [ms.salient_characters()])
        turn = await respond(client, story, respond_body(ids["Wren"], f"Thanks, {NEWCOMER}."))
        assert turn.status_code == 200, turn.text
        assert await character_id(engine, story, NEWCOMER) == str(entity)

        assert await named_in(engine, story, events[NARRATIONS[1]]) == set()
        await assert_matches_full_reindex(engine, story)
