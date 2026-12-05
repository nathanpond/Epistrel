"""``TurnBudget`` under overlapping model calls (#1116, ADR-238; NFR-PERF-6, FR-MODEL-12).

Every test overlaps real ``asyncio`` tasks, ordered by events so the interleaving is the one
named: a stage set in one task while another calls, a refund in one task after another's newer
claim, a release in one branch while another holds. Each asserts the complement too: the other
task's charge, claim or held slots are untouched. The sequential behaviour (one task, no
branch) stays the existing tests' (``test_turn_budget``, ``test_model_metrics``) and is
re-asserted here for the claim order and the call log.
"""

from __future__ import annotations

import asyncio

import pytest

from epistrel.config import Settings
from epistrel.orchestrator.budget import (
    COMPOSED,
    DIRECTOR_ORDER,
    EXTRACTION,
    FOLLOW_UP,
    POLISH,
    Claim,
    TurnBudget,
    run_branches,
)
from epistrel.orchestrator.models import metrics
from epistrel.orchestrator.models.access import ModelAccessLayer
from epistrel.orchestrator.models.metrics import ModelCall
from epistrel.orchestrator.models.registry import GenerationInputs, PlayerInput
from tests.auth_support import auth_settings

HELLO = GenerationInputs(player_input=PlayerInput(name="Player", say="hello"))


@pytest.fixture
def models(dummy_dsn: str) -> ModelAccessLayer:
    settings: Settings = auth_settings(dummy_dsn, model_adapter="stub")
    layer = ModelAccessLayer(settings)
    layer.bind(None)
    return layer


def _call(purpose: str, stage: str | None = None) -> ModelCall:
    return ModelCall(
        purpose=purpose,
        model="stub",
        attempt=1,
        outcome="ok",
        latency_ms=1,
        tokens_in=0,
        tokens_out=0,
        stage=stage,
    )


async def test_two_tasks_charging_different_kinds_at_once_are_each_charged_their_own() -> None:
    """A's call is made while B is inside ``charging(DIRECTOR_ORDER)``: a single shared stage
    would charge A's call to B's kind."""
    budget = TurnBudget(max_calls=10)
    b_charging, a_called = asyncio.Event(), asyncio.Event()
    seen: dict[str, str | None] = {}

    async def a() -> None:
        with budget.charging(POLISH):
            await b_charging.wait()
            seen["a"] = budget.kind_of("generation")
            budget.debit(purpose="generation")
            a_called.set()

    async def b() -> None:
        with budget.charging(DIRECTOR_ORDER):
            b_charging.set()
            await a_called.wait()
            seen["b"] = budget.kind_of("generation")
            budget.debit(purpose="generation")

    await asyncio.gather(a(), b())
    assert seen == {"a": POLISH, "b": DIRECTOR_ORDER}
    assert budget.used_by_kind == {POLISH: 1, DIRECTOR_ORDER: 1}
    # The complement: outside both blocks nothing is charged to either.
    assert budget.stage is None
    assert budget.kind_of("generation") == "render"


async def test_concurrent_calls_through_the_access_layer_report_their_own_stage(
    models: ModelAccessLayer,
) -> None:
    """The same overlap through ``ModelAccessLayer.send``: each ``model_calls`` entry names its
    own task's stage, and the merged log is in branch order (A, then B) though B's call ends
    last only because A waits for it to start."""
    budget = TurnBudget(max_calls=10)
    b_charging, a_done = asyncio.Event(), asyncio.Event()

    async def a() -> None:
        with budget.charging(POLISH):
            await b_charging.wait()
            await models.call("generation", HELLO, budget=budget)
            a_done.set()

    async def b() -> None:
        with budget.charging(FOLLOW_UP):
            b_charging.set()
            await a_done.wait()
            await models.call("generation", HELLO, budget=budget)

    with metrics.recording() as log:
        await run_branches(budget, [a, b])
    assert [c.stage for c in log.calls] == [POLISH, FOLLOW_UP]
    assert budget.used_by_kind == {POLISH: 1, FOLLOW_UP: 1}
    assert budget.used == 2


@pytest.mark.parametrize("by_token", [True, False])
async def test_a_refund_returns_its_own_claim_while_another_task_holds_a_newer_one(
    by_token: bool,
) -> None:
    """A spends a named extraction slot; B then spends a held slot; A refunds. The latest
    claim (LIFO) is B's held slot; A's refund must give back A's named slot instead, by token
    and by the token-less form alike."""
    budget = TurnBudget(max_calls=10)
    budget.reserve(EXTRACTION, 1)
    budget.held = 1
    a_claimed, b_claimed = asyncio.Event(), asyncio.Event()
    claims: dict[str, Claim] = {}

    async def a() -> None:
        claims["a"] = budget.debit(purpose="extraction_backstop")
        a_claimed.set()
        await b_claimed.wait()
        if by_token:
            budget.refund(claims["a"])
        else:
            budget.refund("extraction_backstop")

    async def b() -> None:
        await a_claimed.wait()
        claims["b"] = budget.debit(purpose="generation")
        b_claimed.set()

    await asyncio.gather(a(), b())
    assert claims["a"].spent == f"named:{EXTRACTION}"
    assert claims["b"].spent == "held"
    # A's slot is back; B's held slot is still spent (the complement).
    assert budget.named == {EXTRACTION: 1}
    assert budget.held == 0
    assert budget.used == 1
    assert budget.used_by_kind == {EXTRACTION: 0, "render": 1}


async def test_a_claim_is_given_back_once() -> None:
    budget = TurnBudget(max_calls=10)
    budget.held = 1
    claim = budget.debit(purpose="generation")
    budget.refund(claim)
    budget.refund(claim)
    assert (budget.used, budget.held, budget.used_by_kind) == (0, 1, {"render": 0})


async def test_a_release_in_one_branch_never_frees_another_branchs_held_slots() -> None:
    """A holds 2 for its regeneration; B holds 1 and releases to 0 (the output gate's
    ``release_to(0)``) while A still holds; then the turn's own pool releases to 0."""
    budget = TurnBudget(max_calls=10)
    budget.held = 1  # the pool: a later render's output check
    a_held, b_released = asyncio.Event(), asyncio.Event()
    seen: dict[str, int] = {}

    async def a() -> None:
        with budget.branch():
            budget.hold(2)
            a_held.set()
            await b_released.wait()
            seen["a_after_b"] = budget.held
            seen["unspent_during"] = budget.reserved_unspent
            claim = budget.debit(purpose="generation")
            assert claim.spent == "held"
            seen["a_after_call"] = budget.held

    async def b() -> None:
        with budget.branch():
            await a_held.wait()
            budget.hold(1)
            assert budget.held == 1  # its own, not A's 2 or the pool's 1
            budget.release_to(0)
            b_released.set()

    await asyncio.gather(a(), b())
    assert seen == {"a_after_b": 2, "unspent_during": 3, "a_after_call": 1}
    # The branches are closed: their unspent slots are released, the pool's is untouched.
    assert budget.held == 1
    assert budget.reserved_unspent == 1
    assert budget.used == 1


async def test_the_pools_release_leaves_an_open_branch_holding() -> None:
    budget = TurnBudget(max_calls=10)
    budget.held = 2
    held, released = asyncio.Event(), asyncio.Event()
    inside: list[int] = []

    async def speculation() -> None:
        with budget.branch():
            budget.hold(1)
            held.set()
            await released.wait()
            inside.append(budget.held)

    task = asyncio.create_task(speculation())
    await held.wait()
    budget.release_to(0)  # the main line's phase ends
    assert budget.held == 0
    assert budget.reserved_unspent == 1
    released.set()
    await task
    assert inside == [1]
    assert budget.reserved_unspent == 0


async def test_a_branch_spends_its_own_held_slot_first_then_the_enclosing_one() -> None:
    budget = TurnBudget(max_calls=10)
    budget.held = 1
    with budget.branch():
        budget.hold(1)
        own = budget.debit(purpose="generation")
        assert (budget.held, budget._pool.held) == (0, 1)
        outer = budget.debit(purpose="generation")
        assert budget._pool.held == 0
        budget.refund(own)  # back to the frame it came from
        assert (budget.held, budget._pool.held) == (1, 0)
    budget.refund(outer)  # back to the pool
    assert budget.held == 1
    assert (own.spent, outer.spent) == ("held", "held")


async def test_a_refund_after_its_branch_closed_goes_to_the_enclosing_scope() -> None:
    budget = TurnBudget(max_calls=10)
    with budget.branch():
        budget.hold(1)
        claim = budget.debit(purpose="generation")
    budget.refund(claim)
    assert budget.held == 1


async def test_branch_logs_merge_in_branch_order_not_completion_order() -> None:
    first_may_finish = asyncio.Event()

    async def first() -> str:
        metrics.record(_call("generation", "render"))
        await first_may_finish.wait()
        metrics.record(_call("guardrail_check", "guardrail"))
        return "first"

    async def second() -> str:
        metrics.record(_call("entailment", "entailment"))
        first_may_finish.set()
        return "second"

    budget = TurnBudget(max_calls=10)
    with metrics.recording() as log:
        metrics.record(_call("salience_detection", "salience"))
        results = await run_branches(budget, [first, second])
    assert results == ["first", "second"]
    assert [c.purpose for c in log.calls] == [
        "salience_detection",
        "generation",
        "guardrail_check",
        "entailment",
    ]


async def test_a_failing_branch_cancels_the_rest_and_every_call_is_still_merged() -> None:
    started = asyncio.Event()

    async def slow() -> str:
        metrics.record(_call("generation", "render"))
        started.set()
        await asyncio.Event().wait()  # cancelled
        return "never"

    async def failing() -> str:
        await started.wait()
        metrics.record(_call("guardrail_check", "guardrail"))
        raise ValueError("boom")

    budget = TurnBudget(max_calls=10)
    with metrics.recording() as log, pytest.raises(ValueError, match="boom"):
        await run_branches(budget, [slow, failing])
    assert [c.purpose for c in log.calls] == ["generation", "guardrail_check"]
    assert budget.reserved_unspent == 0


async def test_with_no_concurrency_claims_stay_last_in_first_out() -> None:
    """The complement of the per-task claims: in one task the token-less refund is the latest
    claim, as before #1116."""
    budget = TurnBudget(max_calls=10)
    budget.reserve(EXTRACTION, 1)
    budget.reserve(COMPOSED, 1)
    budget.held = 1
    budget.debit(purpose="extraction_backstop")
    with budget.charging(COMPOSED):
        budget.debit(purpose="extraction_backstop")
        budget.debit(purpose="generation")
        budget.refund()
        assert budget.named == {EXTRACTION: 0, COMPOSED: 0}  # the held slot came back
        assert budget.held == 1
        budget.refund()
    assert budget.named == {EXTRACTION: 0, COMPOSED: 1}
    budget.refund()
    assert budget.named == {EXTRACTION: 1, COMPOSED: 1}
    assert (budget.used, budget.held) == (0, 1)


async def test_one_branch_records_the_same_log_as_no_branch(models: ModelAccessLayer) -> None:
    """``run_branches`` with one branch leaves the call log and the budget as the same work
    run inline does."""

    async def work(budget: TurnBudget) -> None:
        with budget.charging(POLISH):
            await models.call("generation", HELLO, budget=budget)
        await models.call("generation", HELLO, budget=budget)

    inline, branched = TurnBudget(max_calls=5), TurnBudget(max_calls=5)
    inline.held = branched.held = 1
    with metrics.recording() as plain:
        await work(inline)
    with metrics.recording() as merged:
        await run_branches(branched, [lambda: work(branched)])
    assert [(c.purpose, c.stage) for c in plain.calls] == [
        (c.purpose, c.stage) for c in merged.calls
    ]
    assert (inline.used, inline.used_by_kind, inline.held) == (
        branched.used,
        branched.used_by_kind,
        branched.held,
    )
