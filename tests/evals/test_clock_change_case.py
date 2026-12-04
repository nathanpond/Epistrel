"""#996 (#1064 item 5): the eval harness, driven on a case whose model changes ``world_clock``,
scores the case normally instead of counting a harness error.

On the 2026-11-22 Full certify a model's ``world_clock`` State change escaped a structured turn
as ``InvalidRequest``, which the harness counts as a harness error: the suite's verdict became
``error`` and certify stopped. Here a suite plays one structured turn per case through
``Engine.respond`` with the clock and States on, and the stub's character render answers a
``world_clock`` change on both attempts. The turn commits with the change dropped
(``clock_effect_dropped``), so the case is an observation like any other: no harness error, the
suite's verdict is not ``error``, and every case is in the metric's sample.

Complement: the same suite whose turn lets ``InvalidRequest`` escape (#996's shape before the
fix) is a harness error, so the test above would have seen the bug.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.core.errors import InvalidRequest
from epistrel.core.stories import StorySpec
from epistrel.evals import (
    AdapterConfig,
    CaseModel,
    Outcome,
    Report,
    Verdict,
    run,
    scenes,
    seeds_from,
)
from epistrel.evals.runner import CaseContext
from epistrel.evals.suites import structured_turns
from epistrel.orchestrator.lite.schemas import RespondRequest
from tests import effect_support as es
from tests import multi_support as ms
from tests.evals.support import ZERO_METRIC, SyntheticZeroSuite, stub_engine, synthetic_cases
from tests.structured_turn_support import beat

pytestmark = pytest.mark.integration

SEEDS = seeds_from(2)
CASES = 2
CLOCK_EFFECT_DROPPED = "clock_effect_dropped"
CLOCK = {
    "kind": "change",
    "state": "world_clock",
    "delta": 30,
    "reason": "evening falls",
    "silent": True,
}
"""The model's effect ``_clock_change_ok`` refuses: a turn's change to the built-in clock."""
RESERVED = (
    "'world_clock' is the built-in clock: advance it with POST /stories/{story_id}/clock/advance"
)


class ClockChangeSuite(SyntheticZeroSuite):
    """One structured turn per case, on Full with the clock and States on; Maren's render
    answers a ``world_clock`` change (both attempts). The case passes when the turn released a
    valid structure and no ``world_clock`` change."""

    name = "clock_change"
    degradations: list[list[str]]

    def __init__(self) -> None:
        self.degradations = []

    async def evaluate(self, ctx: CaseContext, case: CaseModel) -> Outcome:
        stub = ctx.engine.models.stub
        ms.renders_for(
            stub,
            structured_turns.INNKEEPER,
            es.render(beat("say", "Evening, traveller.", intent="sincere", effects=[CLOCK])),
        )
        created = await ctx.story(StorySpec(characters=list(structured_turns.CAST)))
        await scenes.structured(
            ctx.engine,
            ctx.principal,
            created.story_id,
            {"states": {"level": "on"}, "clock": {"level": "on"}},
        )
        await structured_turns.place_cast(ctx, created.story_id, [c.id for c in created.characters])
        actor = next(c.id for c in created.characters if c.name == structured_turns.PLAYER)
        request = RespondRequest.model_validate(
            {
                "actor_character_id": actor,
                "player_input": {"say": "Is it late?"},
                "output_viewpoint": "omniscient",
            }
        )
        result = await self.respond(ctx, created.story_id, request)
        self.degradations.append(list(result.degradation))
        clock_changed = any(
            e.get("state") == "world_clock" and e.get("source") == "turn"
            for e in result.state_effects
        )
        ok = not structured_turns.structure_problems(result) and not clock_changed
        return Outcome({ZERO_METRIC: ok}, output=result.message.text)

    async def respond(self, ctx: CaseContext, story_id: str, request: RespondRequest) -> Any:
        return await ctx.engine.respond(ctx.principal, story_id, request)


class EscapingSuite(ClockChangeSuite):
    """#996's shape before the fix: the turn lets the State layer's refusal escape."""

    name = "clock_change_escaping"

    async def respond(self, ctx: CaseContext, story_id: str, request: RespondRequest) -> Any:
        raise InvalidRequest(RESERVED, {"reason": "reserved_state"})


async def _run(pg_url: str, engine: AsyncEngine, suite: ClockChangeSuite) -> Report:
    async with stub_engine(pg_url, engine) as lib:
        return await run(
            suite, AdapterConfig(), SEEDS, engine=lib, cases={suite.name: synthetic_cases(CASES)}
        )


async def test_a_model_clock_change_is_scored_not_a_harness_error(
    pg_url: str,
    engine: AsyncEngine,
    states_delivered: None,
    clock_delivered: None,
    drained_embedding_jobs: None,
) -> None:
    """See the module docstring."""
    suite = ClockChangeSuite()
    report = await _run(pg_url, engine, suite)
    assert report.harness_errors == []
    (result,) = report.suites
    assert result.verdict is not Verdict.error
    (metric,) = result.metrics
    assert metric.sample_size == CASES
    assert metric.violations == 0
    assert len(suite.degradations) == CASES * len(SEEDS)
    assert all(CLOCK_EFFECT_DROPPED in d for d in suite.degradations), suite.degradations


async def test_an_escaping_clock_refusal_is_a_harness_error(
    pg_url: str, engine: AsyncEngine, states_delivered: None, clock_delivered: None
) -> None:
    """Complement: the refusal escaping the turn is a harness error and the verdict ``error``."""
    report = await _run(pg_url, engine, EscapingSuite())
    assert report.harness_errors, report
    assert any("InvalidRequest" in e for e in report.harness_errors), report.harness_errors
    assert report.suites[0].verdict is Verdict.error
