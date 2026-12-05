"""Memory records against PostgreSQL (#135): U-11's record shape (the episodic writer, the
``think`` complement, working memory without persistence), I-09 (M4)'s zero residue across
memories and vectors, and the registrations beyond the milestone parts (the importance job and
its stub, the guard trigger, the resurrection guard, the inert-when-off path, fork, Lite).

The TIME (M4) slices are in ``tests/property/test_time_m4.py``, U-10's importance half in
``tests/test_u_10.py`` and S-FLASHBACK-TRUNCATE's memory half in
``tests/scenario/test_s_flashback_truncate.py``."""

from __future__ import annotations

import asyncio
import dataclasses
import json
from pathlib import Path
from typing import Any

import psycopg
import pytest
from sqlalchemy import make_url, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from epistrel.core import prune, timeline
from epistrel.core.db import normalize_url, session_options
from epistrel.core.enums import (
    MemoryKind,
    MemoryTrustTier,
    OperationKind,
    Provenance,
    RecordProvenance,
)
from epistrel.core.errors import ErasedSubjectReferenced
from epistrel.core.ids import new_ulid
from epistrel.core.membership import DERIVED_TABLES
from epistrel.core.memory import records, story_partitions
from epistrel.core.memory.story_partitions import partition_name
from epistrel.core.stories import create_story
from epistrel.core.tables.memories import MUTABLE_MEMORY_COLUMNS
from epistrel.orchestrator.jobs import queue
from epistrel.orchestrator.jobs.handlers import importance
from epistrel.orchestrator.jobs.recurring import registered_tasks
from epistrel.orchestrator.models.access import ModelAccessLayer
from epistrel.orchestrator.models.stub import digest_score
from epistrel.testing import pauses
from tests import erasure_support as e
from tests.auth_support import auth_settings
from tests.canon_support import world
from tests.event_support import execute_in_tx, new_story, play_turn, rows, sqlstate
from tests.fork_support import fork
from tests.memory_support import PRINCIPAL as MEMORY_PRINCIPAL
from tests.memory_support import (
    derived_memory,
    embed_all,
    event_ids,
    importance_jobs,
    memory_rows,
    partitions_of,
    run_importance,
    turn,
    use_structured,
)
from tests.respond_support import body, respond_client
from tests.respond_support import new_story as new_rest_story
from tests.respond_support import respond as respond_turn
from tests.structured_turn_support import (
    beat,
    claim,
    history,
    place,
    render,
    structured_story,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("drained_embedding_jobs")]

FIXTURE = Path(__file__).resolve().parents[2] / "evals" / "sets" / "importance" / "cases.jsonl"

FR_MEM_4_COLUMNS: dict[str, str] = {
    # FR-MEM-4: provenance, trust tier, visibility, importance, source references,
    # created/last-accessed times, embedding-model version.
    "provenance": "record_provenance",
    "trust_tier": "memory_trust_tier",
    "visibility": "jsonb",
    "holder_character_id": "bpchar",
    "importance": "float4",
    "importance_at": "int4",
    "source_event_ids": "_bpchar",
    "created_at": "timestamptz",
    "last_accessed_at": "timestamptz",
    "embedding_model_version": "text",
    # FR-STORE-9: the operation, the narrative position and the timeline membership.
    "operation_id": "bpchar",
    "narrative_turn": "int4",
    "turn_variant": "int2",
    "membership": "membership",
    "membership_tx": "timestamptz",
    # The record itself and its retrieval.
    "kind": "memory_kind",
    "text": "text",
    "retrieval_tier": "retrieval_tier",
    "embedding": "vector",
    "proposition_ids": "_bpchar",
}
"""Every column U-11 asserts, with its ``information_schema`` udt name."""


@pytest.fixture
def models(pg_url: str, engine: AsyncEngine) -> ModelAccessLayer:
    layer = ModelAccessLayer.from_settings(auth_settings(pg_url, model_adapter="stub"))
    layer.bind(engine)
    return layer


async def _columns(engine: AsyncEngine) -> dict[str, dict[str, str]]:
    found = await rows(
        engine,
        "SELECT table_name, column_name, udt_name FROM information_schema.columns "
        "WHERE table_schema IN ('public', 'catalog')",
    )
    tables: dict[str, dict[str, str]] = {}
    for r in found:
        tables.setdefault(str(r.table_name), {})[str(r.column_name)] = str(r.udt_name)
    return tables


async def _structured_world(engine: AsyncEngine) -> Any:
    w = await world(engine)
    await use_structured(engine, w.story_id)
    return w


# -- U-11 ------------------------------------------------------------------------------------


@pytest.mark.part("M4", "FR-MEM-1,2,4,5; FR-TURN-4")
async def test_u_11(engine: AsyncEngine) -> None:
    """The record shape (FR-MEM-1,2,4,5, FR-TURN-4): every FR-MEM-4/FR-STORE-9 column exists
    with its type, and the tiers include semantic and reflection; a structured turn's commit
    writes one episodic memory per observable beat (the player's ``say`` and ``do``, the
    reply) with its source event, operation, position, provenance, trust tier and visibility.
    Complement: the ``think`` and ``latent`` beats produce no memory (``latent`` routes to
    canon). Working memory is derived from events: what it answers matches the beats, and no
    table or column persists it."""
    tables = await _columns(engine)
    shape = tables["memories"]
    assert {c: shape.get(c) for c in FR_MEM_4_COLUMNS} == FR_MEM_4_COLUMNS
    labels = await rows(
        engine,
        "SELECT t.typname, array_agg(e.enumlabel::text ORDER BY e.enumsortorder) AS labels "
        "FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
        "WHERE t.typname IN ('memory_kind', 'memory_trust_tier') GROUP BY t.typname",
    )
    enums = {r.typname: list(r.labels) for r in labels}
    assert enums["memory_kind"] == ["episodic", "semantic", "reflection"]
    # The first four tiers are M4's; a later milestone appends its own (the enum is the list).
    assert enums["memory_trust_tier"][:4] == ["author", "external", "engine", "in_world"]
    assert enums["memory_trust_tier"] == [t.value for t in MemoryTrustTier]
    assert DERIVED_TABLES["memories"].valid_time is None

    w = await _structured_world(engine)
    story, cal, bobby, ann = (
        w.story_id,
        w.characters["Cal"],
        w.characters["Bobby"],
        w.characters["Ann"],
    )
    op, written = await turn(
        engine,
        story,
        actor=cal,
        say="Where were you last night?",
        do="leans on the fence",
        reply="I was at the river.",
        voiced=[bobby],
        think=(bobby, "She must not find out."),
        latent=(ann, "Ann hid the key."),
    )
    beats = await event_ids(engine, op.operation_id)
    found = await memory_rows(engine, story)
    assert {m.id for m in written} == set(found)
    assert {(r.text, r.character_id, r.provenance, r.beat) for r in found.values()} == {
        ("Cal says: Where were you last night?", cal, "player", 1),
        ("Cal does: leans on the fence", cal, "player", 1),
        ("Bobby says: I was at the river.", bobby, "render", 2),
    }
    by_type = {"player": beats["player_input"], "render": beats["message_rendered"]}
    for r in found.values():
        assert r.kind == "episodic"
        assert list(r.source_event_ids) == [by_type[r.provenance]]
        assert r.operation_id == op.operation_id
        assert (r.narrative_turn, r.turn_variant) == (op.narrative_turn, op.turn_variant)
        assert str(r.membership) == "active"
        assert r.trust_tier == "in_world"
        assert r.visibility == {"scope": "public"}
        assert r.holder_character_id is None
        assert r.importance is None
        assert r.importance_at is None
        assert r.retrieval_tier == "hot"
        assert r.embedding is None
        assert r.embedding_model_version is None
        assert r.last_accessed_at is None
    # Complement: no memory names a think or latent beat's event.
    sources = {s for r in found.values() for s in r.source_event_ids}
    assert beats["think"] not in sources
    assert beats["latent"] not in sources
    assert not any("must not find out" in r.text or "hid the key" in r.text for r in found.values())
    # Narration (a reply voicing nobody) is objective, the director's.
    op2, (narrated,) = await turn(engine, story, say=None, reply="Rain falls on the farm.")
    assert (narrated.provenance, narrated.visibility.scope, narrated.character_id) == (
        RecordProvenance.DIRECTOR,
        "objective",
        None,
    )
    assert narrated.text == "Rain falls on the farm."
    assert records.trust_tier_of(RecordProvenance.RENDER) is MemoryTrustTier.IN_WORLD
    # A semantic memory (FR-MEM-2; #143 writes them) carries the same columns.
    semantic = await derived_memory(
        engine, story, "Bobby was at the river that night.", [beats["message_rendered"]]
    )
    row = (await memory_rows(engine, story))[semantic]
    assert (row.kind, row.trust_tier, row.provenance) == (
        "semantic",
        MemoryTrustTier.ENGINE.value,
        "system_consolidated",
    )

    # FR-MEM-5: working memory, derived from events on demand.
    async with engine.connect() as conn:
        bobbys = await records.working_memory(conn, story, bobby)
        anns = await records.working_memory(conn, story, ann)
        everyone = await records.working_memory(conn, story, None)
        through_one = await records.working_memory(conn, story, None, through_position=1)
        last_two = await records.working_memory(conn, story, None, n=2)
    assert [(b.kind, b.text) for b in bobbys] == [
        ("say", "Where were you last night?"),
        ("do", "leans on the fence"),
        ("say", "I was at the river."),
        ("think", "She must not find out."),
        ("narration", "Rain falls on the farm."),
    ]
    assert [b.kind for b in anns] == ["say", "do", "say", "narration"]  # not Bobby's think
    assert [b.kind for b in everyone] == ["say", "do", "say", "think", "latent", "narration"]
    assert [b.narrative_turn for b in through_one] == [1, 1, 1, 1, 1]
    assert [b.text for b in last_two] == ["Ann hid the key.", "Rain falls on the farm."]
    assert {b.event_id for b in bobbys} <= set(beats.values()) | set(
        (await event_ids(engine, op2.operation_id)).values()
    )
    # Complement: no table or column persists working memory.
    fields = {f.name for f in dataclasses.fields(records.WorkingBeat)}
    assert [t for t in tables if t.startswith("working_memory")] == []
    assert [
        (t, c) for t, cols in tables.items() for c in cols if c.startswith("working_memory")
    ] == []
    assert [t for t, cols in tables.items() if fields <= cols.keys()] == []


async def test_episodic_memory_is_inert_when_the_module_is_off(engine: AsyncEngine) -> None:
    """Under the Lite preset (episodic off) a turn's commit writes no memory and enqueues no
    importance job; the job, enqueued anyway, calls no model. Complement: the same turn under
    ``Structured (M4)`` writes them and enqueues the job."""
    lite = await world(engine)
    _, written = await turn(engine, lite.story_id, actor=lite.characters["Cal"])
    assert written == []
    assert await memory_rows(engine, lite.story_id) == {}
    assert await importance_jobs(engine, lite.story_id) == []

    structured = await _structured_world(engine)
    _, written = await turn(engine, structured.story_id, actor=structured.characters["Cal"])
    assert len(written) == 2
    (job,) = await importance_jobs(engine, structured.story_id)
    assert job.coalesce_key == importance.coalesce_key(structured.story_id)


async def test_the_importance_job_scores_each_memory_once(
    engine: AsyncEngine, models: ModelAccessLayer
) -> None:
    """A turn's commit enqueues one coalesced scoring job; a run calls ``importance_scoring``
    once for all its unscored memories (#1118) with ``{memories: [{id, text, kind}]}`` only,
    and the stub's score is derived from each text. An author-set importance is never
    overwritten (nor sent), and a second run calls nothing.
    Complement: a story whose module is off gets no call even when a job is queued."""
    w = await _structured_world(engine)
    story = w.story_id
    await turn(engine, story, actor=w.characters["Cal"], say="Hi.", reply="Hello.")
    await turn(engine, story, actor=w.characters["Cal"], say="Bye.", reply=None)
    assert len(await importance_jobs(engine, story)) == 1  # coalesced
    found = await memory_rows(engine, story)
    pinned = next(iter(found))
    await execute_in_tx(
        engine,
        (
            "UPDATE memories SET importance = 0.99, importance_at = 1 "
            "WHERE story_id = :s AND id = :m",
            {"s": story, "m": pinned},
        ),
    )
    models.stub.calls.clear()
    assert await run_importance(engine, models, story) == [queue.CommitOutcome.COMMITTED]
    calls = [c for c in models.stub.calls if c.purpose == "importance_scoring"]
    assert len(calls) == 1
    assert set(calls[0].fields or ()) <= {
        "memories",
        "memories.id",
        "memories.text",
        "memories.kind",
    }
    assert calls[0].messages[-1].content.count("] episodic memory: ") == len(found) - 1
    scored = await memory_rows(engine, story)
    assert scored[pinned].importance == pytest.approx(0.99)
    for memory_id, row in scored.items():
        if memory_id == pinned:
            continue
        assert row.importance == pytest.approx(
            digest_score(f"episodic memory: {row.text}"), abs=1e-4
        )
        assert row.importance_at == row.narrative_turn
    (job,) = await importance_jobs(engine, story)
    assert job.status == "done"
    assert job.result["scored"] == len(found) - 1
    # Nothing left: a new job finds nothing and calls nothing.
    async with engine.begin() as conn:
        await importance.schedule_in(conn, story)
    models.stub.calls.clear()
    await run_importance(engine, models, story)
    assert [c for c in models.stub.calls if c.purpose == "importance_scoring"] == []

    lite = await world(engine)
    async with engine.begin() as conn:
        await importance.schedule_in(conn, lite.story_id)
    await run_importance(engine, models, lite.story_id)
    assert [c for c in models.stub.calls if c.purpose == "importance_scoring"] == []
    assert registered_tasks()["importance_scoring"].interval == importance.INTERVAL


async def test_the_e_04_fixture_ranks_pivotal_over_trivial_after_decay(
    engine: AsyncEngine, models: ModelAccessLayer
) -> None:
    """E-04's labeled fixture (``evals/sets/importance/cases.jsonl``, #157's set) scripted into
    the stub: scored by the job, every pivotal memory outranks every trivial one under
    ``decayed_importance`` at the story's committed turns, with the deployment's half-life."""
    cases = [json.loads(line) for line in FIXTURE.read_text().splitlines() if line.strip()]
    w = await _structured_world(engine)
    story = w.story_id
    for case in cases:
        await turn(engine, story, say=None, reply=case["inputs"]["text"])
    # #1118: a run scores up to 20 memories, oldest first, in one call labeled m1...: one
    # scripted answer per run, from each case's one-memory ``stub_answer``.
    per_run = importance.MAX_PER_RUN
    models.stub.script(
        "importance_scoring",
        [
            json.dumps(
                {
                    "scores": [
                        {"id": importance.label(i), **json.loads(c["stub_answer"])}
                        for i, c in enumerate(cases[start : start + per_run])
                    ]
                }
            )
            for start in range(0, len(cases), per_run)
        ],
    )
    await run_importance(engine, models, story, limit=len(cases))
    found = await memory_rows(engine, story)
    async with engine.connect() as conn:
        now = await records.committed_turns(conn, story)
        half_life = await records.half_life_turns(conn)
    assert now == len(cases)
    ranked = {
        r.text: records.decayed_importance(r.importance, r.importance_at, now, half_life)
        for r in found.values()
    }
    pivotal = [ranked[c["inputs"]["text"]] for c in cases if c["expected"] == "pivotal"]
    trivial = [ranked[c["inputs"]["text"]] for c in cases if c["expected"] == "trivial"]
    assert pivotal
    assert trivial
    assert min(pivotal) > max(trivial)


async def test_the_table_is_guarded(engine: AsyncEngine) -> None:
    """Only the importance, access, tier, embedding and membership columns may change; the
    text changes only under an erasure; a DELETE and a TRUNCATE are refused outside erasure and
    story deletion. #784: the guard holds on the story's partition too, a direct ``TRUNCATE``
    of it included (the parent's statement trigger does not fire for it)."""
    w = await _structured_world(engine)
    _, (memory, *_) = await turn(engine, w.story_id, actor=w.characters["Cal"])
    partition = partition_name(w.story_id)
    assert set(MUTABLE_MEMORY_COLUMNS) >= {"importance", "embedding", "membership"}
    await execute_in_tx(
        engine,
        (
            "UPDATE memories SET importance = 0.4, last_accessed_at = now(), "
            "retrieval_tier = 'retired' WHERE story_id = :s AND id = :m",
            {"s": w.story_id, "m": memory.id},
        ),
    )
    for statement in (
        "UPDATE memories SET text = 'rewritten' WHERE story_id = :s AND id = :m",
        "UPDATE memories SET provenance = 'author' WHERE story_id = :s AND id = :m",
        "DELETE FROM memories WHERE story_id = :s AND id = :m",
        "TRUNCATE memories",
        f"UPDATE {partition} SET text = 'rewritten' WHERE id = :m",  # noqa: S608
        f"DELETE FROM {partition} WHERE id = :m",  # noqa: S608
        f"TRUNCATE {partition}",
    ):
        with pytest.raises(DBAPIError) as raised:
            await execute_in_tx(engine, (statement, {"s": w.story_id, "m": memory.id}))
        assert sqlstate(raised.value) == "EPI01", statement
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL epistrel.erasure = 'on'"))
        await conn.execute(
            text("UPDATE memories SET text = '[erased]' WHERE story_id = :s AND id = :m"),
            {"s": w.story_id, "m": memory.id},
        )
    assert (await memory_rows(engine, w.story_id))[memory.id].text == "[erased]"


async def test_a_touch_is_a_heap_only_update(engine: AsyncEngine) -> None:
    """#452: a retrieval's ``last_accessed_at`` touch on a memory with a full-size (toasted)
    embedding writes no index entry. A ``BEFORE`` guard returned a detoasted ``NEW``, so the
    indexed ``embedding`` looked changed and every touch inserted into every index. #784: the
    story's partition carries the fillfactor (a partitioned parent carries none) and counts the
    touch."""
    w = await _structured_world(engine)
    partition = partition_name(w.story_id)
    _, (memory, *_) = await turn(engine, w.story_id, actor=w.characters["Cal"])
    vector = "[" + ",".join(f"{(i * 7919 % 1000) / 1000 - 0.5:.6f}" for i in range(768)) + "]"
    await execute_in_tx(
        engine,
        (
            "UPDATE memories SET embedding = CAST(:v AS vector) WHERE story_id = :s AND id = :m",
            {"s": w.story_id, "m": memory.id, "v": vector},
        ),
    )
    counts = text(
        # The session's not-yet-flushed earlier transactions count here too (PG >= 15), so the
        # touch is the difference.
        "SELECT n_tup_upd, n_tup_hot_upd FROM pg_stat_xact_user_tables WHERE relname = :p"
    ).bindparams(p=partition)
    async with engine.begin() as conn:
        assert (
            await conn.scalar(
                text("SELECT reloptions FROM pg_class WHERE relname = :p"), {"p": partition}
            )
        ) == ["fillfactor=70"]
        before = (await conn.execute(counts)).one()
        await conn.execute(
            text("UPDATE memories SET last_accessed_at = now() WHERE story_id = :s AND id = :m"),
            {"s": w.story_id, "m": memory.id},
        )
        after = (await conn.execute(counts)).one()
    assert (after[0] - before[0], after[1] - before[1]) == (1, 1)


async def test_the_writer_records_the_occasion_and_the_lexical_vector(engine: AsyncEngine) -> None:
    """#141's writer hook: a beat's ``event_type`` and ``participants`` are written (its actor
    first), ``beat_occasion`` derives them from a text and its resolved mentions, the generated
    ``search`` vector is the text's under ``english`` and an erasure rewriting the text
    recomputes it, and the guard still refuses other changes. Complements: a participant that is
    not one of the story's entities, or an event type over 64 characters, is refused and
    nothing is written."""
    from epistrel.core.errors import InvalidRequest
    from epistrel.core.events import Operation
    from epistrel.core.resolution.types import Mention, MentionKind
    from epistrel.core.retrieval.pipeline import beat_occasion

    w = await _structured_world(engine)
    story, cal, bobby = w.story_id, w.characters["Cal"], w.people["Bobby"]
    mentions = [Mention((0, 5), MentionKind.NAME, bobby), Mention((6, 9), MentionKind.GROUP, None)]
    event_type, participants = beat_occasion("Bobby won the game.", mentions)
    assert (event_type, participants) == ("game", (bobby,))

    async def write(beat: records.Beat) -> list[records.Memory]:
        found: dict[str, list[records.Memory]] = {}
        async with Operation(
            engine, story_id=story, kind=OperationKind.TURN, principal="p-test"
        ) as op:
            op.append("player_input", {"text": beat.text}, provenance=Provenance.PLAYER, beat=1)

            async def step(conn: Any) -> None:
                (recorded,) = await records.beats_of_operation(conn, op.operation_id)
                found["m"] = await records.write_episodic(
                    conn, op, [dataclasses.replace(beat, event_id=recorded.event_id)]
                )

            op.add_commit_step(step)
            await op.commit()
        return found["m"]

    beat = records.Beat(
        "say",
        "Bobby won the game.",
        "",
        beat=1,
        character_id=cal,
        provenance=RecordProvenance.PLAYER,
        event_type=event_type,
        participants=participants,
    )
    (memory,) = await write(beat)
    assert memory.event_type == "game"
    assert memory.participants == (cal, bobby)
    (row,) = await rows(
        engine,
        "SELECT search::text AS search, search @@ to_tsquery('english', 'games') AS hit "
        "FROM memories WHERE story_id = :s AND id = :m",
        s=story,
        m=memory.id,
    )
    assert row.hit
    assert "'bobbi'" in row.search
    async with engine.begin() as conn:
        await conn.execute(text("SET LOCAL epistrel.erasure = 'on'"))
        await conn.execute(
            text("UPDATE memories SET text = '[erased]' WHERE story_id = :s AND id = :m"),
            {"s": story, "m": memory.id},
        )
    (erased,) = await rows(
        engine,
        "SELECT search::text AS search FROM memories WHERE story_id = :s AND id = :m",
        s=story,
        m=memory.id,
    )
    assert "bobbi" not in erased.search
    with pytest.raises(DBAPIError):
        await execute_in_tx(
            engine,
            (
                "UPDATE memories SET event_type = 'party' WHERE story_id = :s AND id = :m",
                {"s": story, "m": memory.id},
            ),
        )
    for bad in (
        dataclasses.replace(beat, participants=("01J9Z8Q4N5V6W7X8Y9Z0A1B2C9",)),
        dataclasses.replace(beat, event_type="x" * 65),
    ):
        with pytest.raises(InvalidRequest):
            await write(bad)
    assert len(await memory_rows(engine, story)) == 1


async def test_a_fork_copies_memories_with_their_vectors(engine: AsyncEngine) -> None:
    """A fork at turn 1 copies turn 1's memories (vectors byte-for-byte, sources remapped to
    the fork's events) and not turn 2's."""
    w = await _structured_world(engine)
    story = w.story_id
    await turn(engine, story, actor=w.characters["Cal"], say="One.", reply=None)
    await turn(engine, story, actor=w.characters["Cal"], say="Two.", reply=None)
    await embed_all(engine, story)
    forked = await fork(engine, story, at_turn=1)
    copied = await memory_rows(engine, forked.story_id)
    assert [r.text for r in copied.values()] == ["Cal says: One."]
    (row,) = copied.values()
    assert row.vector == "[0.25,0.5,0.75]"
    fork_events = {
        str(r.id)
        for r in await rows(engine, "SELECT id FROM events WHERE story_id = :s", s=forked.story_id)
    }
    assert set(row.source_event_ids) <= fork_events


async def test_each_story_writes_into_its_own_partition(engine: AsyncEngine) -> None:
    """#784 (ADR-187): ``create_story_from`` makes the story's ``memories`` partition before
    the story, so its first memory lands there (``tableoid``), and so does one written for a
    story created on a caller's connection; a fork's copied and new memories land in the fork's
    own partition under new ids; making a partition again is a no-op. Complement: a raw memory
    for a story with no partition fails with 23514 and nothing is written."""
    w = await _structured_world(engine)
    story = w.story_id
    await turn(engine, story, actor=w.characters["Cal"], say="One.", reply=None)
    assert await partitions_of(engine, story) == {partition_name(story)}

    forked = await fork(engine, story, at_turn=1)
    assert await partitions_of(engine, forked.story_id) == {partition_name(forked.story_id)}
    copied = await memory_rows(engine, forked.story_id)
    assert len(copied) == 1
    # The copy has an id of its own: ids stay unique across partitions (the fork maps ``id``
    # out of the ``(id, story_id)`` key).
    assert not set(copied) & set(await memory_rows(engine, story))
    await derived_memory(engine, forked.story_id, "The fork's own.", [])
    assert len(await memory_rows(engine, forked.story_id)) == 2
    assert await partitions_of(engine, forked.story_id) == {partition_name(forked.story_id)}

    async with engine.connect() as conn:
        own = await create_story(conn, principal=MEMORY_PRINCIPAL)
    await derived_memory(engine, own, "A connection's story.", [])
    assert await partitions_of(engine, own) == {partition_name(own)}
    async with engine.begin() as conn:
        assert await story_partitions.create_partition(conn, story) is False

    (operation,) = await rows(
        engine,
        "SELECT operation_id FROM operations WHERE story_id = :s AND kind = 'genesis'",
        s=story,
    )
    nowhere = new_ulid()
    with pytest.raises(DBAPIError) as raised:
        await execute_in_tx(
            engine,
            (
                "INSERT INTO memories (id, story_id, kind, text, provenance, trust_tier, "
                "operation_id, membership_tx) VALUES (:i, :s, 'episodic', 'Nowhere.', "
                "'render', 'in_world', :o, now())",
                {"i": new_ulid(), "s": nowhere, "o": operation.operation_id},
            ),
        )
    assert sqlstate(raised.value) == "23514"
    assert await memory_rows(engine, nowhere) == {}


async def test_neighbouring_stories_create_their_partitions_at_once(engine: AsyncEngine) -> None:
    """#784: Postgres names a partition's indexes after its name cut to 63 bytes, so stories
    whose ids share a long prefix (ULIDs made in the same millisecond) get the same index
    names. Created at once, they collided on ``pg_class``'s unique name index (an eval run's
    ``create_story`` failed with 23505); the creations' global lock makes each see the other's
    names. Complement: every partition exists afterwards, and each is dropped again."""
    base = new_ulid()[:24]
    ids = [f"{base}{n:02d}" for n in range(8)]

    async def make(story_id: str) -> None:
        async with story_partitions.story_partition(engine, story_id):
            pass

    await asyncio.gather(*(make(story_id) for story_id in ids))
    async with engine.connect() as conn:
        assert [await story_partitions.has_partition(conn, s) for s in ids] == [True] * len(ids)
    for story_id in ids:  # no story row: the drop goes through
        assert await story_partitions.drop_partition(engine, story_id) == story_partitions.DROPPED


async def test_a_creation_holds_one_connection_and_its_claim_keeps_the_partition(
    engine: AsyncEngine,
) -> None:
    """#875: ``story_partition`` returns its connection before the story's work, so a creation
    holds one pooled connection at a time (it held a second one for a session advisory lock,
    and P-04's seed opened 14 connections where its pool keeps 9). The story's transaction
    starts with ``claim``: the story's key is locked to its commit, so a sweep skips the
    partition meanwhile (``busy``). Complement: a partition a sweep dropped in the gap before
    the claim (no story row yet) is made again inside the story's transaction."""
    story = new_ulid()
    async with story_partitions.story_partition(engine, story):
        pool = engine.sync_engine.pool
        assert pool.checkedout() == 0  # type: ignore[attr-defined]
        async with engine.begin() as conn:
            await story_partitions.claim(conn, story)
            counts = await story_partitions.sweep_orphans(engine)
            assert counts["busy"] >= 1
            assert await story_partitions.has_partition(conn, story)
        assert await story_partitions.drop_partition(engine, story) == story_partitions.DROPPED
        async with engine.begin() as conn:
            await story_partitions.claim(conn, story)
        async with engine.connect() as conn:
            assert await story_partitions.has_partition(conn, story)
    assert await story_partitions.drop_partition(engine, story) == story_partitions.DROPPED


BURST = 12
"""#922: simultaneous story creations, four times the small pool's 3 connections."""


async def test_a_creation_burst_beyond_the_pool_never_times_out(pg_url: str) -> None:
    """#875 (#922): more simultaneous story creations than the pool holds
    (``pool_size + max_overflow`` = 3, ``BURST`` = 12) all finish, with no pool timeout, and
    every connection is returned. A creation that held a second pooled connection while its
    first waited (the session advisory lock #875 removed) deadlocks such a burst: every
    connection is held by a creation waiting for another, until ``pool_timeout`` fails them
    with ``TimeoutError``."""
    small = create_async_engine(
        normalize_url(pg_url),
        pool_size=2,
        max_overflow=1,
        pool_timeout=10,
        connect_args={"options": session_options(pg_url)},
    )
    try:
        made = await asyncio.gather(
            *(create_story(small, principal=MEMORY_PRINCIPAL) for _ in range(BURST)),
            return_exceptions=True,
        )
        errors = [type(r).__name__ for r in made if isinstance(r, BaseException)]
        assert errors == []
        assert len(set(made)) == BURST
        assert small.sync_engine.pool.checkedout() == 0  # type: ignore[attr-defined]
        async with small.connect() as conn:
            assert [await story_partitions.has_partition(conn, str(s)) for s in made] == [
                True
            ] * BURST
    finally:
        await small.dispose()


async def _until(mon: psycopg.AsyncConnection[Any], sql: str, **params: object) -> None:
    """Poll ``sql`` (a count) on ``mon`` until it is non-zero, for up to 10 s."""
    async with asyncio.timeout(10):
        while True:
            row = await (await mon.execute(sql, params)).fetchone()
            if row is not None and row[0]:
                return
            await asyncio.sleep(0.02)


async def test_a_backend_building_its_descriptor_during_an_attach_sees_the_partition(
    engine: AsyncEngine, pg_url: str
) -> None:
    """#876: Postgres builds ``memories``' partition descriptor from a ``pg_inherits`` read, and
    a backend that absorbs a concurrent attach's invalidation partway through the build (its
    first ``pg_class`` lock of the transaction, for a partition it has not looked up) stores the
    descriptor without that partition, with nothing left to clear it: its later transactions
    could not insert the new story's memories (23514; 4 of 6 local zero-leak runs) and read
    none of them. Forced here: backend B's descriptor is unset, a session holding ``pg_class``
    parks B's build at that lock, and story X's partition commits meanwhile. The creation now
    waits for B's transaction and invalidates ``memories`` again (``story_partitions.settle``),
    so B's next transaction routes to X's partition. Complement: X's insert then fails only on
    its missing operation (23503), not for want of a partition."""
    url = make_url(pg_url)
    monitor = url.set(drivername="postgresql", database="postgres").render_as_string(False)
    earlier, first, story = new_ulid(), new_ulid(), new_ulid()
    async with story_partitions.story_partition(engine, earlier):
        pass
    async with (
        engine.connect() as b,
        engine.connect() as holder,
        await psycopg.AsyncConnection.connect(monitor, autocommit=True) as mon,
    ):
        read = text("SELECT count(*) FROM memories WHERE story_id = :s")
        ids = (
            await b.execute(
                text(
                    "SELECT pg_backend_pid(), CAST(CAST(:p AS regclass) AS oid), "
                    "(SELECT oid FROM pg_database WHERE datname = current_database())"
                ),
                {"p": "memories"},
            )
        ).one()
        await b.execute(read, {"s": earlier})  # B's caches are warm
        await b.commit()
        async with story_partitions.story_partition(engine, first):  # B never looks it up
            pass
        await b.execute(  # B rebuilds memories' relcache entries, not its descriptor
            text(
                "SELECT pg_relation_size(c) FROM unnest(CAST(:p AS regclass) || ARRAY(SELECT "
                "CAST(indexrelid AS regclass) FROM pg_index WHERE indrelid = CAST(:p AS regclass))"
                ") c"
            ),
            {"p": "memories"},
        )
        await b.commit()

        async def create() -> None:
            async with story_partitions.story_partition(engine, story):
                pass

        with pauses.held(pauses.MEMORY_PARTITION_ATTACHED) as hold:
            creating = asyncio.create_task(create())
            await hold.arrived()
            await holder.execute(text("SET lock_timeout = '5s'"))
            await holder.execute(text("LOCK TABLE pg_class IN ACCESS EXCLUSIVE MODE"))
            building = asyncio.create_task(b.execute(read, {"s": earlier}))
            await _until(  # B holds memories and waits for pg_class, inside its build
                mon,
                "SELECT count(*) FROM pg_locks WHERE pid = %(b)s AND NOT granted "
                "AND relation = 'pg_class'::regclass",
                b=ids[0],
            )
            hold.release()
            await _until(  # X's partition has committed (its ATTACH's lock is gone)
                mon,
                "SELECT CAST(count(*) = 0 AS int) FROM pg_locks WHERE database = %(d)s "
                "AND relation = %(m)s AND mode = 'ShareUpdateExclusiveLock'",
                d=ids[2],
                m=ids[1],
            )
            await holder.rollback()
            await building
            await b.commit()
            await creating

        with pytest.raises(DBAPIError) as raised:
            async with b.begin():
                await b.execute(
                    text(
                        "INSERT INTO memories (id, story_id, kind, text, provenance, trust_tier, "
                        "operation_id, membership_tx) VALUES (:i, :s, 'episodic', 'First.', "
                        "'render', 'in_world', :o, now())"
                    ),
                    {"i": new_ulid(), "s": story, "o": new_ulid()},
                )
        assert sqlstate(raised.value) == "23503"
        plan = "\n".join(
            str(line)
            for line in await b.scalars(
                text("EXPLAIN (COSTS OFF) SELECT 1 FROM memories WHERE story_id = :s"),
                {"s": story},
            )
        )
        await b.rollback()
        assert partition_name(story) in plan, plan
    for story_id in (earlier, first, story):
        assert await story_partitions.drop_partition(engine, story_id) == story_partitions.DROPPED


_LOCKED_PARTITIONS = text(
    # The ``memories`` partitions this backend holds a lock on, directly or through one of
    # their indexes.
    "SELECT DISTINCT coalesce(t.relname, c.relname) FROM pg_locks l "
    "JOIN pg_class c ON c.oid = l.relation "
    "LEFT JOIN pg_index i ON i.indexrelid = c.oid "
    "LEFT JOIN pg_class t ON t.oid = i.indrelid "
    "WHERE l.pid = pg_backend_pid() AND coalesce(t.relname, c.relname) LIKE 'memories\\_p\\_%'"
)


async def test_an_operation_s_deletion_checks_only_its_story_s_partition(
    engine: AsyncEngine,
) -> None:
    """#784 (ADR-188): the ``operations`` foreign key of ``memories`` is ``(operation_id,
    story_id)``, so the check a deleted operation runs (no memory may name it) reads its own
    story's partition: keyed by ``operation_id`` alone it planned over every story's partition
    and locked each one and its indexes, which ran the shared lock table out ("out of shared
    memory") once a database held a thousand stories. Every connection plans custom
    (``plan_cache_mode``), so the check's cached plan stays pruned past the fifth run, when it
    would otherwise go generic. Complement: the story's own partition is checked."""
    async with engine.connect() as conn:
        mine = await create_story(conn, principal=MEMORY_PRINCIPAL)
        other = await create_story(conn, principal=MEMORY_PRINCIPAL)
        await conn.commit()
    await derived_memory(engine, mine, "Mine.", [])
    await derived_memory(engine, other, "Another story's.", [])
    async with engine.connect() as conn:
        for _ in range(7):  # past the plan cache's five custom plans
            async with conn.begin() as tx:
                operation = new_ulid()
                await conn.execute(
                    text(
                        "INSERT INTO operations (operation_id, story_id, kind, principal) "
                        "VALUES (:o, :s, 'maintenance', :p)"
                    ),
                    {"o": operation, "s": mine, "p": MEMORY_PRINCIPAL},
                )
                await conn.execute(
                    text("DELETE FROM operations WHERE operation_id = :o"), {"o": operation}
                )
                locked = set(await conn.scalars(_LOCKED_PARTITIONS))
                await tx.rollback()
            assert locked == {partition_name(mine)}, len(locked)
        assert await conn.scalar(text("SHOW plan_cache_mode")) == "force_custom_plan"


async def test_a_prune_deletes_only_the_doomed_memories(engine: AsyncEngine) -> None:
    """#784: a prune deletes memories by ``id``, the first column of their ``(id, story_id)``
    key, so a discarded turn's memory goes and the kept turn's stays (keyed on ``story_id``, it
    would delete every memory of the story)."""
    w = await _structured_world(engine)
    story, cal = w.story_id, w.characters["Cal"]
    _, kept = await turn(engine, story, actor=cal, say="One.", reply=None)
    _, doomed = await turn(engine, story, actor=cal, say="Two.", reply=None)
    assert kept
    assert doomed
    await timeline.truncate(
        engine, story, timeline.TruncateRequest(to_turn=1), principal=MEMORY_PRINCIPAL
    )
    outcome = await prune.prune(
        engine, story, prune.PruneRequest(ignore_warnings=True), principal=MEMORY_PRINCIPAL
    )
    assert outcome.applied
    assert outcome.result is not None
    assert outcome.result.deleted["rows_by_table"]["memories"] == len(doomed)
    assert set(await memory_rows(engine, story)) == {m.id for m in kept}


@pytest.mark.part("M4", "FR-TURN-4")
async def test_u_11__latent(pg_url: str, engine: AsyncEngine) -> None:
    """A structured turn's ``latent`` beat (FR-TURN-4; #150) routes to canon with the scope it
    declares (``characters``: Ada alone), never to a memory, and no character viewpoint's
    message or history shows it, while an omniscient read returns it with its scope. A
    ``latent`` that declares nothing normalizable is kept as an ``objective`` episodic memory
    instead, reported ``latent_unnormalized`` (complement: no fact)."""
    settings = auth_settings(pg_url, model_adapter="stub")
    async with respond_client(settings, engine) as (client, epistrel):
        story, ids = await structured_story(client, "Wren", "Ada")
        wren, ada = ids["Wren"], ids["Ada"]
        await place(engine, story, "cellar")
        secret, loose = "Ada hid the ledger in the cellar.", "Something stirs below."
        epistrel.models.stub.script(
            "generation",
            [
                render(
                    beat("say", "Nothing to see.", intent="sincere"),
                    beat(
                        "latent",
                        secret,
                        visibility={"scope": "characters", "characters": [ada]},
                        propositions=[claim("Ada", "located_at", "cellar")],
                    ),
                    beat("latent", loose),
                )
            ],
        )
        response = await respond_turn(client, story, body(wren, "Ada?"))
        assert response.status_code == 200, response.text
        played = response.json()
        assert "latent_unnormalized" in played["degradation"]
        assert secret not in played["message"]["text"]
        assert all(b["channel"] != "latent" for b in played["beats"])
        facts = await rows(
            engine,
            "SELECT visibility, beat FROM facts WHERE story_id = :s AND provenance = 'render'",
            s=story,
        )
        assert [(f.visibility, f.beat) for f in facts] == [
            ({"scope": "characters", "characters": [ada]}, 3)
        ]
        memories = await rows(
            engine,
            "SELECT text, visibility, beat FROM memories WHERE story_id = :s ORDER BY beat",
            s=story,
        )
        assert [(m.beat, m.visibility) for m in memories if m.text == loose] == [
            (4, {"scope": "objective"})
        ]
        assert all(secret not in m.text for m in memories)
        for viewpoint in (f"character:{wren}", f"character:{ada}"):
            items = await history(client, story, viewpoint)
            assert all(i["channel"] != "latent" for i in items)
            assert all(secret not in i["text"] for i in items)
        omniscient = [i for i in await history(client, story, "omniscient") if i["text"] == secret]
        assert [i["visibility"] for i in omniscient] == [
            {"scope": "characters", "characters": [ada]}
        ]


# -- I-09 (M4) ---------------------------------------------------------------------------------

LINDA = "Linda May"
"""The subject: "May" is also a common word, so "May the rain stop." is a candidate."""


@pytest.mark.part("M4", "FR-ADMIN-2")
async def test_i_09__memories(pg_url: str, engine: AsyncEngine) -> None:
    """Erase Linda: no memory names her afterwards, in any case-folded form (ADR-156), and
    erasure's residue scan reports 0; the memories she voiced or holds are deleted with
    markers; a memory that names her is redacted in place, its vector nulled in the erasure's
    transaction; the candidate ("May the rain stop.") is listed by the dry run and erased only
    once confirmed. Complement: a memory that never names her survives byte-identical, its
    vector included. A later write naming her is refused."""
    settings = e.erasure_settings(pg_url)
    async with respond_client(settings, engine) as (client, _):
        story, cast = await new_rest_story(client, "Wren", LINDA, "Ty")
        await use_structured(engine, story)
        linda, ty, wren = cast[LINDA], cast["Ty"], cast["Wren"]
        _, named = await turn(
            engine, story, actor=wren, say="I saw Linda May at the well.", reply=None
        )
        _, folded = await turn(
            engine, story, actor=wren, say="LINDA MAY is late again.", reply=None
        )
        voiced_op, voiced = await turn(
            engine, story, say=None, reply="I am moving to Leeds.", voiced=[linda]
        )
        _, candidate = await turn(engine, story, say=None, reply="May the rain stop.")
        _, kept = await turn(engine, story, actor=ty, say=None, do="waters the garden", reply=None)
        held = await derived_memory(
            engine,
            story,
            "She keeps a list of debts.",
            [(await event_ids(engine, voiced_op.operation_id))["message_rendered"]],
            holder=linda,
        )
        await embed_all(engine, story)
        before = await memory_rows(engine, story)

        listed = await e.erase(client, "character", linda, story, dry_run=True)
        assert any(c["record_table"] == "memories" for c in listed["candidates"])
        assert listed["records"].get("memories", 0) >= 1
        done = await e.erase(client, "character", linda, story, confirm_all=True)
        assert done["residue"] == 0
        assert done["candidates_remaining"] == 0

    after = await memory_rows(engine, story)
    gone = {voiced[0].id, held}
    assert set(before) - set(after) == gone
    markers = await rows(
        engine,
        "SELECT payload FROM events WHERE story_id = :s AND type = 'erasure_marker' "
        "AND payload->>'record_table' = 'memories'",
        s=story,
    )
    assert {m.payload["record_id"] for m in markers} == gone
    for memory in (named[0], folded[0], candidate[0]):
        row = after[memory.id]
        assert "[erased]" in row.text
        assert row.embedding is None
        assert row.embedding_model_version is None
    assert after[named[0].id].text == "Wren says: I saw [erased] at the well."
    # Zero residue in memories, in every case-folded form; no vector of a touched memory left.
    residue = await e.residue(engine, story, ["Linda", "linda", "LINDA", "Linda May"])
    assert residue.get("memories", 0) == 0
    assert all(
        "linda" not in r.text.casefold() and "may the" not in r.text.casefold()
        for r in after.values()
    )
    # Complement: the memory that never named her is byte-identical, vector included.
    assert after[kept[0].id]._asdict() == before[kept[0].id]._asdict()
    assert after[kept[0].id].vector == "[0.25,0.5,0.75]"
    # The resurrection guard: an engine-written beat naming her is refused.
    with pytest.raises(ErasedSubjectReferenced):
        await turn(engine, story, say=None, reply="Linda May returns.")


async def test_the_trust_tier_is_derived_from_the_provenance() -> None:
    """Each provenance maps to one trust tier, mechanically."""
    assert {p.value: records.trust_tier_of(p).value for p in RecordProvenance} == {
        "author": "author",
        "seed": "author",
        "system_consolidated": "engine",
        "in_world": "in_world",
        "render": "in_world",
        "director": "in_world",
        "player": "in_world",
        "external": "external",
        "resolution": "engine",
        "backfill": "backfill",
        "consumer_purpose": "in_world",
    }


async def test_a_memory_kind_is_one_of_the_tiers() -> None:
    """The tiers are FR-MEM-1..3's; only the episodic writer ships here."""
    assert [k.value for k in MemoryKind] == ["episodic", "semantic", "reflection"]
    assert frozenset({"say", "do", "narration"}) == records.OBSERVABLE


async def test_the_lite_path_is_untouched(engine: AsyncEngine) -> None:
    """A Lite story's turns through the Lite pipeline's own events leave ``memories`` empty:
    nothing in the Lite path calls the writer."""
    story = await new_story(engine)
    await play_turn(engine, story, "hello")
    assert await memory_rows(engine, story) == {}
