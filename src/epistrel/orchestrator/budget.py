"""The model-call budget and deadline a turn runs under (NFR-PERF-6,7, NFR-COST-1; #69).

``TurnBudget(max_calls, deadline_s, reserved)`` counts every model call the Model Access Layer
makes for a turn, and bounds the turn by a wall-clock deadline on the monotonic clock. ``None``
means unbounded. A call the budget cannot afford is not made. Each call's timeout is clamped to
the time left (``clamp``: ``min(call_timeout, remaining)``), so no call outlives the turn.

**Reservation.** A Lite turn reserves, before any call, its one generation call and the
model-assisted guardrail calls G (``reserved``: ``guardrail_input``, one per model-assisted input
policy for the turn's input, and ``guardrail_output``, one per model-assisted output policy for
the first output check). Those slots are *held*: only a call's first attempt may spend one
(``ModelAccessLayer.send`` claims it), and a retry (a #53 structured retry, the empty-reply
retry) needs a call from the unreserved remainder (``can_afford_unreserved``). Work the plan did
not reserve (a guardrail regeneration, a #47/#64 revalidation regeneration) first checks that
the remainder covers it and then ``hold``s it. Unused slots are released (``release_to``) after
the input gate, after the first generation, and after the first output check.

**Planning** (``plan_lite_budget``): the cap is the request's ``budget.max_calls``, else the
story's (its effective configuration's ``budgets.model_calls``, #113: its overrides, its
profile's version or the deployment's profile defaults), else the Lite formula
``lite_default_calls(G)`` = 4 + 5 (one primary) + G (NFR-PERF-6 with one primary and no staged
outcome, so a deployment's cap is not surprising when M4 arrives). A request override above
the story's cap, or a ``deadline_s`` above its turn deadline (``budgets.deadline_ms``), is 422
``validation_error``.
A cap below ``1 + G`` is 422 ``budget_below_safety_minimum`` with ``minimum_required``,
``max_calls`` and ``reserved``, raised before any model call.

**Embedding calls** (#141): a structured turn's retrieval embeds its query (and may re-embed
rehydrated memories in one batch); ``counted_embedder`` wraps the injected embedder so each
call is counted in ``TurnBudget.embedding_calls``, apart from the call cap.

**Named reservations** (#156, a structured turn; ``orchestrator.structured.planner`` plans
them). Beside the held pool, ``named`` holds owner-only slots: ``extraction`` (B, one per
planned render), ``composed`` (C) and ``outcome`` (O, #214: a staged turn's outcome step, which
no call spends directly: it is released, or ``draw``n into the outcome step's own slots).
Only their owner may spend one: a first attempt whose purpose maps to that kind (``kind_of``:
``extraction_backstop`` is ``extraction``, or ``composed`` while ``charging(COMPOSED)``), and
every other call sees them as spent (``can_afford``, ``can_afford_unreserved``). A named slot
the turn did not use is released (``release_named``) and may then fund optional work.
Optional work (``salience``, ``time_estimation`` (#199), ``entailment``, ``follow_up``,
``testimony`` (#162), ``repair``, ``polish``, in that priority) spends only what no
reservation holds (O included): the adapter
refuses a first ``entailment`` or ``salience_detection`` attempt that would dip below the
line, and the pipeline asks ``try_optional(kind, cost)`` before a time estimation, a
follow-up render, a testimony adjudication, a model repair or the polish. ``pending``
pre-allocates the higher-priority salience (and #199's time estimation) calls so an earlier
entailment call cannot starve them, and
``latency_estimate_s`` treats a call that could not start before ``deadline - estimate`` as
unaffordable (``can_start``). Once an optional kind is refused, no less important kind runs
after it in the turn (``denied``), so the degradation follows NFR-PERF-7's order. A Lite
budget has no named slots and behaves as #69 planned it.

**Overlapping calls** (#1116, ADR-238). Model calls may run at the same time inside one turn
(#1117's speculation, checks run side by side), so nothing a call's accounting depends on is
a single shared "current" value:

- ``stage`` is read from a context variable: ``charging(kind)`` sets it for the block in the
  current task only (a task started inside the block inherits it), so two tasks charge their
  own kinds at once.
- ``debit`` answers a ``Claim`` naming what it spent and the task that spent it, and
  ``refund(claim)`` gives back exactly that claim. ``refund()`` with no claim (or with a
  purpose) gives back the current task's latest claim, never another task's.
- ``branch()`` opens a hold frame of the current task's own: inside it ``held``, ``hold`` and
  ``release_to`` act on the frame, so a release (the snapshot-and-release pattern of the output
  gate, the director, the repair ladder) never frees another task's held slots. A first attempt
  spends its own frame's held slot, else the nearest enclosing one's; ``reserved_unspent``
  counts the pool and every open frame; a frame's unspent slots are released when it closes.
- ``run_branches`` runs coroutines concurrently, each in its own ``branch()`` and its own
  ``recording()``, and merges their call logs into the turn's in branch order
  (``orchestrator.ratings.suggest``'s pattern), whatever order they finish in.
- ``branch(isolated=True)`` (#1117, ADR-240) is a frame whose first attempts spend its own held
  slots and then only the unreserved remainder, never an enclosing scope's held slot:
  next-speaker speculation holds its calls there (``try_optional(SPECULATION, …)``), so it never
  spends a safety reservation. ``recharge`` moves a discarded speculation's calls to the
  ``speculation`` kind.

With no branch open and one task, every value and every call log is what it was before.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from epistrel.core.errors import BudgetBelowSafetyMinimum, InvalidRequest
from epistrel.core.settings_schema import (
    DEFAULT_TURN_DEADLINE_S,
    LITE_BASE_CALLS,
    MAX_CALLS_PER_TURN,
    MIN_CALLS_PER_TURN,
    MIN_DEADLINE_S,
)

PER_PRIMARY_CALLS = 5
"""NFR-PERF-6's per-primary share of the default cap (``4 + 5 per primary + G``)."""
GUARDRAIL_INPUT = "guardrail_input"
GUARDRAIL_OUTPUT = "guardrail_output"

EXTRACTION = "extraction"
"""B: the planned renders' extraction calls (owner: ``extraction_backstop``)."""
COMPOSED = "composed"
"""C: the composed message's detection (owner: ``extraction_backstop`` while charging it)."""
OUTCOME = "outcome"
"""O (#214): a staged turn's outcome step (its render, its extraction and its output check),
an owner-only named slot no call is charged to: nothing else may spend it (not the director,
an escalation, a re-hold or any optional work). It is either released once the turn's last
render has finished without a synchronous effect, or drawn (``draw``) into the outcome step's
own slots when the turn is staged."""
STOP = "stop"
"""#636: a due-event stop's regeneration (``time_stop``: its render, extraction and output
checks), an owner-only named slot a structured attempt reserves from the remainder when stops
are on and an open event could be crossed; only the repair ladder's ``time_stop`` draws it, and
an unused one is released once the renders and their repairs are done."""
SALIENCE = "salience"
DIRECTOR_ORDER = "director_order"
"""#174: the director's ordering of a sequential turn's primaries (one ``generation`` call)."""
DIRECTOR_TIEBREAK = "director_tiebreak"
"""#175: the director's judgment of a simultaneous turn's conflicting actions (one
``generation`` call)."""
TIME_ESTIMATION = "time_estimation"
"""#199 (FR-CLOCK-7): an undeclared narrated skip's ``time_estimation`` call, pre-allocated
(``pending``) once the turn finds the skip; given up after entailment (NFR-PERF-7 (4) → (5)):
an unestimated skip is removed deterministically (``unestimated_skip_removed``)."""
ENTAILMENT = "entailment"
NARRATOR_RENDER = "narrator"
"""#456: the narrator's render in a structured turn (a ``generation`` call charged apart from the
characters' ``render`` so ``model_calls[].stage`` and ``used_by_kind`` tell them apart; it holds
and spends the same slots a render does)."""
FOLLOW_UP = "follow_up"
TESTIMONY = "testimony"
"""#162: a salient witness's ``belief_adjudication`` call."""
REPAIR = "repair"
POLISH = "polish"
INPUT_ACTS = "input_acts"
"""#523: the extraction call that reads what the player's ``do`` shows its witnesses (optional,
after testimony: unfunded, the act is observed with what detection found in it)."""
SPECULATION = "speculation"
"""#1117 (ADR-240): next-speaker speculation, the least important optional work: a later
primary's render and first output check started early in a ``branch(isolated=True)``, paid
only from the unreserved remainder. Its calls are charged to their own kinds; a discarded
speculation's are moved to this kind (``recharge``)."""
OPTIONAL_PRIORITY = (
    SALIENCE,
    DIRECTOR_ORDER,
    DIRECTOR_TIEBREAK,
    TIME_ESTIMATION,
    ENTAILMENT,
    FOLLOW_UP,
    TESTIMONY,
    INPUT_ACTS,
    REPAIR,
    POLISH,
    SPECULATION,
)
"""Optional work, most important first: the pool is spent in this order (NFR-PERF-7 gives
polish up first, then repairs, then testimony adjudication, then entailment, then time
estimation). #1117: speculation is given up before any of them."""
ADAPTER_GATED = frozenset({SALIENCE, ENTAILMENT})
"""The optional kinds no ``try_optional`` grant precedes: the Model Access Layer's
``affordable`` check is their only gate, so it keeps them off every reserved slot (#182)."""
KIND_PURPOSES = {
    EXTRACTION: "extraction_backstop",
    COMPOSED: "extraction_backstop",
    INPUT_ACTS: "extraction_backstop",
    ENTAILMENT: "entailment",
    TESTIMONY: "belief_adjudication",
    SALIENCE: "salience_detection",
    TIME_ESTIMATION: "time_estimation",
    REPAIR: "regeneration",
    "guardrail": "guardrail_check",
    "render": "generation",
    NARRATOR_RENDER: "generation",
    OUTCOME: "generation",
    POLISH: "generation",
    FOLLOW_UP: "generation",
    DIRECTOR_ORDER: "generation",
    DIRECTOR_TIEBREAK: "generation",
    SPECULATION: "generation",
}
"""#602: the purpose whose latency estimate times a call of each kind (a kind's own purpose;
the render-like kinds ``generation``)."""

PURPOSE_KINDS = {
    "extraction_backstop": EXTRACTION,
    "entailment": ENTAILMENT,
    "belief_adjudication": TESTIMONY,
    "salience_detection": SALIENCE,
    "time_estimation": TIME_ESTIMATION,
    "regeneration": REPAIR,
    "guardrail_check": "guardrail",
    "generation": "render",
}
"""What kind of call a purpose's call is, unless the caller is ``charging`` another kind."""


def lite_default_calls(guardrail_calls: int, primaries: int = 1, outcome: int = 0) -> int:
    """The default ``max_model_calls_per_turn``: NFR-PERF-6's ``4 + 5 per primary + G + O``
    (one primary under Lite, where O = 0; #174's P under a sequential structured turn; #214's
    ``outcome`` O for a story whose turns may be staged)."""
    return (
        LITE_BASE_CALLS
        + PER_PRIMARY_CALLS * (max(1, primaries) - 1)
        + guardrail_calls
        + max(0, outcome)
    )


@dataclass(eq=False)
class _Holds:
    """Held slots of one scope: the turn's pool, or one ``branch()``'s frame (#1116)."""

    held: int = 0
    parent: _Holds | None = None
    open: bool = True
    isolated: bool = False
    """#1117: a first attempt inside never spends an enclosing scope's held slot."""


_STAGES: ContextVar[Mapping[object, str]] = ContextVar(
    "turn_budget_stages", default=MappingProxyType({})
)
"""Each budget's ``charging`` kind in the current context (#1116), by the budget's key. Never
mutated: ``charging`` sets a new mapping and resets it after."""
_FRAMES: ContextVar[Mapping[object, _Holds]] = ContextVar(
    "turn_budget_frames", default=MappingProxyType({})
)
"""Each budget's open ``branch()`` frame in the current context (#1116), by the budget's key."""


def _task() -> object | None:
    """The running task (``None`` outside an event loop): a claim's owner."""
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


@dataclass(eq=False, frozen=True)
class Claim:
    """What one ``debit`` spent (#1116): ``refund(claim)`` gives back exactly this."""

    kind: str | None
    """The kind the call was charged to (``used_by_kind``)."""
    spent: str | None
    """``named:<kind>``, ``pending:<kind>``, ``held`` or ``None`` (the unreserved remainder)."""
    holds: _Holds | None = field(default=None, repr=False)
    """The scope a ``held`` slot came from (it goes back there, or to its nearest open one)."""
    owner: object | None = field(default=None, repr=False)
    """The task that made the call."""


@dataclass
class TurnBudget:
    """Calls remaining, the reserved guardrail calls, and the deadline for one turn (or one
    gated operation)."""

    max_calls: int | None = None
    deadline_s: float | None = None
    started: float = field(default_factory=time.monotonic)
    used: int = 0
    reserved: dict[str, int] = field(default_factory=dict)
    """The guardrail calls G reserved at planning: ``guardrail_input``, ``guardrail_output``."""
    embedding_calls: int = 0
    """The embedding calls the turn's retrievals made (a query, a rehydration batch; #141).
    Counted apart from ``used``: an embedding call is no model call of the cap (NFR-PERF-6
    counts generation-side calls), and it is reported under ``purpose=embedding`` and in
    ``model_calls`` like any other (#138)."""
    named: dict[str, int] = field(default_factory=dict)
    """Owner-only reservations not yet spent (#156): ``extraction`` (B), ``composed`` (C)."""
    pending: dict[str, int] = field(default_factory=dict)
    """Optional work pre-allocated by priority (#156): calls no lower-priority kind may take."""
    latency_estimate_s: float = 0.0
    """A call that could not start before ``deadline - this`` is unaffordable (#156); the
    estimate of a call of no listed kind."""
    estimates: dict[str, float] = field(default_factory=dict)
    """#602: the estimate per kind (``KIND_PURPOSES``' purpose on the model it resolves to, at
    ``purpose_latency_estimates``); a kind missing here uses ``latency_estimate_s``."""
    used_by_kind: dict[str, int] = field(default_factory=dict)
    released: int = 0
    """Named slots released unspent (#156)."""
    denied: set[str] = field(default_factory=set)
    """Optional kinds the budget or the deadline refused this turn: no less important kind
    runs after one (NFR-PERF-7's order: polish goes before repairs, repairs before
    entailment)."""
    paused_s: float = 0.0
    """#212 (NFR-PERF-6): the seconds the deadline clock stood still (a staged turn's wait on
    its external outcome is excluded from ``turn_deadline``)."""
    paused_at: float | None = None
    """When the current pause began (``None``: the clock runs)."""
    _claims: list[Claim] = field(default_factory=list, repr=False)
    _pool: _Holds = field(default_factory=_Holds, init=False, repr=False)
    """The turn's held slots outside every ``branch()`` (#1116)."""
    _frames: list[_Holds] = field(default_factory=list, init=False, repr=False)
    """The open ``branch()`` frames (#1116)."""
    _key: object = field(default_factory=object, init=False, repr=False, compare=False)
    """This budget's key in the context variables (#1116)."""

    def __post_init__(self) -> None:
        if self.max_calls is not None and self.max_calls < 0:
            raise ValueError("max_calls must be >= 0")
        if self.deadline_s is not None and self.deadline_s <= 0:
            raise ValueError("deadline_s must be > 0")

    def _scope(self) -> _Holds:
        """The current task's hold scope: its ``branch()`` frame, else the pool."""
        return _FRAMES.get().get(self._key, self._pool)

    @property
    def held(self) -> int:
        """Reserved slots not yet spent: only a first attempt may spend one. Inside a
        ``branch()``, the branch's own (#1116)."""
        return self._scope().held

    @held.setter
    def held(self, calls: int) -> None:
        self._scope().held = calls

    @property
    def stage(self) -> str | None:
        """The kind the current task's calls are charged to (``charging``), over
        ``PURPOSE_KINDS``; a context variable, so concurrent tasks charge their own (#1116)."""
        return _STAGES.get().get(self._key)

    @property
    def remaining_calls(self) -> int | None:
        return None if self.max_calls is None else max(0, self.max_calls - self.used)

    @property
    def guardrail_calls(self) -> int:
        """G: every reserved guardrail call."""
        return sum(self.reserved.values())

    @property
    def minimum_required(self) -> int:
        """One generation call plus G (the Lite safety minimum)."""
        return 1 + self.guardrail_calls

    @property
    def named_unspent(self) -> int:
        return sum(self.named.values())

    @property
    def reserved_unspent(self) -> int:
        """Every reserved slot not yet spent: the held pool, every open ``branch()``'s held
        slots and the named slots."""
        return self._pool.held + sum(f.held for f in self._frames) + self.named_unspent

    def can_afford(self, calls: int = 1) -> bool:
        """Whether ``calls`` more calls fit, held slots included (a first attempt); a named
        slot is only its owner's (``affordable``)."""
        remaining = self.remaining_calls
        return remaining is None or remaining - self.named_unspent >= calls

    def can_afford_unreserved(self, calls: int = 1) -> bool:
        """Whether ``calls`` more calls fit without touching any reserved slot."""
        remaining = self.remaining_calls
        return remaining is None or remaining - self.reserved_unspent >= calls

    def kind_of(self, purpose: str | None) -> str | None:
        """The kind a call of ``purpose`` is charged to."""
        if self.stage is not None:
            return self.stage
        return None if purpose is None else PURPOSE_KINDS.get(purpose, purpose)

    def _ahead_of(self, kind: str | None) -> int:
        """The optional calls pre-allocated to kinds more important than ``kind``."""
        if kind not in OPTIONAL_PRIORITY:
            return 0
        rank = OPTIONAL_PRIORITY.index(kind)
        return sum(self.pending.get(k, 0) for k in OPTIONAL_PRIORITY[:rank])

    def _denied_ahead(self, kind: str | None) -> bool:
        if kind not in OPTIONAL_PRIORITY:
            return False
        rank = OPTIONAL_PRIORITY.index(kind)
        return any(k in self.denied for k in OPTIONAL_PRIORITY[:rank])

    def _deny(self, kind: str | None) -> bool:
        if kind in OPTIONAL_PRIORITY:
            self.denied.add(kind)
        return False

    def estimate_s(self, kind: str | None = None) -> float:
        """The seconds a call of ``kind`` is expected to take (#602: per kind; #156's flat
        estimate otherwise)."""
        if kind is None:
            return self.latency_estimate_s
        return self.estimates.get(kind, self.latency_estimate_s)

    def can_start(self, kind: str | None = None) -> bool:
        """Whether a call of ``kind`` could still start and answer before the deadline (its
        latency estimate, #156; #602: per kind, and a call that just fits may start); always
        while the turn has no deadline."""
        left = self.remaining_s()
        return left is None or left >= self.estimate_s(kind)

    def affordable(self, purpose: str | None, *, first: bool) -> bool:
        """Whether a call of ``purpose`` fits (the Model Access Layer asks before sending): a
        retry only from the unreserved remainder; a first attempt from its kind's named slot,
        else what no named slot holds (an optional kind also leaves the more important kinds'
        pre-allocation, and the latency estimate before the deadline)."""
        if not first:
            return self.can_afford_unreserved()
        kind = self.kind_of(purpose)
        remaining = self.remaining_calls
        scope = self._scope()
        if scope.isolated and scope.held <= 0:
            # #1117: an isolated branch past its own held slots spends only the remainder.
            if kind in OPTIONAL_PRIORITY and (self._denied_ahead(kind) or not self.can_start(kind)):
                return self._deny(kind)
            return self.can_afford_unreserved(1 + self._ahead_of(kind))
        if kind is not None and self.named.get(kind, 0) > 0:
            return remaining is None or remaining >= 1
        if kind in OPTIONAL_PRIORITY and (self._denied_ahead(kind) or not self.can_start(kind)):
            return self._deny(kind)
        # #182 (Rule 1): the optional work the adapter gates itself (salience, entailment) never
        # spends a held slot either. A sequential turn's later renders and their output checks
        # are still held when an earlier render's salience runs; spending them failed the last
        # render (``budget_exhausted``) instead of skipping the optional call. Work granted by
        # ``try_optional`` spends the slot that grant held, so it is not refused here.
        floor = self.reserved_unspent if kind in ADAPTER_GATED else self.named_unspent
        if remaining is None or remaining - floor - self._ahead_of(kind) >= 1:
            return True
        return self._deny(kind)

    def hold(self, calls: int) -> None:
        """Reserve ``calls`` more slots (unplanned work whose affordability was checked); inside
        a ``branch()``, the branch's own (#1116)."""
        scope = self._scope()
        scope.held += max(0, calls)

    def release_to(self, calls: int) -> None:
        """Release held slots down to ``calls`` (a phase finished without spending them); inside
        a ``branch()``, only the branch's own (#1116)."""
        scope = self._scope()
        scope.held = min(scope.held, max(0, calls))

    @contextmanager
    def branch(self, *, isolated: bool = False) -> Iterator[None]:
        """#1116: the block's holds are its own. ``held``, ``hold`` and ``release_to`` act on a
        new frame (nested in the current one), so no release inside frees another task's held
        slots, and none outside frees the block's. A first attempt inside spends the frame's
        held slot, else the nearest enclosing scope's. Slots the block leaves unspent are
        released when it ends. Run each concurrent task's work in one (``run_branches``).

        ``isolated`` (#1117): a first attempt inside spends the frame's own held slot, else only
        what no reservation holds (never an enclosing scope's held slot or a named one), as
        next-speaker speculation must."""
        frame = _Holds(parent=self._scope(), isolated=isolated)
        self._frames.append(frame)
        token = _FRAMES.set({**_FRAMES.get(), self._key: frame})
        try:
            yield
        finally:
            _FRAMES.reset(token)
            frame.open = False
            frame.held = 0
            self._frames = [f for f in self._frames if f is not frame]

    def _holder(self) -> _Holds | None:
        """The scope a first attempt's held slot comes from: the current task's frame, else the
        nearest enclosing scope holding one (#1116); ``None`` when none does."""
        scope: _Holds | None = self._scope()
        while scope is not None and scope.held <= 0:
            if scope.isolated:
                return None  # #1117: never an enclosing scope's
            scope = scope.parent
        return scope

    def debit(self, *, claim: bool = True, purpose: str | None = None) -> Claim:
        """Count one call; ``claim``: a first attempt, which spends its kind's named slot, else
        its kind's pre-allocation, else a held slot if any. Answers the ``Claim`` that
        ``refund`` gives back (#1116)."""
        self.used += 1
        kind = self.kind_of(purpose)
        if kind is not None:
            self.used_by_kind[kind] = self.used_by_kind.get(kind, 0) + 1
        spent: str | None = None
        holds: _Holds | None = None
        if claim and kind is not None and self.named.get(kind, 0) > 0:
            self.named[kind] -= 1
            spent = f"named:{kind}"
        elif claim and kind is not None and self.pending.get(kind, 0) > 0:
            self.pending[kind] -= 1
            spent = f"pending:{kind}"
        elif claim and (holds := self._holder()) is not None:
            holds.held -= 1
            spent = "held"
        made = Claim(kind, spent, holds, _task())
        self._claims.append(made)
        return made

    def refund(self, claim: Claim | str | None = None) -> None:
        """Undo a debit: for a call the adapter refused before sending anything, or for a
        ``response_format`` probe the endpoint rejected (#759). The probe was sent and is
        recorded, but it decided nothing, so its slot goes to the fallback.

        ``claim`` (#1116): the ``Claim`` that ``debit`` answered, given back exactly (a claim
        already given back is not given back twice). Without one (or with the call's purpose,
        as before #1116), the current task's latest claim, never another task's."""
        made: Claim | None
        if isinstance(claim, Claim):
            if not any(c is claim for c in self._claims):
                return
            self._claims = [c for c in self._claims if c is not claim]
            made, kind = claim, claim.kind
        else:
            made, kind = self._latest_claim(), self.kind_of(claim)
        self.used = max(0, self.used - 1)
        if kind is not None and self.used_by_kind.get(kind, 0) > 0:
            self.used_by_kind[kind] -= 1
        spent = None if made is None else made.spent
        if made is not None and spent == "held":
            holds = made.holds
            while holds is not None and not holds.open:
                holds = holds.parent
            (holds or self._pool).held += 1
        elif spent is not None:
            pool, name = spent.split(":", 1)
            target = self.named if pool == "named" else self.pending
            target[name] = target.get(name, 0) + 1

    def _latest_claim(self) -> Claim | None:
        """Take the current task's latest claim off the claim list (``None`` when it has
        none)."""
        owner = _task()
        for i in range(len(self._claims) - 1, -1, -1):
            if self._claims[i].owner is owner:
                return self._claims.pop(i)
        return None

    def reserve(self, kind: str, calls: int) -> None:
        """Add ``calls`` owner-only slots of ``kind`` (#156)."""
        if calls > 0:
            self.named[kind] = self.named.get(kind, 0) + calls

    def release_named(self, kind: str, calls: int | None = None) -> int:
        """Release up to ``calls`` (every one when ``None``) unspent ``kind`` slots; answers
        how many were released."""
        have = self.named.get(kind, 0)
        dropped = have if calls is None else min(have, max(0, calls))
        if dropped:
            self.named[kind] = have - dropped
            self.released += dropped
        return dropped

    def draw(self, kind: str) -> int:
        """Take every unspent ``kind`` slot out of the named reservation to fund the work it was
        reserved for (#214: the outcome step's render, extraction and output check, which then
        hold them as any render's do); not counted as ``released``. Answers how many."""
        return self.named.pop(kind, 0)

    def settle_optional(self, kind: str) -> None:
        """``kind``'s optional work is done (or skipped): its pre-allocation goes back."""
        self.pending.pop(kind, None)

    def recharge(self, kinds: Sequence[str | None], to: str) -> None:
        """#1117: count calls already charged to ``kinds`` (one entry per call) under ``to``
        instead (a discarded speculation's calls: made, counted in ``used``, but no part of the
        turn). ``used`` is unchanged."""
        for kind in kinds:
            if kind is None or self.used_by_kind.get(kind, 0) <= 0:
                continue
            self.used_by_kind[kind] -= 1
            if not self.used_by_kind[kind]:
                del self.used_by_kind[kind]
            self.used_by_kind[to] = self.used_by_kind.get(to, 0) + 1

    def try_optional(self, kind: str, cost: int) -> bool:
        """Optional work of ``kind`` costing ``cost`` calls: when the unreserved remainder, less
        the more important kinds' pre-allocation, covers it and it could start before the
        deadline, hold it and answer ``True`` (the caller releases what it leaves); else
        ``False`` and nothing is held."""
        if self.expired() or not self.can_start(kind) or self._denied_ahead(kind):
            return self._deny(kind)
        if not self.can_afford_unreserved(cost + self._ahead_of(kind)):
            return self._deny(kind)
        self.pending.pop(kind, None)
        self.hold(cost)
        return True

    @contextmanager
    def charging(self, kind: str) -> Iterator[None]:
        """Charge the calls made inside to ``kind`` (a stage the purpose does not name): in the
        current task (and the tasks it starts inside the block) only (#1116)."""
        token = _STAGES.set({**_STAGES.get(), self._key: kind})
        try:
            yield
        finally:
            _STAGES.reset(token)

    def remaining_s(self) -> float | None:
        """Seconds until the deadline (negative once passed); ``None`` when unbounded. The time
        the clock was paused (``pause``) does not count."""
        if self.deadline_s is None:
            return None
        now = self.paused_at if self.paused_at is not None else time.monotonic()
        return self.started + self.deadline_s + self.paused_s - now

    def pause(self) -> None:
        """#212 (NFR-PERF-6): stop the deadline clock (a staged turn's confirmation wait, from
        its claim to its recorded outcome or the wait's expiry); a second pause is a no-op."""
        if self.paused_at is None:
            self.paused_at = time.monotonic()

    def resume(self) -> None:
        """Start the deadline clock again after ``pause``; the pause is not counted."""
        if self.paused_at is not None:
            self.paused_s += time.monotonic() - self.paused_at
            self.paused_at = None

    @contextmanager
    def paused(self) -> Iterator[None]:
        """The deadline clock stands still while the block runs (``pause``, then ``resume``)."""
        self.pause()
        try:
            yield
        finally:
            self.resume()

    def expired(self) -> bool:
        remaining = self.remaining_s()
        return remaining is not None and remaining <= 0

    def clamp(self, timeout: float) -> tuple[float, str]:
        """A call's timeout and what bounds it: ``(timeout, "timeout")``, or the time left and
        ``"deadline"`` when the turn ends sooner."""
        remaining = self.remaining_s()
        if remaining is None or remaining >= timeout:
            return timeout, "timeout"
        return max(0.0, remaining), "deadline"

    def elapsed_ms(self) -> int:
        return max(0, round((time.monotonic() - self.started) * 1000))

    def report(self) -> dict[str, Any]:
        """``{max_calls, reserved, used}`` as the turn report carries it."""
        return {
            "max_calls": self.max_calls,
            "reserved": {
                GUARDRAIL_INPUT: self.reserved.get(GUARDRAIL_INPUT, 0),
                GUARDRAIL_OUTPUT: self.reserved.get(GUARDRAIL_OUTPUT, 0),
            },
            "used": self.used,
        }


async def run_branches[T](
    budget: TurnBudget, branches: Sequence[Callable[[], Awaitable[T]]]
) -> list[T]:
    """#1116: run ``branches`` concurrently, each in a task of its own inside its own
    ``budget.branch()`` and its own ``recording()``, and answer their results in branch order.
    Their call logs join the operation's (``metrics.merge``) in branch order, not completion
    order, once every branch has ended, whether it succeeded, failed or was cancelled. When one
    fails, the others are cancelled and the first failure in branch order is raised."""
    # Imported here: ``orchestrator.models`` imports this module (through ``access``).
    from epistrel.orchestrator.models import metrics

    logs: list[metrics.CallLog | None] = [None] * len(branches)
    errors: dict[int, Exception] = {}

    async def run(index: int, branch: Callable[[], Awaitable[T]]) -> T:
        with budget.branch(), metrics.recording() as log:
            logs[index] = log
            try:
                return await branch()
            except Exception as exc:
                errors[index] = exc
                raise

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(run(i, b)) for i, b in enumerate(branches)]
    except BaseExceptionGroup:
        if errors:
            raise errors[min(errors)] from None
        raise
    finally:
        metrics.merge(log for log in logs if log is not None)
    return [task.result() for task in tasks]


def counted_embedder[**P, R](
    embed: Callable[P, Awaitable[R]], budget: TurnBudget
) -> Callable[P, Awaitable[R]]:
    """``embed`` (a ``core.retrieval`` ``Embedder`` or ``BatchEmbedder``) counting each call it
    makes in ``budget.embedding_calls``, failed calls included (#141)."""

    async def counted(*args: P.args, **kwargs: P.kwargs) -> R:
        budget.embedding_calls += 1
        return await embed(*args, **kwargs)

    return counted


def effective_max_calls(
    story_max_calls: int | None, deployment_max_calls: int | None, guardrail_calls: int
) -> tuple[int, str]:
    """The story's cap and where it comes from: ``story``, ``deployment`` or ``formula``."""
    if story_max_calls is not None:
        return story_max_calls, "story"
    if deployment_max_calls is not None:
        return deployment_max_calls, "deployment"
    return lite_default_calls(guardrail_calls), "formula"


def plan_lite_budget(
    *,
    story_max_calls: int | None,
    deployment_max_calls: int | None,
    turn_deadline: float = DEFAULT_TURN_DEADLINE_S,
    guardrail_input: int,
    guardrail_output: int,
    override_max_calls: int | None = None,
    override_deadline_s: float | None = None,
    started: float | None = None,
) -> TurnBudget:
    """The budget a Lite turn runs under; see the module docstring. Raises before any call."""
    reserved = {GUARDRAIL_INPUT: guardrail_input, GUARDRAIL_OUTPUT: guardrail_output}
    cap, _ = effective_max_calls(
        story_max_calls, deployment_max_calls, guardrail_input + guardrail_output
    )
    max_calls = cap
    if override_max_calls is not None:
        if override_max_calls > cap:
            raise InvalidRequest(
                f"budget.max_calls may not exceed the story's cap of {cap} calls per turn",
                {"field": "body.budget.max_calls", "max_calls": cap},
            )
        max_calls = override_max_calls
    deadline_s = turn_deadline
    if override_deadline_s is not None:
        if override_deadline_s > turn_deadline:
            raise InvalidRequest(
                f"budget.deadline_s may not exceed the story's turn_deadline of {turn_deadline} s",
                {"field": "body.budget.deadline_s", "turn_deadline": turn_deadline},
            )
        deadline_s = override_deadline_s
    budget = TurnBudget(
        max_calls=max_calls,
        deadline_s=deadline_s,
        started=time.monotonic() if started is None else started,
        reserved=reserved,
    )
    minimum = budget.minimum_required
    if minimum > max_calls:
        raise BudgetBelowSafetyMinimum(
            f"the turn's model budget of {max_calls} calls cannot cover the {minimum} calls it "
            "must reserve (one generation plus the model-assisted guardrail checks)",
            {"minimum_required": minimum, "max_calls": max_calls, "reserved": reserved},
        )
    budget.held = minimum
    return budget


__all__ = [
    "COMPOSED",
    "DEFAULT_TURN_DEADLINE_S",
    "DIRECTOR_ORDER",
    "DIRECTOR_TIEBREAK",
    "ENTAILMENT",
    "EXTRACTION",
    "FOLLOW_UP",
    "GUARDRAIL_INPUT",
    "GUARDRAIL_OUTPUT",
    "INPUT_ACTS",
    "KIND_PURPOSES",
    "MAX_CALLS_PER_TURN",
    "MIN_CALLS_PER_TURN",
    "MIN_DEADLINE_S",
    "NARRATOR_RENDER",
    "OPTIONAL_PRIORITY",
    "OUTCOME",
    "PER_PRIMARY_CALLS",
    "POLISH",
    "PURPOSE_KINDS",
    "REPAIR",
    "SALIENCE",
    "SPECULATION",
    "TIME_ESTIMATION",
    "Claim",
    "TurnBudget",
    "counted_embedder",
    "effective_max_calls",
    "lite_default_calls",
    "plan_lite_budget",
    "run_branches",
]
