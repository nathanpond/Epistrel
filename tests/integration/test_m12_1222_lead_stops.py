"""#1222 (ADR-258, ADR-274; NFR-PERF-9, FR-VERIFY-10, FR-COMMIT-6): the lead's hallucination and
screened stops.

``find_lead`` (``orchestrator.structured.pipeline``) ends the lead before a beat that fails any
of three checks. The violation stop is pinned in ``test_m12_1164_lead``; these are the other two,
each under ``early_delivery = lead`` and ``stream``:

- ``test_m12_1222_hallucinated_deceptive_say``: Maren's first beat is a declared lie about
  Linda's age with no contrary belief behind it, about a value canon settles: a hallucination
  (FR-VERIFY-10), repaired. ``_violations`` waives a ``deceptive`` say (a lie stands), so only
  the hallucination stop keeps it from being delivered early: nothing leads.
- ``test_m12_1222_screened_binding``: S-KNOCK's resolved knock (Bobby knocked, known to him
  alone); Jenni's first beat settles it as the mailman, a second value for a fixed reference.
  The lead's own verification calls it ``novel``; only the commitment screen
  (``resolution.determined``, read by ``TurnCheck.prefix_screened``) finds the hidden conflict,
  which ``finish`` repairs. So nothing leads, and canon keeps one knocker.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator.structured import progressive
from tests.auth_support import auth_settings
from tests.event_support import rows
from tests.integration.test_m12_1164_lead import SMILE, _patch_ok, _regenerated
from tests.profile_support import store_overrides
from tests.progressive_support import Probe
from tests.respond_support import body, played, respond, respond_client
from tests.scenario.test_s_knock import _house, _knock, _knockers
from tests.story_support import override
from tests.structured_turn_support import (
    age_fact,
    beat,
    claim,
    render,
    structured_story,
    turn_report,
)

pytestmark = pytest.mark.integration

MODES = ("lead", "stream")
LIE = "Linda is seventy years old."
MAILMAN = "Jenni decides the mailman knocked."


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@pytest.fixture(autouse=True)
async def _probed(engine: AsyncEngine) -> Any:
    """#1112's invariant on every turn here (``tests.progressive_support.Probe``)."""
    probe = Probe()
    with progressive.observe_settles(probe.observe):
        yield probe
    await probe.check(engine)


def _nothing_led(report: dict[str, Any], mode: str) -> None:
    lead = report["multi"]["lead"]
    assert (lead["delivered"], lead["beats"], lead["stop"]) == (False, 0, "violation"), lead
    assert lead.get("mode") == ("stream" if mode == "stream" else None), lead


@pytest.mark.parametrize("mode", MODES)
async def test_m12_1222_hallucinated_deceptive_say(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None, mode: str
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await structured_story(client, "Wren", "Maren", "Linda")
        await store_overrides(
            engine,
            story,
            {
                "verification": {"extraction_mode": "gated"},
                "character_knowledge": {"partitions": True, "testimony": "defaulted"},
                "perception": {"level": "full"},
            },
        )
        await _patch_ok(client, story, {"delivery": "progressive", "early_delivery": mode})
        await age_fact(engine, story, ids["Linda"], 30)
        stub.reset()
        stub.script(
            "generation",
            [
                render(
                    beat(
                        "say", LIE, intent="deceptive", propositions=[claim("Linda", "age", "70")]
                    ),
                    beat("do", SMILE),
                )
            ],
        )
        stub.script("regeneration", [_regenerated("Linda looks well.")])
        answer = await respond(client, story, body(ids["Wren"], "How old is Linda?"))
        assert answer.status_code == 200, answer.text
        report = await turn_report(engine, story)
        (verdict,) = report["verify"]["verdicts"]
        assert verdict["speech"]["classification"] == "hallucination_repaired"
        assert verdict["speech"]["intent"] == "deceptive"
        assert [(r["tag"], r["beat"]) for r in report["repairs"]] == [("hallucination", 2)]
        _nothing_led(report, mode)
        assert LIE not in [b.get("text") for b in answer.json()["beats"]]


@pytest.mark.parametrize("mode", MODES)
async def test_m12_1222_screened_binding(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None, mode: str
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await _house(client, engine)
        wren, bobby = ids["Wren"], ids["Bobby"]
        await _knock(client, engine, stub, story, ids)
        stub.reset()
        bobby_knocks = claim("Bobby", "knocked_at", "the door")
        stub.script(
            "generation",
            [render(beat("do", "Bobby knocks at the door again.", propositions=[bobby_knocks]))],
        )
        await played(client, story, body(wren, "Who's there?", render_character_ids=[bobby]))
        (knocker,) = await _knockers(engine, story, ids)
        assert knocker.subject_id == bobby
        await override(client, story, {"verification": {"extraction_mode": "gated"}})
        await _patch_ok(client, story, {"delivery": "progressive", "early_delivery": mode})
        stub.reset()
        mailman = claim("the mailman", "knocked_at", "the door")
        stub.script(
            "generation",
            [render(beat("do", MAILMAN, propositions=[mailman]), beat("do", SMILE))],
        )
        stub.script("regeneration", [_regenerated("Jenni shrugs at the door.")])
        await played(client, story, body(wren, "Jenni, who was it?"))
        report = await turn_report(engine, story)
        _nothing_led(report, mode)
        (rejected,) = await rows(
            engine,
            "SELECT payload FROM events WHERE story_id = :s AND narrative_turn = 3 "
            "AND type = 'render_rejected'",
            s=story,
        )
        (verdict,) = rejected.payload["verdicts"]
        assert (verdict["kind"], verdict["cause"]) == ("contradicted", "hidden_conflict")
        assert [k.id for k in await _knockers(engine, story, ids)] == [knocker.id]
