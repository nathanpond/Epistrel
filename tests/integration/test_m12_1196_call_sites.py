"""#1196 (#1112, ADR-236; FR-MULTI-3, FR-RESP-1, FR-RESP-13): the pipeline's call sites of a
progressive turn's settled-beat fixed overlay and of its forward-only audience filter.

Wren is the player; Ada and Bo are the primaries, in that order.

- ``test_m12_1196_settled_beat_is_fixed``: Ada pockets the brass key; Bo's knock owes a
  follow-up render, which narrates the key lying on the hall table (the author rule would make
  Ada's ``do`` an attempt). Under ``progressive`` Ada's beat had settled, so it is a fixed
  overlay: the narrator's beat is the one reconciled away (``earlier_beat``,
  ``canon_dropped``), Ada's beat is committed, answered and assembled into the message as she
  settled it, and canon has Ada holding the key, not the key in the hall; each settled part is
  its beats in the committed turn (``tests.progressive_support.Probe``). Complement: under
  ``whole`` the narrator wins (``author``) and Ada's beat is rewritten as an attempt.
- ``test_m12_1196_audience_filter_forward_only``: Wren is in the hall, Ada and Bo in the study
  next door through an open door (perception ``full``). Ada knocks on the desk (Wren hears it as
  an envelope); then Bo's beat declares a wall between the rooms. Under ``progressive`` Ada's
  part is filtered over the scene as it stood at her part, so the response's message for Wren
  and Wren's history keep the knock. Complement: under ``whole`` the turn is filtered as one,
  the later wall hides the earlier knock, and Wren's message is empty.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.propositions import registry, store
from epistrel.core.propositions.vocabulary import HOLDS, LOCATED_AT
from epistrel.orchestrator.structured import progressive
from tests import commit_support
from tests import effect_support as es
from tests import multi_support as ms
from tests import perception_support as ps
from tests.auth_support import auth_settings
from tests.event_support import rows
from tests.progressive_support import Probe
from tests.respond_support import body, respond, respond_client
from tests.story_support import READ, WRITE
from tests.structured_turn_support import beat, claim, structured_story, turn_report

pytestmark = pytest.mark.integration

POCKETS = "Ada slips the brass key into her pocket."
ATTEMPT = "Ada reaches for the brass key, but it is already gone."
KNOCK_TEXT = "Someone knocks at the door."
MAILMAN = "The mailman knocked at the door."
ON_THE_TABLE = "The brass key lies on the hall table."
SETTLE = "## Settle now"
KNOCKS = "Ada knocks on the desk."
SEALS = "Bo slides the oak panel across the doorway."
HEARD = "You hear a knock from the study"


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


async def _delivery(client: Any, story: str, delivery: str) -> None:
    patched = await client.patch(
        f"/stories/{story}/settings", json={"delivery": delivery}, headers=WRITE
    )
    assert patched.status_code == 200, patched.text


def _turn(ids: dict[str, str], say: str) -> dict[str, Any]:
    return body(ids["Wren"], say, render_character_ids=[ids["Ada"], ids["Bo"]])


def _texts(played: dict[str, Any]) -> dict[int, str]:
    return {b["beat"]: b["text"] for b in played["beats"] if str(b["kind"]).startswith("beat_")}


# -- the settled-beat fixed overlay ---------------------------------------------------------------


async def _key_story(
    client: Any, engine: AsyncEngine, delivery: str
) -> tuple[str, dict[str, str], str]:
    """Wren, Ada and Bo in the study, with the hall, the brass key and the knock fixture's
    ``door``, ``mailman`` and ``knocked_at``; its id, the character ids and the key's id."""
    story, ids = await structured_story(client, "Wren", "Ada", "Bo")
    await ms.per_character(engine, story)
    study = await ps.place_entity(engine, story, "study")
    await ps.place_entity(engine, story, "hall")
    for name in ("Wren", "Ada", "Bo"):
        await ps.put(engine, story, ids[name], study)
    async with engine.begin() as conn:
        key = await store.add_entity(conn, story, "item", "the brass key")
        await store.add_entity(conn, story, "item", "door")
        await store.add_entity(conn, story, "person", "mailman")
        await registry.auto_register(conn, story, "knocked_at")
    await _delivery(client, story, delivery)
    return story, ids, key


def _key_script(stub: Any) -> None:
    """Ada pockets the key (beat 2); Bo knocks (beat 3), which owes a follow-up; the follow-up
    narrates the mailman (beat 4) and the key on the hall table (beat 5)."""
    stub.reset()
    on_the_table = claim("the brass key", "located_at", "hall")
    stub.when(
        SETTLE,
        es.render(
            beat("narration", MAILMAN, propositions=[claim("mailman", "knocked_at", "door")]),
            beat("narration", ON_THE_TABLE, propositions=[on_the_table]),
        ),
        purpose="generation",
    )
    ms.renders_for(
        stub,
        "Ada",
        ms.render(beat("do", POCKETS, propositions=[claim("Ada", "holds", "the brass key")])),
    )
    ms.renders_for(stub, "Bo", ms.render(beat("do", KNOCK_TEXT)))
    stub.when(
        KNOCK_TEXT,
        commit_support.salience_answer((3, KNOCK_TEXT, commit_support.KNOCK)),
        purpose="salience_detection",
    )


async def _committed(engine: AsyncEngine, story: str) -> dict[int, str]:
    found = await rows(
        engine,
        "SELECT beat, payload->>'text' AS text FROM events WHERE story_id = :s "
        "AND type LIKE 'beat_%' AND beat > 1 ORDER BY beat",
        s=story,
    )
    return {int(r.beat): r.text for r in found}


async def _key_canon(engine: AsyncEngine, story: str, key: str) -> tuple[int, int]:
    """How many canon propositions have someone holding the key, and the key located at a
    place."""
    held = await rows(
        engine,
        "SELECT count(*) AS n FROM propositions "
        "WHERE story_id = :s AND predicate_id = :p AND object_id = :k",
        s=story,
        p=HOLDS,
        k=key,
    )
    placed = await rows(
        engine,
        "SELECT count(*) AS n FROM propositions "
        "WHERE story_id = :s AND predicate_id = :p AND subject_id = :k",
        s=story,
        p=LOCATED_AT,
        k=key,
    )
    return int(held[0].n), int(placed[0].n)


def _pairs(report: dict[str, Any]) -> list[tuple[int, int, str, str]]:
    return [
        (p["winner_beat"], p["loser_beat"], p["rule"], p["action"])
        for p in report["reconcile"]["pairs"]
    ]


async def test_m12_1196_settled_beat_is_fixed(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids, key = await _key_story(client, engine, "progressive")
        _key_script(stub)
        probe = Probe()
        with progressive.observe_settles(probe.observe):
            answer = await respond(client, story, _turn(ids, "Well?"))
        assert answer.status_code == 200, answer.text
        played = answer.json()
        report = await turn_report(engine, story)
        assert report["commit"]["follow_up"]["beats"] == [4, 5]
        # The narrator's beat is the one reconciled away; Ada's settled beat stands.
        assert _pairs(report) == [(2, 5, "earlier_beat", "canon_dropped")]
        expected = {2: POCKETS, 3: KNOCK_TEXT, 4: MAILMAN, 5: ON_THE_TABLE}
        assert _texts(played) == expected
        assert await _committed(engine, story) == expected
        assert POCKETS in played["message"]["text"]
        assert ATTEMPT not in played["message"]["text"]
        assert await _key_canon(engine, story, key) == (1, 0)
        assert await probe.check(engine) == 2

        # Complement: under whole the narrator wins and Ada's beat becomes an attempt.
        story, ids, key = await _key_story(client, engine, "whole")
        _key_script(stub)
        answer = await respond(client, story, _turn(ids, "Well?"))
        assert answer.status_code == 200, answer.text
        played = answer.json()
        assert _pairs(await turn_report(engine, story)) == [(5, 2, "author", "attempt")]
        expected = {2: ATTEMPT, 3: KNOCK_TEXT, 4: MAILMAN, 5: ON_THE_TABLE}
        assert _texts(played) == expected
        assert await _committed(engine, story) == expected
        assert ATTEMPT in played["message"]["text"]
        assert await _key_canon(engine, story, key) == (0, 1)


# -- the forward-only audience filter -------------------------------------------------------------


async def _hall_story(
    client: Any, engine: AsyncEngine, delivery: str
) -> tuple[str, dict[str, str]]:
    """Wren in the hall, Ada and Bo in the study, the rooms joined by an open door, perception
    ``full``."""
    story, ids = await structured_story(client, "Wren", "Ada", "Bo")
    await ms.per_character(engine, story)
    await ps.perceive(engine, story, "full")
    study = await ps.place_entity(engine, story, "study")
    hall = await ps.place_entity(engine, story, "hall")
    await ps.adjoin(engine, story, study, hall, "door_open")
    await ps.put(engine, story, ids["Wren"], hall)
    for name in ("Ada", "Bo"):
        await ps.put(engine, story, ids[name], study)
    await _delivery(client, story, delivery)
    return story, ids


def _hall_script(stub: Any) -> None:
    """Ada knocks on the desk (beat 2); Bo's beat (beat 3) declares a wall between the study
    and the hall."""
    stub.reset()
    ms.renders_for(stub, "Ada", ms.render(beat("do", KNOCKS)))
    wall = claim("study", "adjacent_to", "hall", qualifiers={"barrier": "wall"})
    ms.renders_for(stub, "Bo", ms.render(beat("do", SEALS, propositions=[wall])))


async def _wren_history(client: Any, story: str, ids: dict[str, str]) -> list[str]:
    found = await client.get(
        f"/stories/{story}/history",
        params={"viewpoint": f"character:{ids['Wren']}"},
        headers=READ,
    )
    assert found.status_code == 200, found.text
    return [str(i.get("text")) for i in found.json()["items"] if i["turn"] == 1]


async def test_m12_1196_audience_filter_forward_only(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _hall_story(client, engine, "progressive")
        _hall_script(stub)
        answer = await respond(client, story, _turn(ids, "Anyone there?"))
        assert answer.status_code == 200, answer.text
        played = answer.json()
        assert played["output_viewpoint"] == f"character:{ids['Wren']}"
        assert played["audience_filter"] == "full"
        # The later wall does not re-filter Ada's earlier part: Wren heard the knock.
        assert HEARD in played["message"]["text"]
        assert KNOCKS not in played["message"]["text"]
        assert SEALS not in played["message"]["text"]
        assert any(HEARD in t for t in await _wren_history(client, story, ids))

        # Complement: filtered as one whole turn, the later wall hides the earlier knock.
        story, ids = await _hall_story(client, engine, "whole")
        _hall_script(stub)
        answer = await respond(client, story, _turn(ids, "Anyone there?"))
        assert answer.status_code == 200, answer.text
        played = answer.json()
        assert played["audience_filter"] == "full"
        assert played["message"]["text"] == ""
        assert not any(HEARD in t for t in await _wren_history(client, story, ids))
