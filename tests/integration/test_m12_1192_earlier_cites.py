"""#1192 (#1174, ADR-261 decision 2; FR-TURN-8, FR-VERIFY-10, FR-MULTI-11): under
``early_delivery = stream`` a claim of the streamed render reads only its speaker's earlier
thoughts, even when the claim's beat is checked with the whole render rather than as a
streamed lead.

``test_m12_1174_earlier_thoughts`` puts Bobby's "Florida" say first, so it is the streamed lead
and its verdict comes from the lead's own check. Here the say is checked by the whole render's
check, in two shapes:

- ``cue``: the render opens with a ``do`` holding an inner-state cue, which waits, so no lead
  streams and the render's end decides the turn (the say is its second beat).
- ``tail``: the render opens with a plain ``say`` that is delivered as the streamed lead; the
  "Florida" say sits in the rest of the render after it.

In both, a later ``think`` cites the misinforming say. Under ``stream`` the claim does not read
that later thought, so its licence is not ``cited``. The complement under ``lead``: the same
render's claim reads the later thought, and its licence is ``cited``.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator.structured import progressive
from tests.auth_support import auth_settings
from tests.integration import test_m12_1164_lead as lead_suite
from tests.progressive_support import Probe
from tests.respond_support import body, respond, respond_client
from tests.scenario import test_s_selfjustify as selfjustify
from tests.structured_turn_support import beat, render, turn_report

pytestmark = pytest.mark.integration

CUE = "Bobby wonders whether the letter arrived."
"""A ``do`` with an inner-state cue: the streamed lead waits before it."""
GREETING = "Good evening to you."
"""A plain ``say``: it streams as the lead."""


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@pytest.fixture(autouse=True)
async def _probed(engine: AsyncEngine) -> AsyncIterator[Probe]:
    """#1112's invariant on every turn here, as in the #1174 tests."""
    probe = Probe()
    with progressive.observe_settles(probe.observe):
        yield probe
    await probe.check(engine)


def _opening(case: str) -> dict[str, Any]:
    if case == "cue":
        return beat("do", CUE)
    return beat("say", GREETING, intent="sincere")


async def _cited(settings: Settings, engine: AsyncEngine, value: str, case: str) -> dict[str, Any]:
    """S-SELFJUSTIFY (c), the salient witness: Bobby's render opens with ``case``'s beat, then
    says "Florida", then thinks of the misinforming say, citing it, under ``early_delivery =
    value``: his claim's speech verdict and ``multi.lead``."""
    async with respond_client(settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        edu = await selfjustify._story(client, engine)
        said = await selfjustify._misinform(engine, edu, eager=True)
        await lead_suite._patch_ok(
            client, edu.story_id, {"delivery": "progressive", "early_delivery": value}
        )
        stub.reset()
        stub.script(
            "generation",
            [
                render(
                    _opening(case),
                    beat(
                        "say",
                        selfjustify.FLORIDA_LINE,
                        intent="sincere",
                        propositions=[selfjustify._degree("Florida")],
                    ),
                    beat("think", selfjustify.REMEMBER, cites=[said]),
                )
            ],
        )
        response = await respond(client, edu.story_id, body(edu.cal, "Where did you study?"))
        assert response.status_code == 200, response.text
        found = await selfjustify._speech(engine, edu.story_id)
        report = await turn_report(engine, edu.story_id)
        return {"speech": found, "said": said, "lead": report["multi"]["lead"]}


@pytest.mark.parametrize("case", ["cue", "tail"])
async def test_m12_1192_earlier_cites_in_whole_check(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None, case: str
) -> None:
    """FR-TURN-8, FR-VERIFY-10, FR-MULTI-11: see the module docstring."""
    streamed = await _cited(stub_settings, engine, "stream", case)
    lead = await _cited(stub_settings, engine, "lead", case)
    for found in (streamed, lead):
        speech = found["speech"]
        assert (speech["classification"], speech["belief_relation"]) == (
            "sincere_error",
            "consistent",
        )
        assert (speech["licence"]["kind"], speech["licence"]["antecedent"]["id"]) == (
            "testimony",
            found["said"],
        )
    assert streamed["lead"]["mode"] == "stream"
    if case == "tail":
        # The opening say was the streamed lead; the claim's beat came after it.
        assert streamed["lead"]["delivered"] is True
        assert streamed["lead"]["beats"] == 1
    # The later thought cites the licence's antecedent: only ``lead`` reads it.
    assert streamed["speech"]["licence"]["cited"] is False
    assert lead["speech"]["licence"]["cited"] is True
