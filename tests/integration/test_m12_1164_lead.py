"""#1164 (ADR-258; NFR-PERF-9, FR-MULTI-11, FR-EXT-16, FR-RESP-1): early delivery of the first
speaker's clean leading beats.

Under ``delivery = progressive`` and ``early_delivery = lead`` the first primary's render may
commit as two speaker stages: its lead (the longest run of its beats from the first that phase A
settled with no extraction, no effects, no failed check and no settlement change) is verified,
settled and committed before the rest of the render is extracted; the rest commits as a second
stage of the same primary, whose ``speaker` entry and ``speaker_delivered`` carry
``continues: true``. The stub plays every turn; a held ``extraction_backstop`` call (``hold``)
shows what is committed while the extraction runs.

- ``test_m12_1164_lead_before_extraction``: the lead (a ``do`` gesture) is committed, in
  storage and history, while the extraction of the flagged line is still held; the call order
  and the stage's commit time put it before the extraction's answer; the second stage
  continues; ``multi.lead`` and the metric record it.
- ``test_m12_1164_flagged_first_beat`` (complement): a flagged first beat delivers nothing
  early, and the primary is one stage.
- ``test_m12_1164_repaired_tail`` (complement): the later beat contradicted and repaired, or
  turned into the fallback (dropped: the speaker has a real line), leaves part 1 byte-identical
  in storage, on the stream's replay and in history.
- ``test_m12_1164_copied_tail`` (complement): a later beat copying another speaker's line is
  dropped; part 1 is unchanged.
- ``test_m12_1164_no_lead``: a leading beat with an effect, a flagged narrator beat, and a
  render released as the safe fallback deliver nothing early.
- ``test_m12_1164_rebase_at_tail`` and ``test_m12_1164_rebase_at_lead``: a ``Regenerate`` at
  the second stage's commit keeps the lead as the primary's whole part (``lead_tail_dropped``)
  and the next primary plays; one at the lead's commit restarts the turn.
- ``test_m12_1164_deadline_after_lead`` and ``test_m12_1164_interrupted``: the turn ends
  ``incomplete`` with the lead delivered.
- ``test_m12_1164_equivalent``: under ``off`` the recorded #1163 signature is unchanged; under
  ``lead`` the verdicts, beliefs and ``used_by_kind`` equal ``off``'s, part boundaries aside.
- ``test_m12_1164_stream``: the stream's parts, the forward-only viewpoint filter at the split,
  ``continues`` and a ``delivered`` list naming the speaker once.
- ``test_m12_1164_setting``: the setting round-trips, ``lead`` without progressive delivery is
  422, and the Interactive preset defaults to ``lead``.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator.models.metrics import sample
from tests.auth_support import auth_settings
from tests.detection_support import claims_answer
from tests.event_support import rows
from tests.profile_support import store_overrides
from tests.respond_support import body, respond, respond_client
from tests.story_support import READ, WRITE
from tests.structured_turn_support import beat, render, structured_story, turn_report

pytestmark = pytest.mark.integration

SMILE = "Maren smiles at the window."
COUSIN = "Linda is my cousin."
NOTE = "Maren folds the letter twice."
SPEAKER = "speaker"
LEAD = {"delivery": "progressive", "early_delivery": "lead"}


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


COUSIN_CLAIM = claims_answer(extracted("Linda is my cousin", "Linda", "cousin_of", "Maren"))


async def _story(client: Any, engine: AsyncEngine, **settings: Any) -> tuple[str, dict[str, str]]:
    """Wren (the player), Maren and Linda, gated extraction, with the story settings given
    (progressive delivery with ``lead`` unless given)."""
    story, ids = await structured_story(client, "Wren", "Maren", "Linda")
    await store_overrides(engine, story, {"verification": {"extraction_mode": "gated"}})
    patched = await client.patch(f"/stories/{story}/settings", json=settings or LEAD, headers=WRITE)
    assert patched.status_code == 200, patched.text
    return story, ids


async def _turn_op(engine: AsyncEngine, story: str) -> Any:
    found = await rows(
        engine,
        "SELECT operation_id, status::text AS status, turn_stage::text AS turn_stage, "
        "narrative_turn, timeline_revision, stage_log, attempts FROM operations "
        "WHERE story_id = :s AND kind = 'turn' AND status <> 'queued' "
        "ORDER BY narrative_turn DESC, turn_variant DESC LIMIT 1",
        s=story,
    )
    return found[0]


def _speakers(op: Any) -> list[dict[str, Any]]:
    return [dict(e) for e in op.stage_log or [] if e.get("stage") == SPEAKER]


async def _beats(engine: AsyncEngine, story: str, turn: int) -> list[tuple[int, str, str]]:
    """The turn's committed beats (number, kind, text), in beat order."""
    found = await rows(
        engine,
        "SELECT beat, type, payload FROM events WHERE story_id = :s AND narrative_turn = :t "
        "AND beat > 1 AND type LIKE 'structured_%' ORDER BY beat",
        s=story,
        t=turn,
    )
    return [(int(r.beat), str(r.type), json.dumps(r.payload, sort_keys=True)) for r in found]


async def _history_texts(client: Any, story: str, turn: int) -> list[str]:
    response = await client.get(
        f"/stories/{story}/history", params={"viewpoint": "omniscient"}, headers=READ
    )
    assert response.status_code == 200, response.text
    return [i["text"] for i in response.json()["items"] if i["turn"] == turn]


# -- the lead is delivered before the extraction ends -------------------------------------------


async def test_m12_1164_lead_before_extraction(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _story(client, engine)
        stub.reset()
        stub.script(
            "generation", [render(beat("do", SMILE), beat("say", COUSIN, intent="sincere"))]
        )
        stub.script("extraction_backstop", [COUSIN_CLAIM])
        delivered = sample("epistrel_progressive_lead_total", outcome="delivered")
        latch = stub.hold("extraction_backstop")
        playing = asyncio.create_task(respond(client, story, body(ids["Wren"], "Well?")))
        await asyncio.wait_for(latch.entered.wait(), 60)
        # The extraction is still running: the lead is committed and visible already.
        op = await _turn_op(engine, story)
        (first,) = _speakers(op)
        assert first["character_id"] == ids["Maren"]
        assert "continues" not in first
        assert op.turn_stage == "intent_committed"
        texts = await _history_texts(client, story, op.narrative_turn)
        assert SMILE in texts
        assert COUSIN not in texts
        purposes = [c.purpose for c in stub.calls]
        assert purposes[-1] == "extraction_backstop"
        held_at = asyncio.get_running_loop().time()
        latch.release()
        answer = await asyncio.wait_for(playing, 60)
        assert answer.status_code == 200, answer.text
        assert asyncio.get_running_loop().time() >= held_at
        op = await _turn_op(engine, story)
        speakers = _speakers(op)
        assert [(s["character_id"], s.get("continues")) for s in speakers] == [
            (ids["Maren"], None),
            (ids["Maren"], True),
        ]
        assert speakers[0]["last_beat"] < speakers[1]["last_beat"]
        assert speakers[0]["at"] <= speakers[1]["at"]
        found = [(b["beat"], b["kind"]) for b in answer.json()["beats"]]
        assert found[:3] == [(1, "player_input"), (2, "beat_do"), (3, "beat_say")]
        assert answer.json()["beats"][1]["text"] == SMILE
        assert speakers[0]["last_beat"] == 2
        assert speakers[1]["last_beat"] == 3
        report = await turn_report(engine, story)
        assert report["multi"]["lead"] == {"delivered": True, "beats": 1, "stop": "extraction"}
        assert [p["character_id"] for p in report["multi"]["parts"]] == [
            ids["Maren"],
            ids["Maren"],
        ]
        assert report["time_to_first_delivery_ms"] is not None
        assert sample("epistrel_progressive_lead_total", outcome="delivered") == delivered + 1
