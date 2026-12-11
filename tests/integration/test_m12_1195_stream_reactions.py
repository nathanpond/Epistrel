"""#1195 (ADR-270; FR-MULTI-9, #1019): a reaction narrated in the first primary's opening ``do``
is never delivered before the reaction rules decide it, under every delivery: ``whole``,
progressive with no early delivery (``off``), ``lead`` and ``stream``. Under ``stream`` the lead
streamed beat by beat and used to commit the ``do`` whole; it now stops at a ``do`` whose prose
narrates another cast member, and the render's end decides the lead, as under ``lead``.

- ``test_m12_1195_silent``: Ada is fixed ``silent``; Bobby's opening ``do`` narrates her glance.
  The sentence is cut and dropped ``fixed_role``: no committed beat holds it.
- ``test_m12_1195_reactive``: Ada is present and reactive; the same sentence is cut from Bobby's
  beat and committed once, as Ada's narrated reaction, with no regeneration (it was flagged as a
  copy of Bobby's line when the lead had delivered it).
- ``test_m12_1195_off_scene``: S-REACTIVE's two camps; Malik's opening ``do`` narrates Carlos,
  who is at the other camp: the sentence is cut and dropped ``not_present``.

No part marker: FR-MULTI-9's part is S-REACTIVE's; this guards a defect found in M12.
Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator.structured import progressive
from tests import multi_support as ms
from tests import reactive_support as rs
from tests.auth_support import auth_settings
from tests.event_support import rows
from tests.progressive_support import forced_progressive
from tests.respond_support import body, respond, respond_client
from tests.scenario import test_s_reactive as reactive
from tests.structured_turn_support import beat, turn_report

pytestmark = pytest.mark.integration

DELIVERIES = ("whole", "off", progressive.LEAD, progressive.STREAM)
GLASS = "Bobby sets down his glass."
ADA_GLANCES = "Ada glances up at the door."
MALIK_FIRE = "Malik stokes the fire."


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def _delivery(monkeypatch: pytest.MonkeyPatch, delivery: str) -> AbstractContextManager[object]:
    """``whole`` runs the story's own delivery; the others force a progressive turn."""
    if delivery == "whole":
        return nullcontext()
    return forced_progressive(monkeypatch, early=None if delivery == "off" else delivery)


async def _beat_texts(engine: AsyncEngine, story: str) -> list[tuple[str, str, str]]:
    found = await rows(
        engine,
        "SELECT type, character_id, payload->>'text' AS text FROM events WHERE story_id = :s "
        "AND type LIKE 'beat_%' ORDER BY seq",
        s=story,
    )
    return [(r.type, r.character_id, r.text) for r in found]


async def _bar_turn(
    stub_settings: Settings, engine: AsyncEngine, *, silent: bool
) -> tuple[str, dict[str, str], list[Any]]:
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        b = await rs.bar(client, engine)
        if silent:
            await rs.set_role(client, b.story_id, b["Ada"], "silent", fixed=True)
        stub.reset()
        ms.renders_for(
            stub,
            "Bobby",
            rs.render(
                beat("do", f"{GLASS} {ADA_GLANCES}"),
                beat("say", "Good game, everyone.", intent="sincere"),
            ),
        )
        ms.renders_for(stub, "Jenni", rs.render(beat("say", "Count me in.", intent="sincere")))
        answer = await respond(
            client,
            b.story_id,
            body(b["Cal"], "Well?", render_character_ids=[b["Bobby"], b["Jenni"]]),
        )
        assert answer.status_code == 200, answer.text
        ids = {name: b[name] for name in ("Ada", "Bobby")}
        return b.story_id, ids, list(stub.calls)


@pytest.mark.parametrize("delivery", DELIVERIES)
async def test_m12_1195_silent(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
    delivery: str,
) -> None:
    with _delivery(monkeypatch, delivery):
        story, ids, _ = await _bar_turn(stub_settings, engine, silent=True)
    texts = await _beat_texts(engine, story)
    assert not [t for t in texts if ADA_GLANCES in (t[2] or "")], texts
    assert ("beat_do", ids["Bobby"], GLASS) in texts, texts
    assert (await turn_report(engine, story))["roles"]["dropped"] == {"fixed_role": 1}


@pytest.mark.parametrize("delivery", DELIVERIES)
async def test_m12_1195_reactive(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
    delivery: str,
) -> None:
    with _delivery(monkeypatch, delivery):
        story, ids, calls = await _bar_turn(stub_settings, engine, silent=False)
    texts = await _beat_texts(engine, story)
    holding = [t for t in texts if ADA_GLANCES in (t[2] or "")]
    assert [t[1] for t in holding] == [ids["Ada"]], texts
    assert ("beat_do", ids["Bobby"], GLASS) in texts, texts
    narrated = await rs.narrated(engine, story)
    assert [(n.character_id, n.text) for n in narrated] == [(ids["Ada"], ADA_GLANCES)]
    assert [c for c in calls if c.purpose == "regeneration"] == []


@pytest.mark.parametrize("delivery", DELIVERIES)
async def test_m12_1195_off_scene(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
    delivery: str,
) -> None:
    with _delivery(monkeypatch, delivery):
        async with respond_client(stub_settings, engine) as (client, epistrel):
            stub = epistrel.models.stub
            story, ids = await reactive._camps(client, engine)
            stub.reset()
            reactive._camp_renders(
                stub,
                rs.render(
                    beat("do", f"{MALIK_FIRE} {reactive.CARLOS_PROSE}"),
                    beat("say", reactive.GOOD_GAME, intent="sincere"),
                ),
            )
            turn = await reactive._camp_turn(client, story, ids)
    assert reactive.CARLOS_PROSE not in turn["message"]["text"]
    texts = await _beat_texts(engine, story)
    assert not [t for t in texts if t[1] == ids["Carlos"]], texts
    assert ("beat_do", ids["Malik"], MALIK_FIRE) in texts, texts
    assert (await turn_report(engine, story))["roles"]["dropped"] == {"not_present": 1}
