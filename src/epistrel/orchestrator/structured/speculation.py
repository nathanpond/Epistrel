"""Next-speaker speculation (#1117, ADR-240; FR-MULTI-11, NFR-PERF-7, NFR-DETERM-1).

In a ``sequential`` turn with several primaries, primary N+1 renders against N's verified and
repaired beats (FR-MULTI-11), so the gap between two speakers is N's check and repair plus
N+1's render. Under the story setting ``speculate = on`` the pipeline starts N+1's context,
render and first output check as a task right after N's output gate, against a
**provisional stage** holding N's unchecked beats (``TurnStage.provisional``). Once N has
settled, N+1's ``generation`` inputs are rebuilt from the real stage and the prompt hashes
compared (``Rendered.prompt_hash``):

- **Equal: adopted.** The speculative render is the call the sequential path would have
  made, so it is kept. Adoption also needs every other thing the render read to be what the
  settled path reads: its first beat number, the guard contexts of its output check (N+1's
  ``turn_guard`` and its draft's, recomputed over N's settled beats), its render schema, and
  read-set keys that agree with the turn's. It is kept only when its output check passed at
  the first attempt, with no structure retry and no introduction repair, because every
  retry's affordability depends on the budget at the moment it is asked.
- **Different: discarded.** N+1 renders as under ``off``, from the rebuilt context (so the
  rebuild is not a second context build). A speculation that failed, could not be afforded, or
  needed an exposure adjudication no earlier render made (``Unsettled``: the memo is read,
  never written, by a speculation) is discarded too.

**Isolation.** A speculation runs in its own task, in ``TurnBudget.branch(isolated=True)``
and its own ``recording()``:

- *Budget.* ``try_optional(SPECULATION, cost)`` (the least important optional kind) holds its
  render and first output checks in the branch, from what no reservation holds and only while
  it could start before the deadline; the pipeline also asks that the remainder leave one call
  for each optional kind the profile runs (``margin``). It never spends a held or named slot.
  On adoption its calls are the sequential path's (their own kinds), and the slots held for
  N+1's render are released as its output gate would have. On discard its calls stay counted
  in ``used`` and move to the ``speculation`` kind (``TurnBudget.recharge``).
- *Read set.* Its context reads into a scratch ``StructuredReadSet``; its keys join the
  turn's only on adoption (``adopt_keys``), and a key the turn read with another answer
  refuses adoption.
- *Call log.* Its calls join the operation's ``model_calls`` when it is resolved: on adoption
  its render and output check in place (after the rebuilt context's own calls, as the
  sequential path orders them), its context's calls after them marked ``stage:
  speculation``; on discard every call marked ``stage: speculation``
  (``turn_report.budget.used`` still equals the entries, probes aside).

``turn_report.multi.speculation`` = ``{started, adopted, discarded, latency_ms}``;
``epistrel_speculation_total{outcome}`` counts ``adopted``, ``discarded`` and ``unafforded``.
Under ``off`` (the default) nothing here runs and the turn is byte-identical to before; an
adopted speculation's turn equals the same turn under ``off`` (the comparator, the speculation
counters and ``stage: speculation`` calls aside).
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from epistrel.core.epistemic.stage import StagedBeat, TurnStage
from epistrel.core.readset import StructuredReadSet
from epistrel.core.settings_schema import SPECULATE_ON, StorySettings
from epistrel.observability.metrics import SPECULATIONS
from epistrel.orchestrator.budget import SPECULATION, TurnBudget
from epistrel.orchestrator.models.metrics import CALL_LOG, CallLog

ADOPTED = "adopted"
DISCARDED = "discarded"
UNAFFORDED = "unafforded"
OUTCOMES = (ADOPTED, DISCARDED, UNAFFORDED)
"""``epistrel_speculation_total``'s ``outcome`` values (content-free enums, invariant 3)."""


class Unsettled(Exception):
    """A speculative render needed work only the settled path does (an exposure adjudication
    the turn has not made yet): the speculation stops and is discarded."""


class Unafforded(Exception):
    """The budget refused the speculation (``try_optional``): it never started."""


def enabled(settings: StorySettings) -> bool:
    """Whether the story speculates (``speculate = on``)."""
    return getattr(settings, "speculate", None) == SPECULATE_ON


def margin(optional_kinds: Sequence[str]) -> int:
    """What the remainder must still hold beyond a speculation's own calls: one call for each
    optional kind the profile runs, so the speculation does not take the speaking primary's own
    optional work's room."""
    return len(optional_kinds)


@dataclass
class Report:
    """``turn_report.multi.speculation``."""

    started: int = 0
    adopted: int = 0
    discarded: int = 0
    latency_ms: int = 0
    """The summed wall time of the turn's speculations, start to resolution."""

    def report(self) -> dict[str, int]:
        return {
            "started": self.started,
            "adopted": self.adopted,
            "discarded": self.discarded,
            "latency_ms": self.latency_ms,
        }


def staged_beats(beats: Sequence[Any]) -> list[StagedBeat]:
    """An earlier primary's unchecked beats as the provisional stage holds them (as
    ``stage_render`` stages checked ones: beats after the player's input, no verified
    propositions yet)."""
    return [
        StagedBeat(
            beat=b.beat,
            kind=b.kind,
            character_id=b.character_id,
            text=b.text,
            qualifiers=b.qualifiers,
            narrator=b.narrator,
            step=b.step,
            effects=b.effects,
        )
        for b in beats
        if b.beat > 1
    ]


@dataclass(eq=False)
class Speculation:
    """One speculative render of primary ``primary_id`` (see the module docstring)."""

    primary_id: str
    start: int
    """The first beat number it rendered from."""
    stage: TurnStage
    """The provisional stage: the real one with the earlier primary's unchecked beats."""
    order: tuple[str, ...]
    """The turn's primaries when it started (its guard contexts' actors)."""
    schema: Any
    """What its render schema was built from (compared on adoption)."""
    before: Any = None
    """The turn's checked beats before the earlier primary's (``None``: it was the first)."""
    raw: tuple[Any, ...] = ()
    """The earlier primary's unchecked beats."""
    raw_sketches: dict[int, Any] = field(default_factory=dict)
    """Their proposition sketches, by beat."""
    read_set: StructuredReadSet = field(default_factory=StructuredReadSet)
    log: CallLog | None = None
    context_mark: int = 0
    """How many of ``log``'s calls its context made (they come first)."""
    context: Any = None
    """The guard context it passed to its output gate."""
    guards: list[Any] = field(default_factory=list)
    """Each draft's guard context, in order."""
    granted: bool = False
    render_s: float = 0.0
    """Its render and output check's wall time (booked to the ``render`` stage on adoption)."""
    started_at: float = field(default_factory=time.perf_counter)
    task: asyncio.Task[Any] | None = None
    merged: bool = False
    """Whether its calls joined the operation's log (``merge_calls`` runs once)."""

    async def outcome(self) -> tuple[Any, BaseException | None]:
        """The task's result and ``None``, or ``None`` and what it raised (a cancellation
        included)."""
        assert self.task is not None  # noqa: S101 - started with its task
        try:
            return await self.task, None
        except asyncio.CancelledError as exc:
            if self.task.cancelled() and not _cancelling():
                return None, exc
            raise
        except Exception as exc:
            return None, exc

    async def cancel(self) -> None:
        """Stop it (the turn failed or ended first) and wait for it to end."""
        if self.task is None:
            return
        self.task.cancel()
        with contextlib.suppress(BaseException):
            await self.task

    def elapsed_ms(self) -> int:
        return max(0, round((time.perf_counter() - self.started_at) * 1000))


def _cancelling() -> bool:
    """Whether the current task itself is being cancelled."""
    current = asyncio.current_task()
    return current is not None and current.cancelling() > 0


def consistent(spec: StructuredReadSet, real: StructuredReadSet) -> bool:
    """Whether every key the speculation read answers as the turn's read set has it."""
    for identity, key in spec.keys.items():
        found = real.keys.get(identity)
        if found is not None and found.result_hash != key.result_hash:
            return False
    return True


def adopt_keys(spec: StructuredReadSet, real: StructuredReadSet) -> None:
    """An adopted speculation's read-set keys and retrieved rows join the turn's."""
    for key in spec.keys.values():
        real.record(key)
    real.retrieved.update(spec.retrieved)


def merge_calls(budget: TurnBudget, spec: Speculation, *, adopted: bool) -> None:
    """The speculation's calls join the operation's log (see the module docstring): adopted,
    its render's in place and its context's after them as ``speculation``; discarded, all as
    ``speculation``, their charges moved to that kind."""
    log, outer = spec.log, CALL_LOG.get()
    if log is None or spec.merged:
        return
    spec.merged = True
    kept = log.calls[spec.context_mark :] if adopted else []
    wasted = log.calls[: spec.context_mark] if adopted else list(log.calls)
    budget.recharge([c.stage for c in wasted if not c.probe], SPECULATION)
    if outer is None:
        return
    if log.first_started is not None and (
        outer.first_started is None or log.first_started < outer.first_started
    ):
        outer.first_started = log.first_started
    outer.calls.extend(kept)
    outer.calls.extend(c.model_copy(update={"stage": SPECULATION}) for c in wasted)


def count(outcome: str) -> None:
    SPECULATIONS.labels(outcome=outcome).inc()


__all__ = [
    "ADOPTED",
    "DISCARDED",
    "OUTCOMES",
    "UNAFFORDED",
    "Report",
    "Speculation",
    "Unafforded",
    "Unsettled",
    "adopt_keys",
    "consistent",
    "count",
    "enabled",
    "margin",
    "merge_calls",
    "staged_beats",
]
