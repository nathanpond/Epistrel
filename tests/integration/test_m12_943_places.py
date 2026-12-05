"""#943 (ADR-228): places and placements a consumer sets with no model call, in a blank story
(FR-ADMIN-1, FR-TURN-9, FR-STORE-31, FR-PROP-6).

- ``test_places_at_genesis``: ``POST /stories`` with ``places`` makes one ``place`` entity each,
  answered in request order and recorded on ``story_created``; a repeated name, or a cast
  member's, is 422 and creates nothing.
- ``test_create_place``: ``POST /stories/{id}/places`` makes a place at the next inter-turn slot
  (``place_defined``, the revision bumped); an ``Idempotency-Key`` retry answers the stored
  result and makes no second place; a duplicate name is 422; an unknown story is 404 and an
  unauthenticated call 401.
- ``test_set_placement``: ``PUT /stories/{id}/characters/{cid}/placement`` writes an author
  ``located_at`` fact at the slot's position; a move supersedes the previous placement from that
  position only (its projection row is closed at ``N⁺k``, never position-less). Refusals: a
  character not in the cast 404, an unknown place or a non-place entity 422, a Lite story 409
  ``module_off``; none writes a fact.
- ``test_a_move_routes_from_the_next_turn``: two places, everyone at A; turn 1's line reaches
  Bobby; Bobby moves to B between turns; turn 2's line does not reach him. The complement: a
  history read of turn 1 from Bobby's viewpoint still routes it against A (he perceived it).
- ``test_no_model_call``: none of the three paths makes a model call (the stub records none).
- ``test_place_names_resolve_to_the_place``: "Reef Camp", "the reef camp" and "the camp"
  resolve to the place entity, and the turn's minting (``Introductions``) is never asked for
  them; a name the story has no place for still mints.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.resolution.context import load_index
from epistrel.core.resolution.entities import ResolutionContext, resolve_reference
from epistrel.core.verify.introduce import Introductions
from tests import perception_support as ps
from tests.auth_support import auth_settings
from tests.event_support import rows
from tests.respond_support import body, respond, respond_client
from tests.story_support import WRITE, create, story_body
from tests.structured_turn_support import LOCATED_AT, beat, history, render, structured_story

pytestmark = pytest.mark.integration

PLACES = [{"name": "Reef Camp", "descriptors": ["beach"]}, {"name": "Jungle Hut"}]


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


async def _entities(engine: AsyncEngine, story: str) -> list[Any]:
    return await rows(
        engine,
        "SELECT id, kind, canonical_name, descriptors FROM entities WHERE story_id = :s "
        "AND kind = 'place' ORDER BY canonical_name",
        s=story,
    )


async def _placement_facts(engine: AsyncEngine, story: str, character: str) -> list[Any]:
    return await rows(
        engine,
        "SELECT id, narrative_turn, slot_k, tx_to, superseded_by, provenance, authority "
        "FROM facts WHERE story_id = :s AND subject_id = :c AND predicate_id = :p "
        "ORDER BY tx_from, id",
        s=story,
        c=character,
        p=LOCATED_AT,
    )


async def _place(client: Any, story: str, name: str, **headers: str) -> Any:
    return await client.post(
        f"/stories/{story}/places", json={"name": name}, headers={**WRITE, **headers}
    )


async def _put(client: Any, story: str, character: str, place: str) -> Any:
    return await client.put(
        f"/stories/{story}/characters/{character}/placement",
        json={"place_id": place},
        headers=WRITE,
    )


def _error(response: Any) -> dict[str, Any]:
    found: dict[str, Any] = response.json()["error"]
    return found


async def test_places_at_genesis(stub_settings: Settings, engine: AsyncEngine) -> None:
    async with respond_client(stub_settings, engine) as (client, _):
        created = await create(client, story_body("Wren", "Jenni", places=PLACES))
        story = created["story_id"]
        assert [p["name"] for p in created["places"]] == ["Reef Camp", "Jungle Hut"]
        found = {r.canonical_name: r for r in await _entities(engine, story)}
        assert [found[p["name"]].id for p in created["places"]] == [
            p["id"] for p in created["places"]
        ]
        assert {"reef", "camp", "beach"} <= set(found["Reef Camp"].descriptors)
        (genesis,) = await rows(
            engine,
            "SELECT payload FROM events WHERE story_id = :s AND type = 'story_created'",
            s=story,
        )
        assert genesis.payload["places"] == created["places"]

        # Complement: no places, no ``places`` on the event and none in the story.
        bare = await create(client, story_body("Wren", "Jenni"))
        assert bare["places"] == []
        assert await _entities(engine, bare["story_id"]) == []

        # A repeated name (ignoring case), or a cast member's, is 422 and creates nothing.
        before = await rows(engine, "SELECT count(*) AS n FROM stories")
        for places, index in (
            ([{"name": "Reef Camp"}, {"name": "reef camp"}], 1),
            ([{"name": "Jenni"}], 0),
        ):
            refused = await client.post(
                "/stories", json=story_body("Wren", "Jenni", places=places), headers=WRITE
            )
            assert refused.status_code == 422, refused.text
            assert _error(refused)["details"]["field"] == f"body.places[{index}].name"
            assert _error(refused)["details"]["reason"] == "duplicate"
        assert await rows(engine, "SELECT count(*) AS n FROM stories") == before


async def test_create_place(stub_settings: Settings, engine: AsyncEngine) -> None:
    async with respond_client(stub_settings, engine) as (client, _):
        story, _ = await structured_story(client, "Wren", "Jenni")
        made = await _place(client, story, "Reef Camp", **{"Idempotency-Key": "place-943-a"})
        assert made.status_code == 201, made.text
        place = made.json()
        assert made.headers["Location"] == f"/stories/{story}/entities/{place['id']}/profile"
        assert place["name"] == "Reef Camp"
        assert place["position"]["turn"] == 0
        assert place["position"]["slot_k"] >= 1
        (entity,) = await _entities(engine, story)
        assert (entity.id, entity.kind) == (place["id"], "place")
        (event,) = await rows(
            engine,
            "SELECT e.payload, o.kind, o.slot_k FROM events e JOIN operations o "
            "ON o.operation_id = e.operation_id WHERE e.story_id = :s AND e.type = 'place_defined'",
            s=story,
        )
        assert event.payload == {"entity_id": place["id"], "name": "Reef Camp"}
        assert (event.kind, event.slot_k) == ("inter_turn", place["position"]["slot_k"])

        # The same key: the stored answer, no second place and no new revision.
        again = await _place(client, story, "Reef Camp", **{"Idempotency-Key": "place-943-a"})
        assert again.status_code == 201, again.text
        assert again.headers.get("Idempotent-Replay") == "true"
        assert again.json()["id"] == place["id"]
        assert again.json()["timeline_revision"] == place["timeline_revision"]
        assert len(await _entities(engine, story)) == 1
        # The same key with another body is a conflict, never a second place.
        other = await _place(client, story, "Jungle Hut", **{"Idempotency-Key": "place-943-a"})
        assert other.status_code == 409, other.text
        assert len(await _entities(engine, story)) == 1

        # A name the story has (a place's, ignoring case, or a character's) is 422.
        for name in ("reef camp", "Jenni"):
            refused = await _place(client, story, name)
            assert refused.status_code == 422, refused.text
            assert _error(refused)["details"]["reason"] == "duplicate"
        assert len(await _entities(engine, story)) == 1

        unknown = await _place(client, "01J9Z8Q4N5V6W7X8Y9Z0A1B2C9", "Somewhere")
        assert unknown.status_code == 404, unknown.text
        anonymous = await client.post(f"/stories/{story}/places", json={"name": "Nowhere"})
        assert anonymous.status_code == 401, anonymous.text


async def test_set_placement(stub_settings: Settings, engine: AsyncEngine) -> None:
    async with respond_client(stub_settings, engine) as (client, _):
        story, ids = await structured_story(client, "Wren", "Jenni", places=PLACES)
        places = await _ids_of_places(story, engine)
        jenni = ids["Jenni"]

        first = await _put(client, story, jenni, places["Reef Camp"])
        assert first.status_code == 200, first.text
        placed = first.json()
        assert placed["superseded"] == []
        moved = await _put(client, story, jenni, places["Jungle Hut"])
        assert moved.status_code == 200, moved.text
        second = moved.json()
        assert second["superseded"] == [placed["fact_id"]]
        assert second["timeline_revision"] > placed["timeline_revision"]
        assert second["position"]["slot_k"] > placed["position"]["slot_k"]

        facts = await _placement_facts(engine, story, jenni)
        assert [(f.id, f.narrative_turn, f.slot_k) for f in facts] == [
            (placed["fact_id"], 0, placed["position"]["slot_k"]),
            (second["fact_id"], 0, second["position"]["slot_k"]),
        ]
        assert {(f.provenance, f.authority) for f in facts} == {("author", "author")}
        assert facts[0].superseded_by == second["fact_id"]
        # The old row is closed at the move's slot, not at every position.
        (old,) = await rows(
            engine,
            "SELECT closed_by_fact_id, closed_turn, closed_slot FROM placement "
            "WHERE story_id = :s AND source_fact_id = :f",
            s=story,
            f=placed["fact_id"],
        )
        assert (old.closed_by_fact_id, old.closed_turn, old.closed_slot) == (
            second["fact_id"],
            0,
            second["position"]["slot_k"],
        )

        # Refusals write no fact.
        unknown_character = await _put(
            client, story, "01J9Z8Q4N5V6W7X8Y9Z0A1B2C9", places["Reef Camp"]
        )
        assert unknown_character.status_code == 404, unknown_character.text
        unknown_place = await _put(client, story, jenni, "01J9Z8Q4N5V6W7X8Y9Z0A1B2C9")
        assert unknown_place.status_code == 422, unknown_place.text
        assert _error(unknown_place)["details"]["reason"] == "unknown_place"
        not_a_place = await _put(client, story, jenni, ids["Wren"])
        assert not_a_place.status_code == 422, not_a_place.text
        assert _error(not_a_place)["details"]["reason"] == "not_a_place"
        assert len(await _placement_facts(engine, story, jenni)) == 2

        # A Lite story keeps no canon: 409 ``module_off``.
        lite = await create(client, story_body("Wren", "Jenni", places=PLACES))
        lite_jenni = next(c["id"] for c in lite["characters"] if c["name"] == "Jenni")
        refused = await _put(client, lite["story_id"], lite_jenni, lite["places"][0]["id"])
        assert refused.status_code == 409, refused.text
        assert _error(refused)["code"] == "module_off"


async def _ids_of_places(story: str, engine: AsyncEngine) -> dict[str, str]:
    return {r.canonical_name: str(r.id) for r in await _entities(engine, story)}


async def test_a_move_routes_from_the_next_turn(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    first_line = "The tide is coming in early tonight."
    second_line = "The hut roof leaks when it rains."
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Jenni", "Bobby", places=PLACES)
        try:
            await ps.perceive(engine, story, "co_location")
            places = await _ids_of_places(story, engine)
            for name in ("Wren", "Jenni", "Bobby"):
                placed = await _put(client, story, ids[name], places["Reef Camp"])
                assert placed.status_code == 200, placed.text

            stub = epistrel.models.stub
            stub.script("generation", [render(beat("say", first_line, intent="sincere"))])
            turn1 = await respond(
                client, story, body(ids["Wren"], "What's new?", render_character_ids=[ids["Jenni"]])
            )
            assert turn1.status_code == 200, turn1.text

            moved = await _put(client, story, ids["Bobby"], places["Jungle Hut"])
            assert moved.status_code == 200, moved.text
            assert moved.json()["position"]["turn"] == 1

            stub.script("generation", [render(beat("say", second_line, intent="sincere"))])
            turn2 = await respond(
                client, story, body(ids["Wren"], "And?", render_character_ids=[ids["Jenni"]])
            )
            assert turn2.status_code == 200, turn2.text

            bobby = await history(client, story, f"character:{ids['Bobby']}")
            texts = " ".join(str(i.get("text")) for i in bobby)
            # Turn 1 is still routed against the camp (he was there), turn 2 against the hut.
            assert first_line in texts
            assert second_line not in texts
            # Complement: Jenni, still at the camp, perceived both.
            jenni = " ".join(
                str(i.get("text"))
                for i in await history(client, story, f"character:{ids['Jenni']}")
            )
            assert first_line in jenni
            assert second_line in jenni
            # The routed memories agree: Bobby's partition holds turn 1's line only.
            held = [m.text for m in await ps.memories_of(engine, story, ids["Bobby"])]
            assert any(first_line in t for t in held)
            assert not any(second_line in t for t in held)
        finally:
            await ps.forget_perception(engine)


async def test_no_model_call(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await structured_story(client, "Wren", "Jenni", places=PLACES)
        stub.reset()
        made = await _place(client, story, "Lagoon")
        assert made.status_code == 201, made.text
        placed = await _put(client, story, ids["Jenni"], made.json()["id"])
        assert placed.status_code == 200, placed.text
        assert stub.calls == []
        created = await client.post(
            "/stories", json=story_body("Ann", "Bob", places=PLACES), headers=WRITE
        )
        assert created.status_code == 201, created.text
        # The genesis gate is the characters' (FR-GUARD-10); the places add no call to it.
        genesis_calls = len(stub.calls)
        stub.reset()
        await create(client, story_body("Ann", "Bob"))
        assert len(stub.calls) == genesis_calls
        # Complement: the stub does record calls (a turn makes at least one).
        stub.reset()
        stub.script("generation", [render(beat("say", "Hello.", intent="sincere"))])
        turn = await respond(
            client, story, body(ids["Wren"], "Hi.", render_character_ids=[ids["Jenni"]])
        )
        assert turn.status_code == 200, turn.text
        assert stub.calls != []


async def test_place_names_resolve_to_the_place(
    stub_settings: Settings, engine: AsyncEngine
) -> None:
    async with respond_client(stub_settings, engine) as (client, _):
        created = await create(client, story_body("Wren", "Jenni", places=PLACES))
        story = created["story_id"]
        made = await _place(client, story, "Old Lighthouse")
        assert made.status_code == 201, made.text
        camp, hut = (p["id"] for p in created["places"])
        async with engine.connect() as conn:
            index = await load_index(conn, story)
        context = ResolutionContext(index)
        for phrase, wanted in (
            ("Reef Camp", camp),
            ("the reef camp", camp),
            ("the camp", camp),
            ("the beach", camp),
            ("Jungle Hut", hut),
            ("the hut", hut),
            ("the old lighthouse", made.json()["id"]),
        ):
            mention = resolve_reference(phrase, "narrator", context)
            assert mention.entity_id == wanted, (phrase, mention)
        # Complement: a place the story lacks resolves to nothing, so a turn mints it.
        missing = resolve_reference("the waterfall", "narrator", context)
        assert missing.entity_id is None
        detail = missing.reason.detail if missing.reason is not None else None
        assert Introductions().resolve("the waterfall", "place", str(detail), "narrator")
