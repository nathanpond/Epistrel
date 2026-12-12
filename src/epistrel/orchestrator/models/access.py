"""The Model Access Layer: every model call goes through here (FR-MODEL-1, NFR-PORT-2).

``ModelAccessLayer.from_settings`` picks the adapter from ``EPISTREL_MODEL_ADAPTER``
(``openai`` or ``stub``); ``epistrel.Engine`` owns one and binds it to the database. A call
names a delivered purpose: ``call(purpose, inputs, params)`` validates ``inputs`` against the
purpose's input schema (an undeclared field is refused), renders its template, and completes;
``complete(purpose, messages, params)`` sends prepared messages. Under the stub, calls never
need ``model_config``: the stub only reports the configured model name when a database is bound.

**Routing** (#325): ``routing(routes)`` scopes a story's per-purpose routes (``config.Route``,
from its effective configuration's ``models.purposes``) to the calls made inside it, in this task
and the tasks it starts. ``resolve`` lays the route over the deployment's configuration
(``config.routed``), so the adapter, the model a call is recorded under and the stub's reported
model all follow it. A Lite turn routes from the configuration it captured at its start, and the
``lite_summary`` job from the story's; calls outside a story (rating suggestions, catalog checks,
probes) use the deployment's configuration.

**Consumer purposes** (FR-MODEL-14, #824): a name the registry does not declare resolves through
the consumer purpose store (``consumer_purpose``, cached per ``config_revision``; see
``consumer.py``). ``send`` accepts a live one and refuses an archived one (410
``purpose_archived``); its configuration is its own ``model_config`` row over ``generation``'s
(``config.parent_of``), and no story route applies to it.

Every call goes through ``send``, which is where provider failures stop (FR-MODEL-6, NFR-REL-3):
the call is bounded by its timeout (the purpose's ``params.timeout``, default 60 s) and by the
turn's deadline when a ``TurnBudget`` is passed, whichever is sooner (``TurnBudget.clamp``), and
debits that budget: a first attempt may spend a reserved slot, a retry (``attempt`` > 1) only
the unreserved remainder, and a call the budget cannot afford is not made (``BudgetExhausted``,
#69);
every SDK exception becomes a ``ModelError`` (``errors.map_provider_error``). An unstructured
call that answers only whitespace raises ``EmptyCompletion``. Structured results go through
``structured_call`` (``structured.py``), which never returns a partially parsed object.

**Eval scope** (#134): inside ``eval_scope(case_id, seed)`` every call ``send`` makes carries
an ``X-Eval-Case: <case id>`` line appended to its system message (a system message of its own
when the prompt has none), and the run's ``seed`` when the call's params set none. Only the eval
harness opens one; outside it nothing is added, so every other prompt is byte-identical.

A completion's text leaves ``send`` without NUL characters (#275): PostgreSQL cannot store one,
and a model's answer reaches event payloads (a generation, a guardrail's reason), so a NUL failed
the commit with a database error. The model wrote it, not the caller, so it is removed rather
than refused; only the purpose and the count are logged (invariant 3).

**Streaming** (#1171, #1158): ``send_stream`` is ``send`` as an async iterator: the answer's
text chunks as they arrive, then one ``StreamedCall`` holding the ``ModelResult`` ``send`` would
have returned (the chunks join to its ``text``, NULs removed from each) and how it came
(``StreamOutcome``). It keeps ``send``'s accounting: the checks and the one budget debit happen
before the request; the call is recorded once (when it ends, fails, or is cancelled); its
timeout and the turn's deadline bound the whole stream, the request and every chunk; an eval
trace gets the exchange with the assembled reply; and under a held play (#718) a kept answer is
replayed as chunks of ``REPLAY_CHUNK_CHARS`` and a new one is kept. An adapter that cannot
stream (not a ``StreamingAdapter``) is sent the call whole (``unsupported``), and so is an
endpoint that refused ``stream`` with a 400 naming it (``fallback``): the refusal is recorded as
a probe (``ModelCall.probe``, as ADR-180's ``response_format`` probe), the same debit pays for
the whole call, and ``StreamMemo`` remembers the endpoint and model until the
``config_revision`` moves. A whole call's text comes as one chunk. A consumer that stops early
closes the iterator (``contextlib.aclosing``): the HTTP stream is closed and the call is recorded
once as ``cancelled``, with whatever usage the stream had reported, and is not refunded. An
answered call counts once in ``epistrel_model_stream_total{outcome}`` by how it came (#1177; a
failed or cancelled one does not). No chunk reaches a log or a metric (invariant 3).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

import openai
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core import latency
from epistrel.core.errors import NUL
from epistrel.core.settings_schema import StructuredSettings
from epistrel.orchestrator.budget import Claim, TurnBudget
from epistrel.orchestrator.models import config as model_config
from epistrel.orchestrator.models import reported_version
from epistrel.orchestrator.models.adapter import (
    DEFAULT_TIMEOUT_S,
    EVAL_CASE_HEADER,
    PROBE_TIMEOUT_S,
    REQUEST_FIELDS,
    Message,
    ModelAdapter,
    ModelParams,
    ModelResult,
    ProbeResult,
    StreamedCall,
    StreamingAdapter,
    StreamItem,
    StreamOutcome,
    StreamUsage,
    UndeclaredInput,
    UnknownPurpose,
)
from epistrel.orchestrator.models.call_trace import (
    CALL_PROMPTS,
    CALL_TRACE,
    EXCHANGES,
    STRUCTURED_SCHEMA,
    CallTraceSink,
    Exchange,
)
from epistrel.orchestrator.models.config import (
    ConfigCache,
    ConfigEntry,
    EffectiveConfig,
    KeyBox,
    Route,
    routed,
)
from epistrel.orchestrator.models.consumer import ConsumerPurposes, ResolvedPurpose
from epistrel.orchestrator.models.errors import (
    BudgetExhausted,
    EmptyCompletion,
    ModelError,
    ModelUnavailable,
    ResponseFormatRejected,
    TurnDeadlineExceeded,
    map_provider_error,
)
from epistrel.orchestrator.models.held import HELD_CALLS
from epistrel.orchestrator.models.metrics import (
    ModelCall,
    Outcome,
    call_started,
    count_stream,
    outcome_of,
    purpose_label,
    record,
)
from epistrel.orchestrator.models.openai_compatible import OpenAICompatibleAdapter, rejects_stream
from epistrel.orchestrator.models.prompts import payload_fields, render
from epistrel.orchestrator.models.registry import (
    DELIVERED,
    PORTS,
    RESERVED,
    InputSchema,
    Purpose,
    declared_paths,
)
from epistrel.orchestrator.models.structured import (
    DeterministicFirst,
    ResponseFormatMemo,
    Uncertain,
    structured_call,
)
from epistrel.orchestrator.models.stub import StubAdapter

if TYPE_CHECKING:
    from epistrel.orchestrator.embeddings.service import EmbeddingService

log = logging.getLogger(__name__)


NO_ROUTES: Mapping[str, Route] = MappingProxyType({})
ROUTES: ContextVar[Mapping[str, Route]] = ContextVar("ROUTES", default=NO_ROUTES)
"""The per-purpose routes of the story whose calls are being made (``routing``)."""


@contextmanager
def routing(routes: Mapping[str, Route]) -> Iterator[None]:
    """Route the calls made inside the block by ``routes`` (a story's ``config.routes_of``)."""
    token = ROUTES.set(MappingProxyType(dict(routes)))
    try:
        yield
    finally:
        ROUTES.reset(token)


@dataclass(frozen=True, slots=True)
class EvalScope:
    """The eval case the calls in progress belong to, and the run's seed (#134)."""

    case_id: str
    seed: int | None = None


EVAL_SCOPE: ContextVar[EvalScope | None] = ContextVar("EVAL_SCOPE", default=None)
"""The eval case of the calls being made (``eval_scope``); ``None`` outside the harness."""


@contextmanager
def eval_scope(case_id: str, seed: int | None = None) -> Iterator[None]:
    """Mark the calls made inside the block as eval case ``case_id`` under ``seed`` (see the
    module docstring). A case id is one token: no whitespace."""
    if not case_id or any(ch.isspace() for ch in case_id):
        raise ValueError(f"an eval case id is one non-empty token, got {case_id!r}")
    token = EVAL_SCOPE.set(EvalScope(case_id, seed))
    try:
        yield
    finally:
        EVAL_SCOPE.reset(token)


def _in_scope(
    messages: Sequence[Message], params: ModelParams
) -> tuple[Sequence[Message], ModelParams]:
    """``messages`` and ``params`` as the current eval scope sends them (unchanged outside one)."""
    scope = EVAL_SCOPE.get()
    if scope is None:
        return messages, params
    line = f"{EVAL_CASE_HEADER}: {scope.case_id}"
    marked = list(messages)
    first = next((i for i, m in enumerate(marked) if m.role == "system"), None)
    if first is None:
        marked.insert(0, Message(role="system", content=line))
    else:
        marked[first] = Message(role="system", content=f"{marked[first].content}\n\n{line}")
    if params.seed is None and scope.seed is not None:
        params = params.model_copy(update={"seed": scope.seed})
    return marked, params


def get_delivered(name: str) -> Purpose:
    """The delivered purpose ``name``; 422 for a reserved or unknown one."""
    purpose = DELIVERED.get(name)
    if purpose is not None:
        return purpose
    if name in PORTS:
        raise UnknownPurpose(
            f"{name!r} is a port, not a chat purpose",
            details={"purpose": name, "reason": "port"},
        )
    reserved = RESERVED.get(name)
    if reserved is not None:
        raise UnknownPurpose(
            f"model purpose {name!r} is reserved for {reserved.milestone}",
            details={"purpose": name, "reason": "reserved", "milestone": reserved.milestone},
        )
    raise UnknownPurpose(
        f"unknown model purpose {name!r}", details={"purpose": name, "reason": "unknown"}
    )


def build_inputs(purpose: Purpose, inputs: InputSchema | Mapping[str, Any]) -> InputSchema:
    """``inputs`` as exactly the purpose's schema; any field it does not declare is refused.

    A subclass instance (a test builder adding a field, say) is re-validated as the declared
    schema, so its extra field is refused rather than silently carried.
    """
    schema = purpose.input_schema
    if type(inputs) is schema:
        return inputs
    raw = inputs.model_dump() if isinstance(inputs, BaseModel) else dict(inputs)
    try:
        return schema.model_validate(raw)
    except ValidationError as exc:
        extra = sorted(
            ".".join(str(part) for part in error["loc"])
            for error in exc.errors()
            if error["type"] == "extra_forbidden"
        )
        if extra:
            raise UndeclaredInput(
                f"{purpose.name} does not declare input field(s): {', '.join(extra)}",
                details={"purpose": purpose.name, "fields": extra},
            ) from None
        raise UndeclaredInput(
            f"invalid inputs for {purpose.name}",
            details={
                "purpose": purpose.name,
                "fields": sorted(".".join(str(p) for p in e["loc"]) for e in exc.errors()),
            },
        ) from None


def declared_fields(purpose: Purpose) -> frozenset[str]:
    """Every field path ``purpose`` declares (nested models included)."""
    return declared_paths(purpose.input_schema)


NOT_ATTEMPTED = frozenset({"not_configured", "no_api_key"})
"""Failures the adapter raises before sending anything; they are not call attempts."""


def _attempted(error: ModelError) -> bool:
    return error.details.get("reason") not in NOT_ATTEMPTED


def _without_nul(purpose: str, result: ModelResult) -> ModelResult:
    """``result`` with the NUL characters removed from its text (#275; see the module
    docstring)."""
    count = result.text.count(NUL)
    if not count:
        return result
    log.warning(
        "model answer held NUL characters purpose=%s removed=%d", purpose_label(purpose), count
    )
    return result.model_copy(update={"text": result.text.replace(NUL, "")})


def _elapsed_ms(started: float) -> int:
    return max(0, round((time.perf_counter() - started) * 1000))


def _has_text(result: ModelResult) -> bool:
    return bool(result.text.strip())


REPLAY_CHUNK_CHARS = 64
"""#1171: the size of the chunks a held answer is replayed in by ``send_stream``."""


class StreamMemo:
    """``(base_url, model)`` pairs whose endpoint refused ``stream`` (a 400 naming it, #1171),
    each valid only at the ``config_revision`` it was learned at, as ``ResponseFormatMemo``."""

    def __init__(self) -> None:
        self._refused: dict[tuple[str, str], int] = {}

    def supported(self, key: tuple[str, str], revision: int) -> bool:
        learned = self._refused.get(key)
        if learned is not None and learned != revision:
            del self._refused[key]
            return True
        return learned is None

    def reject(self, key: tuple[str, str], revision: int) -> None:
        self._refused[key] = revision

    def clear(self) -> None:
        self._refused.clear()


async def _replayed(result: ModelResult) -> AsyncGenerator[StreamItem]:
    """A held answer as a stream (#1171): its text in chunks, then the answer."""
    text = result.text
    for start in range(0, len(text), REPLAY_CHUNK_CHARS):
        yield text[start : start + REPLAY_CHUNK_CHARS]
    yield result


def _trace(
    sink: CallTraceSink,
    purpose: str,
    attempt: int,
    response_schema: type[BaseModel] | None,
    started: float,
    opened: list[Exchange],
    error: BaseException | None,
) -> None:
    """Hand an eval run's trace sink one call (#737, ``call_trace``): nothing when the adapter
    sent no request (the stub, a held answer)."""
    if not opened:
        return
    schema = response_schema.__name__ if response_schema is not None else STRUCTURED_SCHEMA.get()
    call: dict[str, Any] = {
        "purpose": purpose,
        "attempt": attempt,
        "schema": schema,
        "latency_ms": _elapsed_ms(started),
    }
    if error is not None:
        call["raised"] = type(error).__name__
        call["raised_code"] = getattr(error, "code", None)
    sink.record(call, opened)


class ModelAccessLayer:
    """One adapter for every purpose, plus the configuration it reads."""

    def __init__(self, settings: Settings, adapter: ModelAdapter | None = None) -> None:
        self.settings = settings
        self.keybox = KeyBox(settings.config_key)
        self.cache = ConfigCache()
        self.consumer = ConsumerPurposes()
        self.response_format = ResponseFormatMemo()
        self.streaming = StreamMemo()
        """#1171: endpoints that refused ``stream``."""
        self._db: AsyncEngine | None = None
        self.adapter: ModelAdapter = adapter or self._make_adapter(settings)
        # The embedding port (#138): its own adapter (EPISTREL_EMBEDDING_ADAPTER), row and
        # accounting. Imported here: the embeddings package imports this one's modules.
        from epistrel.orchestrator.embeddings.service import EmbeddingService

        self.embeddings: EmbeddingService = EmbeddingService(settings, self.keybox)
        # The image adapter (#254): the image_generation port's row names it.
        from epistrel.orchestrator.images.registry import ImageAdapters

        self.images: ImageAdapters = ImageAdapters(self)

    @classmethod
    def from_settings(cls, settings: Settings) -> ModelAccessLayer:
        return cls(settings)

    def _make_adapter(self, settings: Settings) -> ModelAdapter:
        if settings.model_adapter == "stub":
            return StubAdapter(
                model_lookup=self._configured_model,
                latency_s=settings.stub_latency_s,
                render_claims=[
                    c.model_dump(exclude_none=True) for c in settings.stub_render_claims
                ],
            )
        return OpenAICompatibleAdapter(self.resolve, self.keybox)

    def bind(self, db: AsyncEngine | None) -> None:
        self._db = db
        self.cache.clear()
        self.consumer.clear()
        self.response_format.clear()
        self.streaming.clear()
        self.embeddings.bind(db)

    @property
    def db(self) -> AsyncEngine:
        if self._db is None:
            raise RuntimeError("the Model Access Layer has no database; bind one first")
        return self._db

    @property
    def stub(self) -> StubAdapter:
        """The stub adapter (``EPISTREL_MODEL_ADAPTER=stub`` only)."""
        if not isinstance(self.adapter, StubAdapter):
            raise RuntimeError("the model adapter is not the stub")
        return self.adapter

    async def consumer_purpose(self, name: str, version: int | None = None) -> ResolvedPurpose:
        """The consumer purpose ``name`` at ``version`` (default: its latest), resolved through
        the store and cached per ``config_revision`` (``consumer.ConsumerPurposes``): its
        compiled templates and its output model. 422 for an unknown name, 410
        ``purpose_archived``, 404 ``version_not_found`` (FR-MODEL-14, #824)."""
        return await self.consumer.resolve(self.db, name, version)

    async def check_purpose(self, purpose: str) -> None:
        """Pass for a delivered purpose or a live consumer purpose (#824); refuse anything
        else as ``get_delivered`` and ``consumer_purpose`` do."""
        if purpose in DELIVERED:
            return
        if purpose in PORTS or purpose in RESERVED or self._db is None:
            get_delivered(purpose)
        await self.consumer_purpose(purpose)

    async def resolve(self, purpose: str) -> EffectiveConfig:
        """``purpose``'s effective configuration as of the current ``config_revision``, under
        the current story's route for it (``routing``) when it has one."""
        return routed(await self.cache.effective(self.db, purpose), ROUTES.get().get(purpose))

    async def _configured_model(self, purpose: str) -> str | None:
        if self._db is None:
            return None
        return (await self.resolve(purpose)).model

    async def endpoint(self, purpose: str) -> tuple[str, str, int]:
        """``(base_url, model, config_revision)`` a call for ``purpose`` would use now (the
        adapter's name stands in for the URL when nothing is configured or bound)."""
        if self._db is None:
            return self.adapter.name, self.adapter.name, 0
        config = await self.resolve(purpose)
        return config.base_url or self.adapter.name, config.model or "", config.revision

    async def latency_estimates(self) -> dict[str, dict[str, float]]:
        """``purpose_latency_estimates`` as of the current revision (#602; the seeded map
        with no database)."""
        if self._db is None:
            return latency.seeded()
        return await self.cache.estimates(self.db)

    async def model_for(self, purpose: str) -> str | None:
        """The model a ``purpose`` call would be sent to now, under the current story's route
        (``None``: none configured, or no database)."""
        return await self._configured_model(purpose) or None

    async def structured_settings(self) -> StructuredSettings:
        """``structured_retry_budget`` and ``uncertain_below`` as of the current revision."""
        if self._db is None:
            return StructuredSettings()
        return (await self.cache.structured(self.db))[1]

    async def _timeout(self, purpose: str, params: ModelParams) -> float:
        if params.timeout is not None:
            return params.timeout
        if self._db is None:
            return DEFAULT_TIMEOUT_S
        return (await self.resolve(purpose)).params.timeout or DEFAULT_TIMEOUT_S

    async def send(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams | None,
        response_schema: type[BaseModel] | None,
        *,
        budget: TurnBudget | None = None,
        attempt: int = 1,
        usable: Callable[[ModelResult], bool] | None = None,
        format_probe: bool = False,
    ) -> ModelResult:
        """One adapter call, exactly as given (``response_schema`` ``None`` sends no
        ``response_format``), bounded by the call's timeout and the budget's deadline and
        debited from the budget. Every provider failure leaves as a ``ModelError``.

        The attempt is recorded once (``metrics.record``: counters and the operation's
        ``model_calls``), as ``attempt`` of its caller's sequence; an answer ``usable`` rejects
        is recorded as ``invalid_output`` and still returned for the caller to handle.
        ``format_probe``: the caller refunds this call's budget slot if the endpoint rejects its
        ``response_format`` (``structured_call``, #759), so that rejection is recorded with
        ``probe`` set (ADR-180, #764). ``purpose`` is a delivered purpose or a live consumer
        purpose (#824: routed by its own ``model_config`` row, else ``generation``'s)."""
        await self.check_purpose(purpose)
        messages, params = _in_scope(messages, params or ModelParams())
        first = attempt == 1
        if budget is not None:
            if budget.expired():
                raise TurnDeadlineExceeded.of(purpose, budget)
            # A first attempt may spend a reserved slot (a named one only its owner, #156); a
            # retry only the unreserved remainder.
            if not budget.affordable(purpose, first=first):
                raise BudgetExhausted(purpose, budget.used, budget.max_calls)
        limit, reason = await self._timeout(purpose, params), "timeout"
        # #456: the stage the budget charges the call to (``TurnBudget.kind_of``: render,
        # narrator, extraction, polish, repair, ...), reported on its ``model_calls`` entry.
        stage = None if budget is None else budget.kind_of(purpose)
        claim: Claim | None = None  # #1116: what the debit spent, for an exact refund
        if budget is not None:
            limit, reason = budget.clamp(limit)
            claim = budget.debit(claim=first, purpose=purpose)
        model = await self._model_name(purpose)
        call_started()
        started = time.perf_counter()
        bound = asyncio.timeout(limit)
        held = HELD_CALLS.get()
        # #718: a held play answers a call it recorded from the hold, sending nothing.
        kept = None if held is None else held.take(purpose, messages)
        try:
            async with bound:
                if kept is not None:
                    result = kept
                else:
                    result = await self._complete(
                        purpose, messages, params, response_schema, attempt
                    )
        except TimeoutError:
            if not bound.expired():
                raise
            log.warning("model call failed purpose=%s reason=%s", purpose_label(purpose), reason)
            # #1104: a call the turn's deadline cut short is the deadline's (504), not the
            # provider's; one its own timeout cut short stays 503 ``timeout``.
            error = (
                TurnDeadlineExceeded.of(purpose, budget)
                if reason == "deadline" and budget is not None
                else ModelUnavailable(purpose, reason)
            )
            self._record_failure(purpose, model, attempt, started, error, stage)
            if isinstance(error, TurnDeadlineExceeded):
                error.observed()  # the cut-short attempt is in ``model_calls`` too
            raise error from None
        except asyncio.CancelledError as exc:
            self._record_failure(purpose, model, attempt, started, exc, stage)
            raise
        except Exception as exc:
            mapped = map_provider_error(purpose, exc)
            if mapped is None:
                raise
            if _attempted(mapped):
                probe = format_probe and isinstance(mapped, ResponseFormatRejected)
                self._record_failure(purpose, model, attempt, started, mapped, stage, probe=probe)
            elif budget is not None:
                # Nothing was sent, so nothing is recorded or charged. (A rejected
                # ``response_format`` probe was sent: it is recorded here, and
                # ``structured_call`` refunds it, #759.)
                budget.refund(claim)
            # ``from None``: the provider's message can echo the prompt (invariant 3).
            raise mapped from None
        result = _without_nul(purpose, result)
        if held is not None and kept is None:
            held.keep(purpose, messages, result)
        outcome: Outcome = "ok" if usable is None or usable(result) else "invalid_output"
        record(
            ModelCall(
                purpose=purpose,
                model=model or result.model,
                attempt=attempt,
                outcome=outcome,
                latency_ms=_elapsed_ms(started),
                tokens_in=result.tokens_in or 0,
                tokens_out=result.tokens_out or 0,
                cost=result.cost,
                request_id=result.request_id,
                finish_reason=result.finish_reason,
                stage=stage,
            ),
            reasoning_tokens=result.reasoning_tokens,
        )
        version = result.reported_version or await self._listed_version(
            purpose, model or result.model
        )
        if version:
            await reported_version.observe(self._db, model or result.model, version)
        return result

    async def _complete(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[BaseModel] | None,
        attempt: int,
    ) -> ModelResult:
        """The adapter's answer; under an eval run's call trace (#737, ``call_trace``) the HTTP
        requests it made are handed to the trace's sink, whether it answered or raised. Under a
        case's prompt recorder (#540, ``call_trace.CALL_PROMPTS``) the messages are kept too."""
        prompts = CALL_PROMPTS.get()
        if prompts is not None:
            prompts.append((purpose, tuple(messages)))
        sink = CALL_TRACE.get()
        if sink is None:
            return await self.adapter.complete(purpose, messages, params, response_schema)
        opened: list[Exchange] = []
        token = EXCHANGES.set(opened)
        started = time.perf_counter()
        try:
            result = await self.adapter.complete(purpose, messages, params, response_schema)
        except BaseException as exc:
            _trace(sink, purpose, attempt, response_schema, started, opened, exc)
            raise
        finally:
            EXCHANGES.reset(token)
        _trace(sink, purpose, attempt, response_schema, started, opened, None)
        return result

    async def stream_mode(self, purpose: str) -> StreamOutcome:
        """How a ``send_stream`` for ``purpose`` would come now (#1171): ``unsupported`` when
        the adapter cannot stream, ``fallback`` when its endpoint and model refused ``stream``
        at this ``config_revision`` (``StreamMemo``), else ``used``."""
        if not isinstance(self.adapter, StreamingAdapter):
            return "unsupported"
        base_url, model, revision = await self.endpoint(purpose)
        if not self.streaming.supported((base_url, model), revision):
            return "fallback"
        return "used"

    async def send_stream(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams | None,
        response_schema: type[BaseModel] | None,
        *,
        budget: TurnBudget | None = None,
        attempt: int = 1,
        usable: Callable[[ModelResult], bool] | None = None,
        format_probe: bool = False,
    ) -> AsyncGenerator[str | StreamedCall]:
        """``send`` as a stream (#1171; the module docstring): the answer's text chunks, then a
        ``StreamedCall``. The arguments, the checks before the call, the budget debit, the
        recording and the errors are ``send``'s; ``TurnDeadlineExceeded`` or
        ``ModelUnavailable`` (``timeout``) may come between chunks. Close it with
        ``contextlib.aclosing`` when stopping early: that records the call as ``cancelled``."""
        await self.check_purpose(purpose)
        messages, params = _in_scope(messages, params or ModelParams())
        first = attempt == 1
        if budget is not None:
            if budget.expired():
                raise TurnDeadlineExceeded.of(purpose, budget)
            if not budget.affordable(purpose, first=first):
                raise BudgetExhausted(purpose, budget.used, budget.max_calls)
        limit, reason = await self._timeout(purpose, params), "timeout"
        stage = None if budget is None else budget.kind_of(purpose)
        claim: Claim | None = None
        if budget is not None:
            limit, reason = budget.clamp(limit)
            claim = budget.debit(claim=first, purpose=purpose)
        model = await self._model_name(purpose)
        mode = await self.stream_mode(purpose)
        call_started()
        started = time.perf_counter()
        deadline = asyncio.get_running_loop().time() + limit
        held = HELD_CALLS.get()
        kept = None if held is None else held.take(purpose, messages)
        source: AsyncGenerator[StreamItem]
        if kept is not None:
            source, mode = _replayed(kept), "used"
        elif mode == "used":
            source = self._streamed(purpose, messages, params, response_schema, attempt)
        else:
            source = self._whole(purpose, messages, params, response_schema, attempt)
        usage: StreamUsage | None = None
        chunked = False  # a chunk has come from the source
        result: ModelResult | None = None
        bound = asyncio.timeout_at(deadline)
        try:
            while result is None:
                bound = asyncio.timeout_at(deadline)
                try:
                    async with bound:
                        item = await anext(source)
                except openai.BadRequestError as exc:
                    if mode != "used" or kept is not None or chunked or not rejects_stream(exc):
                        raise
                    # The endpoint does not stream: the refusal decided nothing. It is recorded
                    # as a probe, and the same debit pays for the call sent whole (#1171).
                    self._record_failure(
                        purpose,
                        model,
                        attempt,
                        started,
                        ModelUnavailable(purpose, "http_error", provider_status=400),
                        stage,
                        probe=True,
                    )
                    base_url, endpoint_model, revision = await self.endpoint(purpose)
                    self.streaming.reject((base_url, endpoint_model), revision)
                    log.info("model_call_stream_fallback purpose=%s", purpose_label(purpose))
                    await source.aclose()
                    source = self._whole(purpose, messages, params, response_schema, attempt)
                    mode = "fallback"
                    started = time.perf_counter()
                    continue
                if isinstance(item, ModelResult):
                    result = _without_nul(purpose, item)
                elif isinstance(item, StreamUsage):
                    usage = item
                else:
                    chunked = True
                    text = item.replace(NUL, "")
                    if text:
                        yield text
        except TimeoutError:
            await source.aclose()
            if not bound.expired():
                raise
            log.warning("model call failed purpose=%s reason=%s", purpose_label(purpose), reason)
            error = (
                TurnDeadlineExceeded.of(purpose, budget)
                if reason == "deadline" and budget is not None
                else ModelUnavailable(purpose, reason)
            )
            self._record_failure(purpose, model, attempt, started, error, stage, usage=usage)
            if isinstance(error, TurnDeadlineExceeded):
                error.observed()
            raise error from None
        except (asyncio.CancelledError, GeneratorExit) as exc:
            # The consumer stopped early, or the task was cancelled: one record, no refund.
            await source.aclose()
            self._record_failure(purpose, model, attempt, started, exc, stage, usage=usage)
            raise
        except Exception as exc:
            await source.aclose()
            mapped = map_provider_error(purpose, exc)
            if mapped is None:
                raise
            if _attempted(mapped):
                probe = format_probe and isinstance(mapped, ResponseFormatRejected)
                self._record_failure(
                    purpose, model, attempt, started, mapped, stage, probe=probe, usage=usage
                )
            elif budget is not None:
                budget.refund(claim)
            raise mapped from None
        await source.aclose()
        if held is not None and kept is None:
            held.keep(purpose, messages, result)
        outcome: Outcome = "ok" if usable is None or usable(result) else "invalid_output"
        record(
            ModelCall(
                purpose=purpose,
                model=model or result.model,
                attempt=attempt,
                outcome=outcome,
                latency_ms=_elapsed_ms(started),
                tokens_in=result.tokens_in or 0,
                tokens_out=result.tokens_out or 0,
                cost=result.cost,
                request_id=result.request_id,
                finish_reason=result.finish_reason,
                stage=stage,
            ),
            reasoning_tokens=result.reasoning_tokens,
        )
        version = result.reported_version or await self._listed_version(
            purpose, model or result.model
        )
        if version:
            await reported_version.observe(self._db, model or result.model, version)
        count_stream(mode)  # #1177: epistrel_model_stream_total, once per answered call
        if mode != "used" and result.text:
            yield result.text  # a whole call's text, as one chunk
        yield StreamedCall(result, mode)

    async def _whole(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[BaseModel] | None,
        attempt: int,
    ) -> AsyncGenerator[StreamItem]:
        """``send_stream``'s source when the call is sent whole (#1171): ``_complete``'s
        answer. Its text is yielded after the call is recorded, so it is not a chunk here."""
        yield await self._complete(purpose, messages, params, response_schema, attempt)

    async def _streamed(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[BaseModel] | None,
        attempt: int,
    ) -> AsyncGenerator[StreamItem]:
        """The adapter's stream (#1171), as ``_complete`` sends a call: the prompt recorder
        keeps the messages, and an eval trace's sink gets the exchange (with the assembled reply)
        when the stream ends, fails or is closed. ``EXCHANGES`` is set only while the request is
        made (the first item), within one step of this iterator."""
        adapter = self.adapter
        if not isinstance(adapter, StreamingAdapter):  # ``stream_mode`` said it streams
            raise TypeError("the model adapter cannot stream")
        prompts = CALL_PROMPTS.get()
        if prompts is not None:
            prompts.append((purpose, tuple(messages)))
        sink = CALL_TRACE.get()
        inner = adapter.complete_stream(purpose, messages, params, response_schema)
        opened: list[Exchange] = []
        started = time.perf_counter()
        error: BaseException | None = None
        requested = traced = False
        try:
            while True:
                if not requested and sink is not None:
                    token = EXCHANGES.set(opened)
                    try:
                        item = await anext(inner, None)
                    finally:
                        EXCHANGES.reset(token)
                else:
                    item = await anext(inner, None)
                requested = True
                if item is None:
                    return
                if isinstance(item, ModelResult):
                    # The end: the trace gets the finished call before the result goes on.
                    await inner.aclose()
                    if sink is not None:
                        traced = True
                        _trace(sink, purpose, attempt, response_schema, started, opened, None)
                    yield item
                    return
                yield item
        except BaseException as exc:
            error = exc
            raise
        finally:
            await inner.aclose()
            if sink is not None and not traced:
                _trace(sink, purpose, attempt, response_schema, started, opened, error)

    async def _listed_version(self, purpose: str, model: str) -> str | None:
        """#710 (FR-PROF-16): the fallback when a completion reports no ``system_fingerprint``:
        the ``version`` field of the model's entry in its endpoint's ``/models`` list, probed
        at the first such call and then at most once an hour per purpose
        (``reported_version.LISTING_TTL_S``); ``None`` when the adapter lists none or the
        probe fails (the call itself is never affected)."""
        if self._db is None:
            return None
        lister = getattr(self.adapter, "listed_versions", None)
        if lister is None:
            return None
        cached = reported_version.listing(purpose)
        if cached is None:
            try:
                async with asyncio.timeout(PROBE_TIMEOUT_S):
                    listed: dict[str, str] = await lister(purpose)
            except Exception:  # a failed probe only leaves the version unknown
                listed = {}
            cached = reported_version.remember_listing(purpose, listed)
        return cached.get(model)

    async def _model_name(self, purpose: str) -> str:
        """The model a call for ``purpose`` is configured to use (the adapter's name when no
        database is bound)."""
        if self._db is None:
            return self.adapter.name
        return (await self.resolve(purpose)).model or ""

    @staticmethod
    def _record_failure(
        purpose: str,
        model: str,
        attempt: int,
        started: float,
        error: BaseException,
        stage: str | None = None,
        *,
        probe: bool = False,
        usage: StreamUsage | None = None,
    ) -> None:
        """One failed attempt; ``usage``: what a stream reported before it ended (#1171)."""
        record(
            ModelCall(
                purpose=purpose,
                model=model or "unknown",
                attempt=attempt,
                outcome=outcome_of(error),
                latency_ms=_elapsed_ms(started),
                tokens_in=(usage.tokens_in or 0) if usage is not None else 0,
                tokens_out=(usage.tokens_out or 0) if usage is not None else 0,
                stage=stage,
                probe=probe,
            )
        )

    async def complete(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams | None = None,
        response_schema: type[BaseModel] | None = None,
        *,
        budget: TurnBudget | None = None,
    ) -> ModelResult:
        """Send prepared ``messages`` for a delivered ``purpose`` (its declared response schema
        unless one is given). An unstructured answer of only whitespace is ``EmptyCompletion``."""
        declared = get_delivered(purpose)
        schema = response_schema if response_schema is not None else declared.response_schema
        usable = _has_text if schema is None else None
        result = await self.send(purpose, messages, params, schema, budget=budget, usable=usable)
        if schema is None and not result.text.strip():
            raise EmptyCompletion(purpose)
        return result

    def prepare(
        self,
        purpose: str,
        inputs: InputSchema | Mapping[str, Any],
        *,
        variant: str | None = None,
    ) -> tuple[Purpose, InputSchema, list[Message]]:
        """The delivered purpose, ``inputs`` validated as its schema, and the rendered prompt
        (through the purpose's template ``variant`` when one is named, #150)."""
        declared = get_delivered(purpose)
        payload = build_inputs(declared, inputs)
        return declared, payload, render(declared, payload, variant)

    async def call(
        self,
        purpose: str,
        inputs: InputSchema | Mapping[str, Any],
        params: ModelParams | None = None,
        response_schema: type[BaseModel] | None = None,
        *,
        budget: TurnBudget | None = None,
    ) -> ModelResult:
        """Validate ``inputs`` against the purpose's schema, render its template, complete."""
        _, payload, messages = self.prepare(purpose, inputs)
        token = REQUEST_FIELDS.set(payload_fields(payload))
        try:
            return await self.complete(purpose, messages, params, response_schema, budget=budget)
        finally:
            REQUEST_FIELDS.reset(token)

    async def structured_call[T: BaseModel](
        self,
        purpose: str,
        schema: type[T],
        inputs: InputSchema | Mapping[str, Any],
        *,
        params: ModelParams | None = None,
        deterministic_first: DeterministicFirst[T] | None = None,
        budget: TurnBudget,
        variant: str | None = None,
        failures: list[str] | None = None,
        keep_low_confidence: bool = False,
    ) -> T | Uncertain:
        """A validated ``schema`` instance or ``Uncertain`` (see ``structured.structured_call``)."""
        return await structured_call(
            self,
            purpose,
            schema,
            inputs,
            params=params,
            deterministic_first=deterministic_first,
            budget=budget,
            variant=variant,
            failures=failures,
            keep_low_confidence=keep_low_confidence,
        )

    async def probe(self, purpose: str) -> ProbeResult:
        """Protocol compatibility for ``purpose``'s endpoint (``ModelAdapter.probe``), bounded
        by ``PROBE_TIMEOUT_S``; every provider failure leaves as a ``ModelError``."""
        get_delivered(purpose)
        try:
            async with asyncio.timeout(PROBE_TIMEOUT_S):
                return await self.adapter.probe(purpose)
        except TimeoutError:
            raise ModelUnavailable(purpose, "timeout") from None
        except Exception as exc:
            mapped = map_provider_error(purpose, exc)
            if mapped is None:
                raise
            raise mapped from None

    async def configuration(self) -> tuple[int, dict[str, ConfigEntry]]:
        """``config_revision`` and every configurable purpose (``default`` included)."""
        return await model_config.listing(self.db, self.keybox)

    async def aclose(self) -> None:
        await self.adapter.aclose()
        await self.embeddings.aclose()
        await self.images.aclose()


__all__ = [
    "EVAL_SCOPE",
    "NO_ROUTES",
    "REPLAY_CHUNK_CHARS",
    "ROUTES",
    "EvalScope",
    "ModelAccessLayer",
    "StreamMemo",
    "build_inputs",
    "declared_fields",
    "eval_scope",
    "get_delivered",
    "payload_fields",
    "routing",
]
