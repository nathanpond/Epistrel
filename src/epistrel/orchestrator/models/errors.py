"""The Model Access Layer's error family and the one place provider failures are mapped
(FR-MODEL-6, NFR-REL-3).

Both adapters let the ``openai`` SDK's own exception types escape; ``ModelAccessLayer`` sends
every one through ``map_provider_error``, so a caller only ever sees a ``ModelError``:

- ``ModelUnavailable`` (503 ``model_unavailable``): no usable answer for the purpose.
  ``details``: ``purpose``, ``reason`` (see ``UnavailableReason``), and, when known,
  ``provider_status`` (the HTTP status the provider answered) and ``attempts`` (model calls
  made). A 429's ``Retry-After`` is passed through as a response header, never on other
  statuses. The provider's own message is never copied: it can echo the prompt, so the error
  names only the exception class's reason (invariant 3).
- ``TurnDeadlineExceeded`` (504 ``turn_deadline_exceeded``, #1104, ADR-223): the turn's (or the
  call's) deadline passed before a usable answer. It is a ``ModelUnavailable`` with
  ``reason=deadline``, so every caller that degrades on a deadline still sees one; only its code
  and status differ, so a consumer can tell "too slow" from "the provider is down".
  ``details``: ``purpose``, ``reason``, ``elapsed_ms``, ``model_calls``, ``deadline_s`` and
  ``stage`` (the budget's stage when the deadline hit, ``null`` when none was charging).
- ``EmptyCompletion`` (503 ``model_unavailable``, ``reason=empty``): an unstructured call
  answered nothing but whitespace. A caller may regenerate once (#57) before letting it out.
- ``ResponseFormatRejected``: the endpoint answered ``response_format`` with a 400; the
  structured caller falls back to parse-validate-retry. Uncaught it is an ordinary 503.
- ``BudgetExhausted``: a call the turn's budget cannot afford is not made (#69 owns the
  turn-level shape).

A turn that lets any of these escape fails as a whole: ``Operation`` rolls back, so no event is
written and the revision does not move.
"""

from __future__ import annotations

import json
import logging
from json import JSONDecodeError
from typing import TYPE_CHECKING, Any, Literal

import openai

from epistrel.core.errors import EpistrelError
from epistrel.orchestrator.models.provider_schema import rejects_grammar_size

if TYPE_CHECKING:
    from epistrel.orchestrator.budget import TurnBudget

log = logging.getLogger(__name__)

type UnavailableReason = Literal[
    "not_configured",
    "no_api_key",
    "auth",
    "timeout",
    "connection",
    "http_error",
    "rate_limited",
    "garbage",
    "deadline",
    "empty",
]


class ModelError(EpistrelError):
    """Base of every Model Access Layer failure."""

    code = "model_error"
    http_status = 502


class ModelUnavailable(ModelError):
    """No usable model answer for the purpose. ``details``: ``purpose``, ``reason``, and when
    known ``provider_status`` and ``attempts``."""

    code = "model_unavailable"
    http_status = 503

    def __init__(
        self,
        purpose: str,
        reason: str,
        message: str | None = None,
        *,
        provider_status: int | None = None,
        attempts: int | None = None,
        retry_after: str | None = None,
    ) -> None:
        details: dict[str, Any] = {"purpose": purpose, "reason": reason}
        if provider_status is not None:
            details["provider_status"] = provider_status
        if attempts is not None:
            details["attempts"] = attempts
        super().__init__(
            message or f"no model is available for {purpose!r} ({reason})", details=details
        )
        self.purpose = purpose
        self.reason = reason
        self.retry_after = retry_after if reason == "rate_limited" else None

    def with_attempts(self, attempts: int) -> ModelUnavailable:
        """This error with ``details.attempts`` set (the structured caller counts its calls)."""
        self.details["attempts"] = attempts
        return self

    def response_headers(self) -> dict[str, str]:
        return {"Retry-After": self.retry_after} if self.retry_after else {}


class TurnDeadlineExceeded(ModelUnavailable):
    """The turn's or the call's deadline passed (#1104, ADR-223): 504 ``turn_deadline_exceeded``.
    ``details``: ``purpose``, ``reason`` (``deadline``), ``elapsed_ms``, ``deadline_s``,
    ``stage`` (the budget's stage when the deadline hit, else the purpose), ``model_calls`` (the
    operation's recorded calls, as a failed turn reports them, #69) and, when the caller counts
    them, ``attempts``."""

    code = "turn_deadline_exceeded"
    http_status = 504

    def __init__(
        self,
        purpose: str,
        *,
        elapsed_ms: int | None = None,
        deadline_s: float | None = None,
        stage: str | None = None,
        attempts: int | None = None,
    ) -> None:
        super().__init__(
            purpose,
            "deadline",
            f"the deadline passed before {purpose!r} answered",
            attempts=attempts,
        )
        self.details.update(
            {"elapsed_ms": elapsed_ms, "deadline_s": deadline_s, "stage": stage or purpose}
        )
        self.observed()

    def observed(self) -> TurnDeadlineExceeded:
        """``details.model_calls``: the calls the current operation has recorded so far
        (``metrics.recording``; empty outside one). Called again once the failed attempt
        itself is recorded."""
        # Imported here: ``metrics`` imports this module.
        from epistrel.orchestrator.models.metrics import CALL_LOG

        log = CALL_LOG.get()
        calls = [] if log is None else [c.model_dump(mode="json") for c in log.calls]
        self.details["model_calls"] = calls
        return self

    @classmethod
    def of(
        cls, purpose: str, budget: TurnBudget, *, attempts: int | None = None
    ) -> TurnDeadlineExceeded:
        """The error for ``budget``'s deadline passing during ``purpose``'s call."""
        return cls(
            purpose,
            elapsed_ms=budget.elapsed_ms(),
            deadline_s=budget.deadline_s,
            stage=budget.kind_of(purpose),
            attempts=attempts,
        )


class ResponseFormatRejected(ModelUnavailable):
    """The endpoint refused ``response_format: json_schema`` (a 400 whose body names it)."""

    def __init__(self, purpose: str) -> None:
        super().__init__(
            purpose,
            "http_error",
            f"the endpoint for {purpose!r} does not accept response_format",
            provider_status=400,
        )


class SchemaTooLarge(ResponseFormatRejected):
    """api.anthropic.com's strict mode refused this one schema: its compiled grammar is over the
    provider's size limit (#1009). Other schemas on the same endpoint may still go in
    ``json_schema`` mode, so ``structured_call`` remembers it per schema, not per endpoint."""

    def __init__(self, purpose: str) -> None:
        ModelUnavailable.__init__(
            self,
            purpose,
            "http_error",
            f"the response schema for {purpose!r} is too large for the endpoint's strict mode",
            provider_status=400,
        )


class EmptyCompletion(ModelError):
    """An unstructured call came back empty or whitespace-only (``reason=empty``)."""

    code = "model_unavailable"
    http_status = 503

    def __init__(self, purpose: str) -> None:
        super().__init__(
            f"the model for {purpose!r} returned an empty completion",
            details={"purpose": purpose, "reason": "empty"},
        )
        self.purpose = purpose


class BudgetExhausted(ModelError):
    """The turn's budget cannot afford another model call; the call was not made."""

    code = "budget_exhausted"
    http_status = 503

    def __init__(self, purpose: str, used: int, max_calls: int | None) -> None:
        super().__init__(
            f"the turn's model-call budget is spent ({used} of {max_calls})",
            details={"purpose": purpose, "used": used, "max_calls": max_calls},
        )


class ProviderGarbage(Exception):
    """The provider answered 200 with a body that is not a chat completion (raised by the
    ``openai`` adapter, mapped to ``reason=garbage``)."""


def _text_of(exc: openai.APIStatusError) -> str:
    try:
        body = json.dumps(exc.body) if exc.body is not None else ""
    except TypeError, ValueError:
        body = ""
    return f"{exc.message} {body}"


def _mentions_response_format(exc: openai.APIStatusError) -> bool:
    return "response_format" in _text_of(exc)


def map_provider_error(purpose: str, exc: BaseException) -> ModelError | None:
    """The ``ModelError`` a provider failure means, or ``None`` when ``exc`` is not one
    (an engine bug, which must propagate as itself)."""
    if isinstance(exc, ModelError):
        return exc
    error: ModelError | None
    if isinstance(exc, openai.APITimeoutError):
        error = ModelUnavailable(purpose, "timeout")
    elif isinstance(exc, openai.APIConnectionError):
        error = ModelUnavailable(purpose, "connection")
    elif isinstance(exc, openai.RateLimitError):
        error = ModelUnavailable(
            purpose,
            "rate_limited",
            provider_status=exc.status_code,
            retry_after=exc.response.headers.get("retry-after"),
        )
    elif isinstance(exc, openai.AuthenticationError | openai.PermissionDeniedError):
        error = ModelUnavailable(purpose, "auth", provider_status=exc.status_code)
    elif isinstance(exc, openai.BadRequestError) and rejects_grammar_size(_text_of(exc)):
        error = SchemaTooLarge(purpose)
    elif isinstance(exc, openai.BadRequestError) and _mentions_response_format(exc):
        error = ResponseFormatRejected(purpose)
    elif isinstance(exc, openai.APIStatusError):
        error = ModelUnavailable(purpose, "http_error", provider_status=exc.status_code)
    elif isinstance(exc, openai.APIResponseValidationError | ProviderGarbage | JSONDecodeError):
        # The SDK raises JSONDecodeError for a body that is not JSON at all.
        error = ModelUnavailable(purpose, "garbage")
    else:
        return None
    # Imported here: ``metrics`` imports this module. A consumer purpose is logged as
    # ``consumer``, never by its name (#825).
    from epistrel.orchestrator.models.metrics import purpose_label

    log.warning(
        "model call failed purpose=%s reason=%s status=%s error=%s",
        purpose_label(purpose),
        error.details.get("reason"),
        error.details.get("provider_status"),
        type(exc).__name__,
    )
    return error


__all__ = [
    "BudgetExhausted",
    "EmptyCompletion",
    "ModelError",
    "ModelUnavailable",
    "ProviderGarbage",
    "ResponseFormatRejected",
    "SchemaTooLarge",
    "TurnDeadlineExceeded",
    "UnavailableReason",
    "map_provider_error",
]
