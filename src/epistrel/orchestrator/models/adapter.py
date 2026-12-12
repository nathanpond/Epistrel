"""The adapter contract every model transport implements (FR-MODEL-1,11, NFR-PORT-2).

``ModelAdapter.complete(purpose, messages, params, response_schema=None)`` sends one chat
completion for a purpose and returns a ``ModelResult``. Two implementations ship:
``OpenAICompatibleAdapter`` (the ``openai`` SDK against any OpenAI-compatible endpoint) and
``StubAdapter`` (deterministic, for tests). ``EPISTREL_MODEL_ADAPTER`` picks one; nothing in
``epistrel.core`` knows which.

**Streaming** (#1171, #1158) is opt-in: an adapter that can stream also implements
``StreamingAdapter.complete_stream``, an async iterator of the reply's text deltas (``str``),
any usage the stream reports before its end (``StreamUsage``), and last the assembled
``ModelResult``, whose ``text`` is the deltas joined. Both shipped adapters implement it; the
Model Access Layer detects it with ``isinstance`` and sends any other adapter's calls whole
(``ModelAccessLayer.send_stream``). Deltas are story text: they never reach a log or a metric
(invariant 3).

Transport failures surface as the SDK's own exception types from both adapters;
``ModelAccessLayer`` maps every one to a ``ModelError`` (``errors.map_provider_error``).
"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

from epistrel.core.errors import InvalidRequest
from epistrel.orchestrator.models.errors import ModelError, ModelUnavailable

DEFAULT_TIMEOUT_S = 60.0
"""Per-call timeout when neither the purpose's config nor the call sets one."""

MAX_COMPLETION_TOKENS = 4_000
MAX_SEED = 2**31 - 1

EVAL_CASE_HEADER = "X-Eval-Case"
"""The line the Model Access Layer appends to a call's system message inside an eval scope
(``access.eval_scope``, #134): ``X-Eval-Case: <case id>``. It names an eval case, never story
content, so the stub can answer per case (``StubAdapter.case``)."""
EVAL_CASE_PATTERN = re.compile(rf"^{EVAL_CASE_HEADER}: (\S+)$", re.MULTILINE)


class Message(BaseModel):
    """One chat message sent to a model: its text and, for a multimodal one (#258:
    ``image_check``'s user message), the images it carries after the text, as URLs (a ``data:``
    URL for an image sent inline)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role: Literal["system", "user", "assistant"]
    content: str
    images: tuple[str, ...] = ()

    def wire(self) -> dict[str, Any]:
        """The message as Chat Completions takes it: ``{role, content}``, the content a string,
        or, with images, OpenAI's content array (a ``text`` part, then one ``image_url`` part
        per image)."""
        if not self.images:
            return {"role": self.role, "content": self.content}
        parts: list[dict[str, Any]] = [{"type": "text", "text": self.content}]
        parts.extend({"type": "image_url", "image_url": {"url": url}} for url in self.images)
        return {"role": self.role, "content": parts}


type Reasoning = Annotated[
    Literal["off", "low", "medium", "high"],
    Field(
        title="Reasoning",
        description=(
            "A model's hidden-reasoning setting on a model-config row (#1120, ADR-224): `off` "
            "turns reasoning off where the endpoint supports it; `low`, `medium` and `high` ask "
            "for that effort where it does; unset keeps the endpoint's default behaviour."
        ),
    ),
]
"""A model's hidden-reasoning setting (#1120)."""
REASONING_LEVELS: tuple[Reasoning, ...] = ("off", "low", "medium", "high")


class ModelParams(BaseModel):
    """Generation parameters; ``None`` inherits (call → purpose row → ``default`` row)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    temperature: StrictFloat | None = Field(default=None, ge=0.0, le=2.0)
    top_p: StrictFloat | None = Field(default=None, ge=0.0, le=1.0)
    max_tokens: StrictInt | None = Field(default=None, ge=1, le=MAX_COMPLETION_TOKENS)
    timeout: StrictFloat | None = Field(default=None, gt=0.0, le=600.0)
    stop: tuple[str, ...] | None = Field(default=None, max_length=4)
    seed: StrictInt | None = Field(default=None, ge=0, le=MAX_SEED)
    """The provider's sampling seed (OpenAI ``seed``), for reproducible runs; the eval harness
    sets one per run seed (#134). Providers treat it as best effort."""
    reasoning: Reasoning | None = Field(
        default=None,
        description="The model's hidden reasoning (#1120): `off`, `low`, `medium` or `high`; "
        "`null` keeps the endpoint's default (api.anthropic.com: off). Sent to "
        "api.anthropic.com and api.deepseek.com (`off` only) and openrouter.ai (`off` and the "
        "levels); any other endpoint is sent nothing for it, and the configuration logs a "
        "warning.",
    )
    """#1120 (ADR-224): the model's hidden reasoning. ``off`` turns it off, a level asks for
    that depth, and ``None`` keeps each endpoint's own default (api.anthropic.com: off, #735).
    The adapter maps it per endpoint (``openai_compatible.reasoning_extras``); an endpoint with
    no mapping is sent nothing for it."""

    def merged(self, override: ModelParams | None) -> ModelParams:
        """These params with every key ``override`` sets replacing ours."""
        if override is None:
            return self
        return self.model_copy(update=override.model_dump(exclude_none=True))

    def wire(self) -> dict[str, Any]:
        """The set keys, JSON-ready (``stop`` as a list)."""
        values = self.model_dump(exclude_none=True)
        if "stop" in values:
            values["stop"] = list(values["stop"])
        return values


class ModelResult(BaseModel):
    """What one completion returned, plus what it cost (FR-MODEL-12 counts these)."""

    model_config = ConfigDict(frozen=True)

    text: str
    finish_reason: str | None
    model: str
    latency_ms: int
    tokens_in: int | None = None
    tokens_out: int | None = None
    cost: float | None = None
    request_id: str | None = None
    refused: bool = False
    """The provider set the message's ``refusal`` instead of answering (structured calls treat
    it as unparseable)."""
    reported_version: str | None = None
    """#234: the version the provider reported for the model (``system_fingerprint``)."""
    reasoning_tokens: int | None = None
    """#1120: the hidden-reasoning share of ``tokens_out``, when the provider reports it
    (``usage.completion_tokens_details.reasoning_tokens``)."""


@dataclass(frozen=True, slots=True)
class StreamUsage:
    """Token counts a stream reported before its end (#1171): a provider that sends usage on
    every chunk, or the stub. The Model Access Layer records them on a stream the consumer
    stopped early; the end's ``ModelResult`` carries the final counts."""

    tokens_in: int | None = None
    tokens_out: int | None = None


type StreamItem = str | StreamUsage | ModelResult
"""What ``StreamingAdapter.complete_stream`` yields: a non-empty text delta, usage so far, or
(last, once) the assembled result."""

type StreamOutcome = Literal["used", "fallback", "unsupported"]
"""How a streamed call came (#1171): ``used`` (it streamed, or a held answer was replayed as
chunks), ``fallback`` (the endpoint refused ``stream`` with a 400 naming it, now or earlier at
this ``config_revision``, so the call was sent whole) or ``unsupported`` (the adapter is not a
``StreamingAdapter``, so the call was sent whole). A structured call's mode has no bearing:
parse-validate-retry calls stream too."""


@dataclass(frozen=True, slots=True)
class StreamedCall:
    """The end of ``ModelAccessLayer.send_stream`` (#1171): the answer exactly as ``send``
    would have returned it (the chunks before it join to its ``text``), and how it came."""

    result: ModelResult
    stream: StreamOutcome


class UnknownPurpose(InvalidRequest):
    """A call named a purpose that is not delivered. ``details.reason``: ``unknown`` or
    ``reserved`` (with ``milestone``)."""


class UndeclaredInput(InvalidRequest):
    """A payload carried a field its purpose does not declare (FR-MODEL-13)."""


class ProbeResult(BaseModel):
    """A protocol probe's answer: the endpoint's model list and the model that completed."""

    model_config = ConfigDict(frozen=True)

    models: tuple[str, ...]
    model: str


PROBE_MESSAGES = (Message(role="user", content="Reply with the single word: ready"),)
"""The protocol probe's one completion: no story content, nothing to validate."""
PROBE_TIMEOUT_S = 30.0


REQUEST_FIELDS: ContextVar[tuple[str, ...] | None] = ContextVar("REQUEST_FIELDS", default=None)
"""The declared input field paths of the call in progress, set by ``ModelAccessLayer.call`` so
the stub can record them; never holds values."""


def eval_case_of(messages: Sequence[Message]) -> str | None:
    """The eval case a request names (its ``X-Eval-Case`` line), or ``None``."""
    for message in messages:
        found = EVAL_CASE_PATTERN.search(message.content)
        if found is not None:
            return found.group(1)
    return None


@runtime_checkable
class ModelAdapter(Protocol):
    """One model transport."""

    name: str

    async def complete(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[BaseModel] | None = None,
    ) -> ModelResult: ...

    async def probe(self, purpose: str) -> ProbeResult:
        """Protocol compatibility for ``purpose``'s endpoint: ``/models`` plus one completion."""
        ...

    async def aclose(self) -> None: ...


@runtime_checkable
class StreamingAdapter(ModelAdapter, Protocol):
    """A transport that can also stream a completion (#1171). ``complete_stream`` sends the
    same request as ``complete`` with ``stream`` on, and yields ``StreamItem``s: text deltas as
    they arrive, then the assembled ``ModelResult`` (the same fields ``complete`` returns).
    Failures escape as the SDK's exception types, as from ``complete``, before or between
    chunks. Closing the iterator early (``aclose``) closes the HTTP stream."""

    def complete_stream(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[BaseModel] | None = None,
    ) -> AsyncGenerator[StreamItem]: ...


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "EVAL_CASE_HEADER",
    "MAX_SEED",
    "PROBE_MESSAGES",
    "PROBE_TIMEOUT_S",
    "REASONING_LEVELS",
    "REQUEST_FIELDS",
    "Message",
    "ModelAdapter",
    "ModelError",
    "ModelParams",
    "ModelResult",
    "ModelUnavailable",
    "ProbeResult",
    "Reasoning",
    "StreamItem",
    "StreamOutcome",
    "StreamUsage",
    "StreamedCall",
    "StreamingAdapter",
    "UndeclaredInput",
    "UnknownPurpose",
    "eval_case_of",
]
