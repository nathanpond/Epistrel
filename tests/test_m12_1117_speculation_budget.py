"""#1117 (ADR-240; NFR-PERF-6,7): next-speaker speculation's budget and stage, without a database.

- ``SPECULATION`` is the least important optional kind: last in ``OPTIONAL_PRIORITY``, refused
  once any other optional kind was refused, and when its calls could not start before the
  deadline.
- ``branch(isolated=True)``: a first attempt spends the branch's own held slot, else only the
  unreserved remainder, never an enclosing scope's held slot or a named one (complement: a
  plain branch spends the enclosing pool's held slot, as #1116 has it).
- ``recharge`` moves calls to the ``speculation`` kind and leaves ``used`` alone.
- ``TurnStage.provisional`` stages the extra beats on a copy; the stage itself is unchanged.
- ``speculation.merge_calls``: adopted, the render's calls keep their place and stage and the
  context's are appended marked ``speculation``; discarded, every call is marked and its
  charge moved (``used`` still equals the entries).
"""

from __future__ import annotations

from epistrel.core.epistemic.stage import StagedBeat, TurnStage
from epistrel.orchestrator.budget import (
    EXTRACTION,
    OPTIONAL_PRIORITY,
    POLISH,
    SPECULATION,
    TurnBudget,
)
from epistrel.orchestrator.models.metrics import ModelCall, recording
from epistrel.orchestrator.structured import speculation


def test_speculation_is_the_least_important_optional_kind() -> None:
    assert OPTIONAL_PRIORITY[-1] == SPECULATION
    budget = TurnBudget(max_calls=10)
    assert budget.try_optional(SPECULATION, 2)
    budget.release_to(0)
    # Once a more important kind was refused, speculation is too.
    budget.denied.add(POLISH)
    assert not budget.try_optional(SPECULATION, 1)
    assert budget.held == 0


def test_speculation_refused_by_the_remainder_and_the_deadline() -> None:
    budget = TurnBudget(max_calls=4)
    budget.held = 3
    assert not budget.try_optional(SPECULATION, 2)  # one unreserved call left
    assert budget.held == 3
    late = TurnBudget(max_calls=10, deadline_s=5.0, latency_estimate_s=10.0)
    assert not late.can_start(SPECULATION)
    assert not late.try_optional(SPECULATION, 1)


def test_isolated_branch_never_spends_an_enclosing_held_slot() -> None:
    budget = TurnBudget(max_calls=4)
    budget.held = 2
    budget.reserve(EXTRACTION, 1)
    with budget.branch(isolated=True):
        assert budget.try_optional(SPECULATION, 1)
        assert budget.held == 1
        first = budget.debit(purpose="generation")
        assert first.spent == "held"  # its own slot
        assert budget.held == 0
        # Past its own slot: the remainder is 4 - 1 used - 2 held - 1 named = 0.
        assert not budget.affordable("guardrail_check", first=True)
    assert budget.held == 2
    assert budget.named[EXTRACTION] == 1


def test_isolated_branch_spends_the_remainder_past_its_own_slots() -> None:
    budget = TurnBudget(max_calls=6)
    budget.held = 2
    with budget.branch(isolated=True):
        assert budget.affordable("guardrail_check", first=True)
        spent = budget.debit(purpose="guardrail_check")
        assert spent.spent is None
    assert budget.held == 2
    assert budget.used == 1


def test_plain_branch_still_spends_the_enclosing_pool() -> None:
    """Complement: #1116's branch, not isolated, spends the pool's held slot."""
    budget = TurnBudget(max_calls=4)
    budget.held = 2
    with budget.branch():
        spent = budget.debit(purpose="generation")
        assert spent.spent == "held"
    assert budget.held == 1


def test_recharge_moves_calls_to_speculation() -> None:
    budget = TurnBudget(max_calls=10)
    budget.debit(purpose="generation")
    budget.debit(purpose="guardrail_check")
    budget.recharge(["render", "guardrail", None], SPECULATION)
    assert budget.used == 2
    assert budget.used_by_kind == {SPECULATION: 2}


def test_provisional_stage_leaves_the_stage_alone() -> None:
    stage = TurnStage("op", 3)
    stage.stage(StagedBeat(beat=2, kind="say", character_id="a", text="Hello."))
    copy = stage.provisional([StagedBeat(beat=3, kind="say", character_id="b", text="Hi.")])
    assert [b.beat for b in copy.beats] == [2, 3]
    assert [b.beat for b in stage.beats] == [2]
    assert copy.operation_id == "op"
    assert copy.turn == 3


def _call(purpose: str, stage: str | None) -> ModelCall:
    return ModelCall(
        purpose=purpose,
        model="stub",
        attempt=1,
        outcome="ok",
        latency_ms=1,
        tokens_in=1,
        tokens_out=1,
        stage=stage,
    )


def _spec(calls: list[ModelCall], mark: int) -> speculation.Speculation:
    spec = speculation.Speculation(
        primary_id="b", start=3, stage=TurnStage("op", 3), order=("a", "b"), schema=()
    )
    with recording() as log:
        log.calls.extend(calls)
    spec.log, spec.context_mark = log, mark
    return spec


def test_merge_calls_adopted_and_discarded() -> None:
    calls = [
        _call("embedding", None),
        _call("generation", "render"),
        _call("guardrail_check", "guardrail"),
    ]
    budget = TurnBudget(max_calls=10)
    budget.debit(purpose="generation")
    budget.debit(purpose="guardrail_check")
    with recording() as outer:
        speculation.merge_calls(budget, _spec(calls, 1), adopted=True)
    assert [(c.purpose, c.stage) for c in outer.calls] == [
        ("generation", "render"),
        ("guardrail_check", "guardrail"),
        ("embedding", SPECULATION),
    ]
    assert budget.used_by_kind == {"render": 1, "guardrail": 1}
    with recording() as outer:
        speculation.merge_calls(budget, _spec(calls, 1), adopted=False)
    assert [c.stage for c in outer.calls] == [SPECULATION] * 3
    assert budget.used_by_kind == {SPECULATION: 2}
    assert budget.used == 2
