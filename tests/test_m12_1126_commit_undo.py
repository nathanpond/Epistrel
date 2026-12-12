"""What a retried turn commit puts back before it runs again (#1126, ADR-276; NFR-REL-1).

A turn commit that Postgres rolled back for a conflict is run again once
(``core.events.operation``). Its database work rolled back; these are the Python-side pieces
the retry puts back, each with its complement:

- ``metrics.holding_counts``: a counter increment inside the scope counts when it ends, or never
  when ``discard`` dropped it; a nested scope hands its counts to the outer one; once the scope
  ended an increment counts at once.
- ``turn_memo.checkpoint``: what the attempt remembered is forgotten, what was there before
  (generation's reads) is kept.
- ``StructuredReadSet.checkpoint``: the keys and retrieved rows the attempt's commit steps
  recorded are dropped, the generation's are kept.
- ``StageClock.checkpoint``: a span the attempt left open is ended, the time it booked taken
  back.
- ``pipeline._commit_undo``: ``write_turn``'s degradation appends and report entries undone.
"""

from __future__ import annotations

from typing import Any

from prometheus_client import REGISTRY

from epistrel.core import turn_memo
from epistrel.core.readset import QueryKey, StructuredReadSet
from epistrel.observability import metrics
from epistrel.orchestrator.structured.eval_hooks import StageClock
from epistrel.orchestrator.structured.pipeline import Checked, _commit_undo

STEP = "commit_undo_probe"


def _probes() -> float:
    return REGISTRY.get_sample_value("epistrel_turn_degradation_total", {"step": STEP}) or 0.0


def test_held_counts_count_at_the_end_unless_discarded() -> None:
    before = _probes()
    with metrics.holding_counts():
        metrics.count_degradation([STEP])
        assert _probes() == before  # held
    assert _probes() == before + 1
    with metrics.holding_counts() as held:
        metrics.count_degradation([STEP])
        held.discard()
    assert _probes() == before + 1
    with metrics.holding_counts() as outer:
        with metrics.holding_counts():
            metrics.count_degradation([STEP])
        assert _probes() == before + 1  # handed to the outer scope
        outer.discard()
    assert _probes() == before + 1
    metrics.count_degradation([STEP])  # outside any scope: at once
    assert _probes() == before + 2


def test_a_held_scope_that_ended_counts_at_once() -> None:
    """A task started inside the scope keeps its context: after the scope it counts at once."""
    before = _probes()
    with metrics.holding_counts() as held:
        pass
    token = metrics._HELD.set(held)
    try:
        metrics.count_degradation([STEP])
    finally:
        metrics._HELD.reset(token)
    assert _probes() == before + 1


def test_the_turn_memo_checkpoint_keeps_what_was_there() -> None:
    with turn_memo.scope():
        turn_memo.put(("precondition_reads", 2), frozenset({"f-1"}))
        restore = turn_memo.checkpoint()
        turn_memo.put(("story_subjects", "s"), ("a character only the attempt wrote",))
        turn_memo.put(("precondition_reads", 2), frozenset({"f-1", "f-2"}))
        restore()
        assert turn_memo.get(("story_subjects", "s")) is turn_memo.MISSING
        assert turn_memo.get(("precondition_reads", 2)) == frozenset({"f-1"})
    turn_memo.checkpoint()()  # outside a scope: nothing to put back


def _key(name: str, result: str) -> QueryKey:
    return QueryKey(subjects=("c-1",), predicate_id=name, result_hash=result)


def test_the_read_set_checkpoint_drops_the_attempts_lookups() -> None:
    read_set = StructuredReadSet()
    read_set.record(_key("generation", "h1"))
    read_set.record_retrieved("facts", "f-1", "v1")
    restore = read_set.checkpoint()
    read_set.record(_key("commit", "h2"))
    read_set.record_retrieved("facts", "f-2", "v2")
    read_set.rebased_to = 7
    restore()
    assert [k.predicate_id for k in read_set.query_keys] == ["generation"]
    assert list(read_set.retrieved) == [("facts", "f-1")]
    assert read_set.rebased_to is None
    # The retry's own lookup with a new answer (a thunk minted with a new id) is no conflict.
    read_set.record(_key("commit", "h3"))
    assert read_set.counts() == {"keys_count": 2, "retrieved_count": 1}


class _Span:
    def __init__(self) -> None:
        self.closed: list[tuple[bool, bool]] = []

    def close(self, *, error: bool = False, restore: bool = True) -> None:
        self.closed.append((error, restore))


def test_the_stage_clock_checkpoint_ends_the_attempts_spans() -> None:
    clock = StageClock()
    clock.add("commit", 0.5)
    outer = _Span()
    clock.open.append(("render", outer))  # type: ignore[arg-type]
    restore = clock.checkpoint()
    leaked = _Span()
    clock.open.append(("commit", leaked))  # type: ignore[arg-type]
    clock.seconds["commit"] += 0.25
    restore()
    assert leaked.closed == [(True, False)]
    assert outer.closed == []
    assert [stage for stage, _ in clock.open] == ["render"]
    assert clock.seconds["commit"] == 0.5


def test_write_turns_undo_puts_back_degradation_and_report_entries() -> None:
    checked = Checked(
        beats=[],
        input_claims=[],
        input_mentions=[],
        outcomes=[],
        checked=[],
        requests=[],
        latent=[],
        mentions={},
        verifier=None,
        salient=[],
        degradation=[("before", "render")],
    )
    fixed: dict[str, Any] = {"state_effects": ["kept"]}
    clock = StageClock()
    undo = _commit_undo(checked, fixed, clock)
    checked.degradation.append(("lazy_resolution_capped", "lazy_resolution"))
    fixed["epistemic"] = {"could_have_known": []}
    fixed["state_effects"] = ["replaced"]
    clock.seconds["commit"] += 1.0
    undo()
    assert checked.degradation == [("before", "render")]
    assert fixed == {"state_effects": ["kept"]}
    assert clock.seconds["commit"] == 0.0
