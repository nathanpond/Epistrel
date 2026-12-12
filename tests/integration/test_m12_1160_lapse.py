"""Scene objects lapse by importance (#1160, FR-VERIFY-16, ADR-255).

Played through structured (M4) turns with the stub adapter. The world clock is off, so the
stand-in gives each turn ten story minutes (``STORY_MINUTES_PER_TURN``): with
``object_lapse_minutes`` at 60 the next turn is inside the window, at 10 it is past it.

- The dishwasher case: a minted tray Maren holds; inside the window a later claim that she does
  not hold it is still contradicted and repaired; past the window, or once the scene has moved
  elsewhere, "the tray" names nothing tracked, so a fresh tray is minted and the claim is novel.
  The old tray and its fact stay (invariant 6).
- A new fact about the tray restarts its window, and so does a claim that only restates canon
  (``supported``); a rewind drops such a restatement with its turn.
- A named or owned object never lapses, nor one a pending directive names, nor one an open
  plot thread (a salient open thunk) names (#1221, ADR-274); a resolved or background thunk
  keeps nothing.
- A rewind computes lapse from its own timeline: with the minting turn truncated, the tray's
  facts are not current, so it lapses.
- A declared indefinite object mints ("Maren polishes a lantern" → "the lantern").
- A lapse decision's reads are revalidated at commit (``lapse.recheck``).

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.commit import lifecycle
from epistrel.core.commit.sketch import ThunkSketch
from epistrel.core.enums import OpenSlot, OperationKind
from epistrel.core.propositions.model import Interval, Proposition
from epistrel.core.propositions.vocabulary import LOCATED_AT, OWNS
from epistrel.core.readset import KeyedLookup, StructuredReadSet
from epistrel.core.resolution import lapse
from epistrel.core.resolution.context import load_index, load_time_basis
from tests import canon_support
from tests import perception_support as ps
from tests.auth_support import auth_settings
from tests.canon_support import commit
from tests.detection_support import claims_answer
from tests.event_support import rows
from tests.respond_support import body, respond, respond_client
from tests.story_support import WRITE
from tests.structured_turn_support import beat, claim, render, structured_story, turn_report

pytestmark = pytest.mark.integration

FIRST = "Maren holds the tray."
LATER = "Maren shrugs at the tray."


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def extracted(span: str, subject: str, predicate: str, obj: str | None, **more: Any) -> Any:
    return {
        "beat": 0,
        "span": span,
        "subject": subject,
        "predicate": predicate,
        "object": obj,
        "time": None,
        "polarity": "affirmed",
        "confidence": 1.0,
        **more,
    }


HOLDS = extracted("holds the tray", "Maren", "holds", "the_tray")
NOT_HOLDING = extracted("shrugs at the tray", "Maren", "holds", "the tray", polarity="negated")


async def _turn(
    client: Any,
    stub: Any,
    story: str,
    player: str,
    text: str,
    *claims: dict[str, Any],
    propositions: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    stub.reset()
    stub.script("generation", [render(beat("do", text, propositions=propositions or []))])
    stub.script("extraction_backstop", [claims_answer(*claims)])
    response = await respond(client, story, body(player, "And then?"))
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()
    return found


async def _window(client: Any, story: str, minutes: int) -> None:
    answer = await client.patch(
        f"/stories/{story}/settings", json={"object_lapse_minutes": minutes}, headers=WRITE
    )
    assert answer.status_code == 200, answer.text


async def trays(engine: AsyncEngine, story: str) -> list[Any]:
    return await rows(
        engine,
        "SELECT id, kind, minted FROM entities WHERE story_id = :s "
        "AND lower(canonical_name) = 'the tray' ORDER BY id",
        s=story,
    )


async def _verdict(engine: AsyncEngine, story: str) -> tuple[str, Any]:
    report = await turn_report(engine, story)
    kinds = [v["kind"] for v in report["verify"]["verdicts"]]
    return ("contradicted" if "contradicted" in kinds else kinds[0]), report


async def _minted_tray(client: Any, engine: AsyncEngine, stub: Any, story: str, wren: str) -> str:
    await _turn(client, stub, story, wren, FIRST, HOLDS)
    (tray,) = await trays(engine, story)
    assert (tray.kind, tray.minted) == ("item", True)
    return str(tray.id)


async def test_inside_the_window_a_later_claim_is_still_contradicted(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        tray = await _minted_tray(client, engine, stub, story, ids["Wren"])
        await _turn(client, stub, story, ids["Wren"], LATER, NOT_HOLDING)
        kind, report = await _verdict(engine, story)
        assert kind == "contradicted"
        assert report["repairs"]
        assert [str(t.id) for t in await trays(engine, story)] == [tray]


async def test_past_the_window_the_tray_is_fresh(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        tray = await _minted_tray(client, engine, stub, story, ids["Wren"])
        await _window(client, story, 10)
        played = await _turn(client, stub, story, ids["Wren"], LATER, NOT_HOLDING)
        kind, report = await _verdict(engine, story)
        assert kind == "novel"
        assert "repairs" not in report
        assert played["message"]["text"] == f"*{LATER}*"
        found = [str(t.id) for t in await trays(engine, story)]
        assert len(found) == 2  # a fresh tray
        assert tray in found  # and the old one stays
        held = await rows(
            engine,
            "SELECT f.id FROM facts f JOIN propositions p ON p.id = f.proposition_id "
            "WHERE f.story_id = :s AND p.object_id = :t AND f.tx_to IS NULL",
            s=story,
            t=tray,
        )
        assert held  # the old tray's fact is still the record (invariant 6)


async def test_once_the_scene_has_moved_the_tray_is_fresh(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Inside the window, but nobody present is at the place where the tray was last
    mentioned: the scene ended, so it lapsed."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        kitchen = await ps.place_entity(engine, story, "the kitchen")
        yard = await ps.place_entity(engine, story, "the yard")
        for who in ("Wren", "Maren"):
            await ps.put(engine, story, ids[who], kitchen)
        tray = await _minted_tray(client, engine, stub, story, ids["Wren"])
        async with engine.connect() as conn:
            basis = await load_time_basis(conn, story)
        head = int((await rows(engine, "SELECT next_turn_index n FROM stories WHERE id = :s",
                               s=story))[0].n)  # fmt: skip
        for who in ("Wren", "Maren"):
            await _move(engine, story, ids[who], yard, basis.at((head, 0)))
        await _turn(client, stub, story, ids["Wren"], LATER, NOT_HOLDING)
        kind, _ = await _verdict(engine, story)
        assert kind == "novel"
        assert len(await trays(engine, story)) == 2
        assert tray in [str(t.id) for t in await trays(engine, story)]


async def _move(engine: AsyncEngine, story: str, who: str, place: str, minute: int) -> None:
    await commit(
        engine,
        story,
        Proposition(
            subject_id=who,
            predicate_id=LOCATED_AT,
            object_id=place,
            valid_time=Interval.of(minute, None),
        ),
        kind=OperationKind.CONTROL,
        provenance="author",
    )


async def test_a_new_fact_restarts_the_window(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Window 15: a turn later (10 minutes) Maren polishes the tray, a new fact about it; a turn
    after that (20 minutes after the first mention, 10 after the last) it is still tracked."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        await _window(client, story, 15)
        tray = await _minted_tray(client, engine, stub, story, ids["Wren"])
        text = "Maren polishes the tray."
        await _turn(
            client,
            stub,
            story,
            ids["Wren"],
            text,
            propositions=[claim("Maren", "polishes", "the tray")],
        )
        assert [str(t.id) for t in await trays(engine, story)] == [tray]
        await _turn(client, stub, story, ids["Wren"], LATER, NOT_HOLDING)
        kind, _ = await _verdict(engine, story)
        assert kind == "contradicted"
        assert [str(t.id) for t in await trays(engine, story)] == [tray]


async def test_without_a_new_fact_the_window_passes(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """The complement: window 15, a turn with nothing about the tray, then the claim (20
    minutes after the last mention) is novel about a fresh tray."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        await _window(client, story, 15)
        await _minted_tray(client, engine, stub, story, ids["Wren"])
        await _turn(client, stub, story, ids["Wren"], "Maren hums.")
        await _turn(client, stub, story, ids["Wren"], LATER, NOT_HOLDING)
        kind, _ = await _verdict(engine, story)
        assert kind == "novel"
        assert len(await trays(engine, story)) == 2


async def _restate(client: Any, engine: AsyncEngine, stub: Any, story: str, wren: str) -> None:
    """A turn whose only claim repeats canon: Maren still holds the tray (``supported``)."""
    await _turn(client, stub, story, wren, FIRST, HOLDS)
    kind, _ = await _verdict(engine, story)
    assert kind == "supported"


async def test_a_restated_claim_restarts_the_window(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Window 15: the tray's only fact is three turns (30 minutes) old, but each turn since
    restated it (``supported``, no new fact), so it is still tracked: the denial is
    contradicted and no fresh tray is minted."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        await _window(client, story, 15)
        tray = await _minted_tray(client, engine, stub, story, ids["Wren"])
        for _ in range(3):
            await _restate(client, engine, stub, story, ids["Wren"])
        facts = await rows(
            engine,
            "SELECT f.id FROM facts f JOIN propositions p ON p.id = f.proposition_id "
            "WHERE f.story_id = :s AND p.object_id = :t",
            s=story,
            t=tray,
        )
        assert len(facts) == 1  # restating wrote nothing

        # The decision reads the restating turns through the read set, and the commit-time
        # re-check sees them leave the timeline.
        head = int((await rows(engine, "SELECT next_turn_index n FROM stories WHERE id = :s",
                               s=story))[0].n)  # fmt: skip
        read_set = StructuredReadSet()
        read_set.start_attempt()
        async with engine.connect() as conn:
            index = await load_index(conn, story)
            gone = await lapse.lapsed(
                conn, story, index, position=(head, 0), lookup=KeyedLookup(conn, read_set)
            )
        assert tray not in gone
        assert any(t == "operations" for t, _ in read_set.retrieved)
        op = _Op(read_set)
        async with engine.connect() as conn:
            assert await lapse.recheck(conn, op)  # type: ignore[arg-type]
        last = await rows(
            engine,
            "SELECT operation_id FROM operations WHERE story_id = :s AND kind = 'turn' "
            "AND status = 'committed' ORDER BY narrative_turn DESC LIMIT 1",
            s=story,
        )
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE operations SET membership = 'dormant' WHERE operation_id = :o"),
                {"o": last[0].operation_id},
            )
        async with engine.connect() as conn:
            assert not await lapse.recheck(conn, op)  # type: ignore[arg-type]
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE operations SET membership = 'active' WHERE operation_id = :o"),
                {"o": last[0].operation_id},
            )

        await _turn(client, stub, story, ids["Wren"], LATER, NOT_HOLDING)
        kind, _ = await _verdict(engine, story)
        assert kind == "contradicted"
        assert [str(t.id) for t in await trays(engine, story)] == [tray]


async def test_a_fork_keeps_its_restatements(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Window 15: forked after three restating turns, the fork's copied turns restate its own
    tray (ids remapped), so there too the denial is contradicted and nothing new is minted."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        await _window(client, story, 15)
        await _minted_tray(client, engine, stub, story, ids["Wren"])
        for _ in range(3):
            await _restate(client, engine, stub, story, ids["Wren"])
        head = int((await rows(engine, "SELECT next_turn_index n FROM stories WHERE id = :s",
                               s=story))[0].n) - 1  # fmt: skip
        fork = await client.post(f"/stories/{story}/fork", json={"at_turn": head}, headers=WRITE)
        assert fork.status_code == 201, fork.text
        forked = fork.json()["story_id"]
        (wren,) = await rows(
            engine, "SELECT id FROM characters WHERE story_id = :s AND name = 'Wren'", s=forked
        )
        (tray,) = await trays(engine, forked)
        await _turn(client, stub, forked, str(wren.id), LATER, NOT_HOLDING)
        kind, _ = await _verdict(engine, forked)
        assert kind == "contradicted"
        assert [str(t.id) for t in await trays(engine, forked)] == [str(tray.id)]


async def test_a_rewind_drops_a_restatement(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Window 15: minted, then a restating turn, truncated away. The replacement turn is idle,
    and the next (20 minutes after the only fact) sees no restatement on its timeline (the
    truncated turn's is no longer active), so the tray lapsed and the denial is novel."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        await _window(client, story, 15)
        tray = await _minted_tray(client, engine, stub, story, ids["Wren"])
        kept = int((await rows(engine, "SELECT next_turn_index n FROM stories WHERE id = :s",
                               s=story))[0].n) - 1  # fmt: skip
        await _restate(client, engine, stub, story, ids["Wren"])
        cut = await client.post(f"/stories/{story}/truncate", json={"to_turn": kept}, headers=WRITE)
        assert cut.status_code == 200, cut.text
        await _turn(client, stub, story, ids["Wren"], "Maren hums.")
        await _turn(client, stub, story, ids["Wren"], LATER, NOT_HOLDING)
        kind, _ = await _verdict(engine, story)
        assert kind == "novel"
        found = [str(t.id) for t in await trays(engine, story)]
        assert len(found) == 2
        assert tray in found


async def test_an_owned_or_named_object_never_lapses(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Past the window: a tray Maren owns (an ``owns`` fact) still binds, and so does an object
    minted under a name ("Excalibur")."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        tray = await _minted_tray(client, engine, stub, story, ids["Wren"])
        await commit(
            engine,
            story,
            Proposition(
                subject_id=ids["Maren"],
                predicate_id=OWNS,
                object_id=tray,
                valid_time=Interval.of(None, None),
            ),
            kind=OperationKind.CONTROL,
            provenance="render",
        )
        await _window(client, story, 10)
        await _turn(client, stub, story, ids["Wren"], LATER, NOT_HOLDING)
        kind, _ = await _verdict(engine, story)
        assert kind == "contradicted"
        assert [str(t.id) for t in await trays(engine, story)] == [tray]

        await _turn(
            client,
            stub,
            story,
            ids["Wren"],
            "Maren holds Excalibur.",
            extracted("holds Excalibur", "Maren", "holds", "Excalibur"),
        )
        sword = await rows(
            engine,
            "SELECT id, minted FROM entities WHERE story_id = :s AND canonical_name = 'Excalibur'",
            s=story,
        )
        assert [s.minted for s in sword] == [True]
        await _turn(
            client,
            stub,
            story,
            ids["Wren"],
            "Maren shrugs at Excalibur.",
            extracted("shrugs at Excalibur", "Maren", "holds", "Excalibur", polarity="negated"),
        )
        kind, _ = await _verdict(engine, story)
        assert kind == "contradicted"


async def test_an_object_a_pending_directive_names_never_lapses(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Past the window: a tray a queued directive's changes name still binds; once the
    directive is consumed it no longer counts, and the tray lapses."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        tray = await _minted_tray(client, engine, stub, story, ids["Wren"])
        directive = "01JD00000000000000000000D1"
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO directives (id, story_id, principal, text, kind, classified_by, "
                    "disposition, changes) VALUES (:id, :s, 'author', 'Keep the tray close.', "
                    "'ephemeral', 'request', 'steer_queued', CAST(:c AS jsonb))"
                ),
                {"id": directive, "s": story, "c": json.dumps([{"entity_id": tray}])},
            )
        await _window(client, story, 10)
        head = int((await rows(engine, "SELECT next_turn_index n FROM stories WHERE id = :s",
                               s=story))[0].n)  # fmt: skip
        async with engine.connect() as conn:
            index = await load_index(conn, story)
            basis = await load_time_basis(conn, story)
            lookup = KeyedLookup(conn, StructuredReadSet())
            kept = await lapse.lapsed(
                conn, story, index, position=(head, 0), lookup=lookup, basis=basis
            )
        assert tray not in kept
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE directives SET consumed_by_operation_id = :o WHERE id = :id"),
                {"o": "01JD00000000000000000000D2", "id": directive},
            )
        async with engine.connect() as conn:
            lookup = KeyedLookup(conn, StructuredReadSet())
            gone = await lapse.lapsed(
                conn, story, index, position=(head, 0), lookup=lookup, basis=basis
            )
        assert tray in gone


async def _lapsed_now(engine: AsyncEngine, story: str) -> frozenset[str]:
    """``lapse.lapsed`` at the story's next turn."""
    head = int((await rows(engine, "SELECT next_turn_index n FROM stories WHERE id = :s",
                           s=story))[0].n)  # fmt: skip
    async with engine.connect() as conn:
        index = await load_index(conn, story)
        lookup = KeyedLookup(conn, StructuredReadSet())
        return await lapse.lapsed(conn, story, index, position=(head, 0), lookup=lookup)


async def _thread(
    engine: AsyncEngine,
    story: str,
    tray: str,
    *,
    salient: bool,
    as_subject: bool,
    kind: OperationKind = OperationKind.CONTROL,
) -> tuple[Any, Any]:
    """#1221: an open thunk naming ``tray`` (its object, or its subject), on the tray's own
    predicate, introduced by a position-less operation (or, with ``kind=TURN``, by a turn of its
    own, #1227); answers the thunk and the tray's fact (``id``, ``operation_id``) a resolution
    can cite."""
    (fact,) = await rows(
        engine,
        "SELECT f.id, f.operation_id, f.predicate_id FROM facts f "
        "JOIN predicates p ON p.id = f.predicate_id WHERE f.story_id = :s AND p.name = 'holds'",
        s=story,
    )
    if as_subject:
        sketch = ThunkSketch(
            subject_text="the tray",
            relation_text="belongs_to",
            object_text="someone",
            predicate_id=str(fact.predicate_id),
            subject_id=tray,
            open_slot=OpenSlot.OBJECT,
        )
    else:
        sketch = ThunkSketch(
            subject_text="someone",
            relation_text="holds",
            object_text="the tray",
            predicate_id=str(fact.predicate_id),
            object_id=tray,
            open_slot=OpenSlot.SUBJECT,
        )

    async def owe(conn: Any, op: Any) -> Any:
        return await lifecycle.introduce(conn, op, sketch, valid_time=0, salient=salient, on=True)

    _, thunk = await canon_support.run(engine, story, owe, kind=kind)
    assert thunk is not None
    return thunk, fact


async def test_an_object_an_open_plot_thread_names_never_lapses(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """#1221 (ADR-274): past the window, a tray a salient open thunk names (as its object, or
    as its subject) still binds; once the thunk resolves, the tray's window applies again and
    it lapses."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        tray = await _minted_tray(client, engine, epistrel.models.stub, story, ids["Wren"])
        await _window(client, story, 10)
        thunk, fact = await _thread(engine, story, tray, salient=True, as_subject=False)
        await _turn(client, epistrel.models.stub, story, ids["Wren"], "Maren hums.")
        assert tray not in await _lapsed_now(engine, story)
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE thunks SET state = 'resolved', resolved_fact_id = :f, "
                    "resolution_operation_id = :o WHERE id = :id"
                ),
                {"f": fact.id, "o": fact.operation_id, "id": thunk.id},
            )
        assert tray in await _lapsed_now(engine, story)
        # The subject half: a thread whose subject is the tray keeps it too.
        await _thread(engine, story, tray, salient=True, as_subject=True)
        assert tray not in await _lapsed_now(engine, story)


async def test_a_background_thunk_keeps_nothing(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """#1221 (ADR-274), complement: a thunk that is not salient (no obligation, no open thread
    in the render) does not keep the tray it names past the window."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        tray = await _minted_tray(client, engine, epistrel.models.stub, story, ids["Wren"])
        await _window(client, story, 10)
        await _thread(engine, story, tray, salient=False, as_subject=False)
        await _turn(client, epistrel.models.stub, story, ids["Wren"], "Maren hums.")
        assert tray in await _lapsed_now(engine, story)


async def test_a_rewound_plot_thread_keeps_nothing(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """#1227 (ADR-275; #1160's invariant-6 AC): past the window, a salient open thunk naming the
    tray keeps it; once the turn that raised the thunk is truncated away, the thunk is out of the
    timeline and the tray lapses. Fails when ``_threaded`` drops ``open_clause``'s timeline
    half (``active_only``)."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        tray = await _minted_tray(client, engine, epistrel.models.stub, story, ids["Wren"])
        await _window(client, story, 10)
        await _turn(client, epistrel.models.stub, story, ids["Wren"], "Maren hums.")
        kept = int((await rows(engine, "SELECT next_turn_index n FROM stories WHERE id = :s",
                               s=story))[0].n) - 1  # fmt: skip
        await _thread(
            engine, story, tray, salient=True, as_subject=False, kind=OperationKind.TURN
        )
        assert tray not in await _lapsed_now(engine, story)
        cut = await client.post(f"/stories/{story}/truncate", json={"to_turn": kept}, headers=WRITE)
        assert cut.status_code == 200, cut.text
        (state,) = await rows(engine, "SELECT membership FROM thunks WHERE story_id = :s", s=story)
        assert state.membership != "active"
        assert tray in await _lapsed_now(engine, story)


async def test_an_expired_plot_thread_keeps_nothing(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """#1227 (ADR-274's "resolves or expires"): past the window, once the salient thunk naming
    the tray has expired, the tray lapses. Fails when ``_threaded`` drops ``open_clause``'s
    expiry half (``state != expired``)."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        tray = await _minted_tray(client, engine, epistrel.models.stub, story, ids["Wren"])
        await _window(client, story, 10)
        thunk, _ = await _thread(engine, story, tray, salient=True, as_subject=False)
        await _turn(client, epistrel.models.stub, story, ids["Wren"], "Maren hums.")
        assert tray not in await _lapsed_now(engine, story)
        async with engine.begin() as conn:
            await conn.execute(
                text("UPDATE thunks SET state = 'expired' WHERE id = :id"), {"id": thunk.id}
            )
        assert tray in await _lapsed_now(engine, story)


async def test_a_rewind_sees_lapse_as_of_its_own_timeline(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Inside the window, but the turn that minted the tray was truncated: nothing current
    names it, so it lapsed and "the tray" mints a fresh one."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        await _turn(client, stub, story, ids["Wren"], "Maren hums.")
        kept = int((await rows(engine, "SELECT next_turn_index n FROM stories WHERE id = :s",
                               s=story))[0].n) - 1  # fmt: skip
        tray = await _minted_tray(client, engine, stub, story, ids["Wren"])
        cut = await client.post(f"/stories/{story}/truncate", json={"to_turn": kept}, headers=WRITE)
        assert cut.status_code == 200, cut.text
        await _turn(client, stub, story, ids["Wren"], LATER, NOT_HOLDING)
        kind, _ = await _verdict(engine, story)
        assert kind == "novel"
        found = [str(t.id) for t in await trays(engine, story)]
        assert len(found) == 2
        assert tray in found


async def test_a_declared_indefinite_object_mints(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """ADR-255: "Maren polishes a lantern", declared in the model's own relation, mints "the
    lantern" (``other``, minted), novel and canonized; "a few coins" mints nothing."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        text = "Maren polishes a lantern."
        played = await _turn(
            client,
            stub,
            story,
            ids["Wren"],
            text,
            propositions=[claim("Maren", "polishes", "a lantern")],
        )
        assert played["message"]["text"] == f"*{text}*"
        report = await turn_report(engine, story)
        assert {(v["kind"], v["disposition"]) for v in report["verify"]["verdicts"]} == {
            ("novel", None)
        }
        assert report["commit"]["canonized"] == 1
        lantern = await rows(
            engine,
            "SELECT kind, minted FROM entities WHERE story_id = :s "
            "AND canonical_name = 'the lantern'",
            s=story,
        )
        assert [(r.kind, r.minted) for r in lantern] == [("other", True)]

        await _turn(
            client,
            stub,
            story,
            ids["Wren"],
            "Maren counts a few coins.",
            propositions=[claim("Maren", "counts", "a few coins")],
        )
        report = await turn_report(engine, story)
        assert report["commit"]["canonized"] == 0


async def test_a_lapse_decision_is_revalidated_at_commit(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """``lapse.recheck`` (a ``REBASE_CHECKS`` entry) recomputes each decision the attempt made:
    unchanged state passes; an ownership fact landing meanwhile (the tray no longer lapses), or
    a wider window, fails it, so the turn regenerates."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Maren")
        stub = epistrel.models.stub
        tray = await _minted_tray(client, engine, stub, story, ids["Wren"])
        await _window(client, story, 10)
        head = int((await rows(engine, "SELECT next_turn_index n FROM stories WHERE id = :s",
                               s=story))[0].n)  # fmt: skip
        read_set = StructuredReadSet()
        read_set.start_attempt()
        async with engine.connect() as conn:
            index = await load_index(conn, story)
            gone = await lapse.lapsed(
                conn, story, index, position=(head, 0), lookup=KeyedLookup(conn, read_set)
            )
        assert gone == {tray}
        assert any(t == "facts" for t, _ in read_set.retrieved)  # what it rested on is read

        op = _Op(read_set)
        async with engine.connect() as conn:
            assert await lapse.recheck(conn, op)  # type: ignore[arg-type]
        await _window(client, story, 60)
        async with engine.connect() as conn:
            assert not await lapse.recheck(conn, op)  # type: ignore[arg-type]
        await _window(client, story, 10)
        await commit(
            engine,
            story,
            Proposition(
                subject_id=ids["Maren"],
                predicate_id=OWNS,
                object_id=tray,
                valid_time=Interval.of(None, None),
            ),
            kind=OperationKind.CONTROL,
            provenance="render",
        )
        async with engine.connect() as conn:
            assert not await lapse.recheck(conn, op)  # type: ignore[arg-type]


class _Op:
    """What ``lapse.recheck`` reads of an ``Operation``: its read set."""

    def __init__(self, read_set: StructuredReadSet) -> None:
        self.read_set_source = read_set
