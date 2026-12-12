"""Per-purpose model-call accounting (FR-MODEL-12).

Every model call attempt the Model Access Layer makes is recorded once, by
``ModelAccessLayer.send``. Each attempt goes two places:

- **Prometheus metrics** in the default registry (#74 serves them at ``/metrics``):
  ``epistrel_model_calls_total{purpose,model,outcome}``,
  ``epistrel_model_tokens_total{purpose,kind}`` (``kind`` is ``input`` or ``output``, 0 when
  the endpoint reports no usage), ``epistrel_model_cost_total{purpose,model}`` (USD, only when
  the endpoint reports ``usage.cost``), and ``epistrel_model_latency_seconds{purpose}``.
  ``epistrel_model_stream_total{outcome}`` (#1177, ADR-261) counts the calls asked to stream
  (``ModelAccessLayer.send_stream``) by how each came: ``used``, ``fallback`` or
  ``unsupported`` (``count_stream``).
- **A ``model_call`` span** (#74), a child of the current span, with purpose, model, attempt and
  outcome, and ``epistrel.reasoning_tokens`` when the provider reported a count (#1120).
- **The call log of the operation in progress** (``recording()``): a list of ``ModelCall``
  entries the turn's response returns as ``model_calls``. #57's ``respond`` and #69's turn
  report read the same log.

``outcome`` is one of ``ok``, ``timeout`` (the call's timeout or the turn's deadline),
``http_error`` (any other transport or status failure), ``invalid_output`` (an answer that is
garbage, empty, or not the structured result asked for) and ``cancelled``. Label values are
enums, purpose names, and the configured model name reduced to ``[a-z0-9._-]``; never story
content (invariant 3). A consumer purpose (FR-MODEL-14,15) is labelled ``consumer``, never by
its name (``purpose_label``): the name is the consumer's, and the call log keeps it.
"""

from __future__ import annotations

import re
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Literal

from prometheus_client import REGISTRY, Counter, Histogram
from pydantic import BaseModel, ConfigDict, Field

from epistrel.observability import tracing
from epistrel.orchestrator.models.errors import ModelError
from epistrel.orchestrator.models.registry import DELIVERED, PORTS, RESERVED

Outcome = Literal["ok", "timeout", "http_error", "invalid_output", "cancelled"]
OUTCOMES: tuple[Outcome, ...] = ("ok", "timeout", "http_error", "invalid_output", "cancelled")
TOKEN_KINDS = ("input", "output")
MAX_LABEL_CHARS = 100
_LABEL_UNSAFE = re.compile(r"[^a-z0-9._-]+")
CONSUMER_LABEL = "consumer"
"""The ``purpose`` label of every consumer purpose's calls (#825)."""
LATENCY_BUCKETS = (0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 20.0, 30.0, 60.0, 120.0, 300.0)

MODEL_CALLS = Counter(
    "epistrel_model_calls",
    "Model call attempts by purpose, configured model and outcome.",
    ("purpose", "model", "outcome"),
)
MODEL_TOKENS = Counter(
    "epistrel_model_tokens",
    "Tokens the endpoint reported, by purpose and kind (input or output).",
    ("purpose", "kind"),
)
MODEL_COST = Counter(
    "epistrel_model_cost",
    "Cost in USD the endpoint reported (usage.cost), by purpose and configured model.",
    ("purpose", "model"),
)
MODEL_LATENCY = Histogram(
    "epistrel_model_latency_seconds",
    "Wall-clock time of each model call attempt, by purpose.",
    ("purpose",),
    buckets=LATENCY_BUCKETS,
)
STREAM_OUTCOMES = ("used", "fallback", "unsupported")
"""``adapter.StreamOutcome``'s values (spelled here: this module imports no adapter)."""
MODEL_STREAMS = Counter(
    "epistrel_model_stream",
    "Model calls asked to stream (#1177, ADR-261), by how each came: used (it streamed, or a "
    "held answer was replayed as chunks), fallback (the endpoint refuses stream, so it was sent "
    "whole) or unsupported (the adapter cannot stream).",
    ("outcome",),
)

_UNAVAILABLE_OUTCOMES: dict[str, Outcome] = {
    "timeout": "timeout",
    "deadline": "timeout",
    "garbage": "invalid_output",
    "empty": "invalid_output",
}


class ModelCall(BaseModel):
    """One model call attempt as a turn's response reports it (``model_calls``)."""

    model_config = ConfigDict(frozen=True)

    purpose: str
    model: str
    attempt: int = Field(ge=1)
    outcome: Outcome
    latency_ms: int = Field(ge=0)
    tokens_in: int = Field(ge=0)
    tokens_out: int = Field(ge=0)
    cost: float | None = Field(default=None, exclude_if=lambda value: value is None)
    """USD, only when the endpoint reported it; absent from the response otherwise."""
    request_id: str | None = None
    finish_reason: str | None = None
    stage: str | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="The turn stage the call's budget charged it to (#456), from the budget's "
        "per-kind accounting (`turn_report.budget.used_by_kind` counts the same keys): "
        "`render` (a character's render), `narrator` (the narrator's render), `extraction`, "
        "`composed` (the composed message's claim detection), `guardrail`, `salience`, "
        "`entailment`, `testimony`, `repair`, `polish`, `follow_up`, `director_order`, "
        "`director_tiebreak`, `age_repair`, `speculation` (#1117: a discarded next-speaker "
        "speculation's call, or an adopted one's context call; no part of the turn), or the "
        "call's purpose for a call no stage names. Absent for a call made outside a turn's "
        "budget.",
    )
    probe: bool = Field(
        default=False,
        exclude_if=lambda value: not value,
        description="`true` on a `response_format` probe the endpoint rejected with a 400 "
        "(ADR-180, #764): the call was sent and failed, but it decided nothing, so the turn "
        "budget refunds it and the call is asked again in the prompt as its first attempt; "
        "also on a streamed call the endpoint refused with a 400 naming `stream` (ADR-261, "
        "#1171), which is then sent whole from the same debit. "
        "`turn_report.budget.used` equals the number of `model_calls` entries without it. "
        "Absent on every other call.",
    )


class CallLog:
    """The model calls of one operation, in the order they were made."""

    def __init__(self) -> None:
        self.calls: list[ModelCall] = []
        self.first_started: float | None = None
        """When the operation's first model call started (``time.monotonic()``; #76)."""

    def by_purpose(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for call in self.calls:
            counts[call.purpose] = counts.get(call.purpose, 0) + 1
        return counts


CALL_LOG: ContextVar[CallLog | None] = ContextVar("CALL_LOG", default=None)


@contextmanager
def recording() -> Iterator[CallLog]:
    """Collect every model call made inside the block (in this task and the tasks it starts)."""
    log = CallLog()
    token = CALL_LOG.set(log)
    try:
        yield log
    finally:
        CALL_LOG.reset(token)


def merge(logs: Iterable[CallLog]) -> None:
    """#1116: add the calls of concurrent branches' own logs (each ran in its own
    ``recording()``) to the current operation's log, branch by branch in the order given, not
    the order the calls finished in, so ``model_calls`` keeps its documented order. The
    operation's first call is the earliest of theirs and its own. Nothing outside
    ``recording()``."""
    outer = CALL_LOG.get()
    if outer is None:
        return
    for log in logs:
        if log.first_started is not None and (
            outer.first_started is None or log.first_started < outer.first_started
        ):
            outer.first_started = log.first_started
        outer.calls.extend(log.calls)


def calls_so_far() -> int:
    """How many calls the current operation's log holds (0 outside ``recording()``)."""
    log = CALL_LOG.get()
    return 0 if log is None else len(log.calls)


def model_seconds_since(mark: int) -> float:
    """The summed latency of the calls the operation's log gained after ``calls_so_far()``
    answered ``mark`` (#182: a stage's time with its model calls left out)."""
    log = CALL_LOG.get()
    if log is None:
        return 0.0
    return sum(call.latency_ms for call in log.calls[mark:]) / 1000


def call_started() -> None:
    """A model call is starting: the operation's log keeps the first such moment (#76's
    ``first_call_offset_ms``)."""
    log = CALL_LOG.get()
    if log is not None and log.first_started is None:
        log.first_started = time.monotonic()


def model_label(model: str | None) -> str:
    """``model`` as a metric label: lower case, ``[a-z0-9._-]`` only, at most 100 characters."""
    cleaned = _LABEL_UNSAFE.sub("_", (model or "").lower()).strip("_")[:MAX_LABEL_CHARS]
    return cleaned or "unknown"


def purpose_label(purpose: str) -> str:
    """``purpose`` as a metric label, span attribute or log field: a built-in purpose or port
    by its name, a consumer purpose as ``consumer`` (#825)."""
    if purpose in DELIVERED or purpose in PORTS or purpose in RESERVED:
        return purpose
    return CONSUMER_LABEL


def outcome_of(error: BaseException) -> Outcome:
    """The outcome a failed call attempt records."""
    if isinstance(error, ModelError):
        return _UNAVAILABLE_OUTCOMES.get(str(error.details.get("reason")), "http_error")
    if isinstance(error, TimeoutError):
        return "timeout"
    return "cancelled"


def record(call: ModelCall, *, reasoning_tokens: int | None = None) -> None:
    """Count ``call`` in the metrics and append it to the operation's log, if one is open.
    ``reasoning_tokens`` (#1120: the provider's hidden-reasoning share of ``tokens_out``, when it
    reports one) goes on the span only, as a number."""
    model = model_label(call.model)
    purpose = purpose_label(call.purpose)
    MODEL_CALLS.labels(purpose, model, call.outcome).inc()
    MODEL_TOKENS.labels(purpose, "input").inc(call.tokens_in)
    MODEL_TOKENS.labels(purpose, "output").inc(call.tokens_out)
    if call.cost is not None and call.cost >= 0:
        MODEL_COST.labels(purpose, model).inc(call.cost)
    MODEL_LATENCY.labels(purpose).observe(call.latency_ms / 1000)
    # A child span of whatever is current (the turn, the job): identifiers and counts only (#74).
    attributes: dict[str, str | int] = {
        "epistrel.purpose": purpose,
        "epistrel.model": model,
        "epistrel.attempt": call.attempt,
        "epistrel.outcome": call.outcome,
    }
    if reasoning_tokens is not None:
        attributes["epistrel.reasoning_tokens"] = int(reasoning_tokens)
    tracing.finished_span("model_call", call.latency_ms / 1000, attributes)
    log = CALL_LOG.get()
    if log is not None:
        log.calls.append(call)


def count_stream(outcome: str) -> None:
    """#1177 (ADR-261): ``epistrel_model_stream_total{outcome}``: one call asked to stream,
    by how it came (a code, invariant 3)."""
    MODEL_STREAMS.labels(outcome=outcome).inc()


def sample(name: str, **labels: str) -> float:
    """The current value of one metric sample in the default registry (0 when unseen)."""
    return REGISTRY.get_sample_value(name, labels) or 0.0


__all__ = [
    "CALL_LOG",
    "CONSUMER_LABEL",
    "MODEL_CALLS",
    "MODEL_COST",
    "MODEL_LATENCY",
    "MODEL_STREAMS",
    "MODEL_TOKENS",
    "OUTCOMES",
    "STREAM_OUTCOMES",
    "CallLog",
    "ModelCall",
    "Outcome",
    "call_started",
    "calls_so_far",
    "count_stream",
    "merge",
    "model_label",
    "model_seconds_since",
    "outcome_of",
    "purpose_label",
    "record",
    "recording",
    "sample",
]
