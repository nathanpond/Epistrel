"""#1173 (ADR-261; NFR-PERF-9, FR-MULTI-11): the setting value ``early_delivery: stream``.

``stream`` (#1158) will stream the first primary's render to the engine and check each beat as
it completes. #1173 adds the value only: it is wired as ``lead`` is (the story settings, the
scenario's ``story_settings_defaults``, the 422 without progressive delivery), and until #1174
lands it behaves exactly as ``lead`` (``progressive.early_delivery_of`` resolves it to ``lead``).

- ``test_m12_1173_stream_setting``: ``stream`` round-trips through the settings API; without
  ``delivery: progressive`` it is 422 ``early_delivery_conflict`` whichever is written second;
  a scenario's ``story_settings_defaults`` accepts it with progressive delivery and refuses it
  without (the same reason).
- ``test_m12_1173_stream_resolves_to_lead``: ``early_delivery_of`` answers ``lead`` for
  ``stream`` under progressive delivery and ``off`` under ``whole``, whatever the profile.
- ``test_m12_1173_stream_is_lead``: the same scripted turn played under ``lead`` and under
  ``stream`` commits the same speaker stages (the lead, then the rest with ``continues``), the
  same beats, the same ``multi.lead`` and the same lead metric outcome, and the first render
  carries the opener steer (ADR-259) in both.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.catalog.scenario_models import StorySettingsDefaults
from epistrel.core.settings_schema import EARLY_DELIVERY_CONFLICT, StorySettings
from epistrel.orchestrator.models.metrics import sample
from epistrel.orchestrator.structured import progressive
from epistrel.orchestrator.structured.render import OPENER_INSTRUCTION
from epistrel.testing.profiles import interactive
from tests.auth_support import auth_settings
from tests.integration import test_m12_1164_lead as lead_suite
from tests.respond_support import body, respond, respond_client
from tests.story_support import READ, WRITE
from tests.structured_turn_support import beat, render, structured_story, turn_report

pytestmark = pytest.mark.integration

SMILE = lead_suite.SMILE
COUSIN = lead_suite.COUSIN
LEAD_TOTAL = lead_suite.LEAD_TOTAL


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


async def test_m12_1173_stream_setting(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    async with respond_client(stub_settings, engine) as (client, _):
        story, _ids = await structured_story(client, "Wren", "Maren", "Linda")

        async def patch(**values: Any) -> Any:
            return await client.patch(f"/stories/{story}/settings", json=values, headers=WRITE)

        async def current() -> Any:
            read = await client.get(f"/stories/{story}/settings", headers=READ)
            assert read.status_code == 200, read.text
            return read.json()["settings"]["early_delivery"]

        refused = await patch(early_delivery="stream")
        assert refused.status_code == 422, refused.text
        assert refused.json()["error"]["details"]["reason"] == EARLY_DELIVERY_CONFLICT
        assert refused.json()["error"]["details"]["field"] == "body.early_delivery"
        assert await current() is None
        assert (await patch(delivery="progressive", early_delivery="stream")).status_code == 200
        assert await current() == "stream"
        # Written the other way round: leaving progressive delivery while ``stream`` is set.
        refused = await patch(delivery="whole")
        assert refused.status_code == 422, refused.text
        assert refused.json()["error"]["details"]["reason"] == EARLY_DELIVERY_CONFLICT
        assert await current() == "stream"
        assert (await patch(early_delivery="lead")).status_code == 200
        assert await current() == "lead"
        assert (await patch(early_delivery="stream")).status_code == 200
        assert await current() == "stream"
        assert (await patch(early_delivery=None)).status_code == 200
        assert await current() is None

    # A scenario's defaults: the same rule, the same reason.
    accepted = StorySettingsDefaults.model_validate(
        {"delivery": "progressive", "early_delivery": "stream"}
    )
    assert accepted.early_delivery == "stream"
    for delivery in (None, "whole"):
        with pytest.raises(ValidationError) as caught:
            StorySettingsDefaults.model_validate({"delivery": delivery, "early_delivery": "stream"})
        assert [e["type"] for e in caught.value.errors()] == [EARLY_DELIVERY_CONFLICT]


def test_m12_1173_stream_resolves_to_lead() -> None:
    """NFR-PERF-9: see the module docstring."""
    streamed = StorySettings.model_validate({"delivery": "progressive", "early_delivery": "stream"})
    for profile in (None, interactive(), "full"):
        assert progressive.early_delivery_of(streamed, profile) == progressive.LEAD, profile
    whole = StorySettings.model_validate({"delivery": "whole"})
    whole_streamed = whole.model_copy(update={"early_delivery": "stream"})
    assert progressive.early_delivery_of(whole_streamed, interactive()) == progressive.OFF
    with pytest.raises(ValidationError):
        StorySettings.model_validate({"delivery": "whole", "early_delivery": "stream"})


async def _played(
    settings: Settings, engine: AsyncEngine, value: str
) -> tuple[dict[str, Any], list[bool]]:
    """One turn, a clean ``do`` lead then a line the extraction reads, under ``value``: the
    speaker stages (whether Maren's, ``continues``, ``last_beat``), the answered beats,
    ``multi.lead``, and whether each ``generation`` call carried the opener steer."""
    async with respond_client(settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        story, ids = await lead_suite._story(
            client, engine, delivery="progressive", early_delivery=value
        )
        stub.reset()
        stub.script(
            "generation", [render(beat("do", SMILE), beat("say", COUSIN, intent="sincere"))]
        )
        stub.script("extraction_backstop", [lead_suite.COUSIN_CLAIM])
        answer = await respond(client, story, body(ids["Wren"], "Well?"))
        assert answer.status_code == 200, answer.text
        op = await lead_suite._turn_op(engine, story)
        stages = [
            (s["character_id"] == ids["Maren"], s.get("continues"), s["last_beat"])
            for s in lead_suite._speakers(op)
        ]
        beats = [(b["beat"], b["kind"], b.get("text")) for b in answer.json()["beats"]]
        report = await turn_report(engine, story)
        openers = [
            OPENER_INSTRUCTION in "\n".join(m.content for m in c.messages)
            for c in stub.calls
            if c.purpose == "generation"
        ]
        return {"stages": stages, "beats": beats, "lead": report["multi"]["lead"]}, openers


async def test_m12_1173_stream_is_lead(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """NFR-PERF-9, FR-MULTI-11: see the module docstring."""
    before = sample(LEAD_TOTAL, outcome="delivered")
    lead, lead_openers = await _played(stub_settings, engine, "lead")
    streamed, stream_openers = await _played(stub_settings, engine, "stream")
    assert sample(LEAD_TOTAL, outcome="delivered") == before + 2
    assert lead["stages"] == [(True, None, 2), (True, True, 3)]
    assert lead["lead"] == {"delivered": True, "beats": 1, "stop": "extraction"}
    assert streamed == lead
    assert lead_openers == stream_openers == [True]
