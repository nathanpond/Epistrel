"""The ``openai`` SDK adapter: any OpenAI-compatible endpoint, per purpose
(FR-MODEL-1,8; NFR-PORT-1; ADR-150).

Each call resolves its purpose's effective configuration, then sends one Chat Completions
request (``stream=False``) to that purpose's ``base_url`` — a hosted provider, an enterprise
gateway, or LM Studio at ``http://host.docker.internal:1234/v1``. The SDK's own retries are off
(``max_retries=0``): the turn budget owns every attempt. The timeout comes from the effective
params (default 60 s) and is a total deadline for each HTTP request (#1120): the SDK's own
``timeout`` is httpx's per-phase timeout, which a server trickling bytes (OpenRouter's keep-alive
padding) never trips, so each request also runs under ``asyncio.timeout`` and its expiry raises
the SDK's ``APITimeoutError``. One ``AsyncOpenAI`` client exists per distinct
``(base_url, api_key)`` at the current ``config_revision``; when the revision moves, the next
call builds new clients and each old one is closed as soon as its in-flight calls finish
(FR-MODEL-4).

``max_tokens`` is sent as ``max_completion_tokens``; an endpoint that answers that with a 400
is retried once with the legacy ``max_tokens`` and remembered (a 400 about ``response_format``
is the structured caller's, #53). A model that answers a 400 naming ``temperature`` or
``top_p`` is retried once without both and remembered per endpoint and model (#235: Claude 4.7
and later accept only their default sampling; the model's default then applies). A client for
``api.anthropic.com`` also sends ``anthropic-version``: that endpoint's ``GET /models`` is the
native Anthropic API, which answers a request without it with a 400 (#235). A structured call
to ``api.anthropic.com`` sends ``json_schema.strict: true`` with the schema's strict wire form,
as that endpoint refuses any other (#761, ``provider_schema``); every other endpoint's request is
unchanged. Every chat call to ``api.anthropic.com`` (probe, capability and judge calls included)
also sends ``thinking: {"type": "disabled"}`` (#735, ADR-201): the model's hidden reasoning
counted against ``max_tokens`` and ended short structured renders before their JSON closed. A
400 naming ``thinking`` is retried once without it and remembered per endpoint and model until
the ``config_revision`` moves; the trace keeps both requests (#737). #1120 (ADR-224) generalises
that extra into the purpose's ``reasoning`` param (``reasoning_extras``): ``null`` keeps every
endpoint's request exactly as before, and ``off`` or a level is mapped for api.anthropic.com,
openrouter.ai and api.deepseek.com; any other endpoint is sent nothing for it. A 400 naming the
extra that was sent (``thinking`` or ``reasoning``) takes the same fallback. A reply's
``usage.completion_tokens_details.reasoning_tokens`` is kept as ``reasoning_tokens``. SDK
exceptions escape as themselves; the Model Access Layer maps them
(``errors.map_provider_error``), and a 200 that is not a chat completion raises
``ProviderGarbage``.

**Streaming** (#1171, #1158): ``complete_stream`` sends the same request with ``stream: true``
and ``stream_options: {"include_usage": true}`` (``streamed_body``), and yields each content
delta as the SDK parses it from the SSE ``data:`` lines (``[DONE]`` ends it), then the assembled
``ModelResult``, the final usage chunk's counts included. The 400 fallbacks above apply as for
``complete`` (they come before any chunk), except that a 400 naming ``stream`` escapes at once
(``rejects_stream``): the Model Access Layer remembers it per endpoint and model and sends the
call whole. The timeout is the same total deadline, over the request and every chunk. Closing
the iterator early closes the HTTP stream. Under an eval trace the exchange keeps the assembled
reply, as a whole call's does.

Logs carry the purpose, model, latency and the key's fingerprint only — never prompt or reply
text, and never a chunk (invariant 3).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast

import httpx2
import openai
from openai import AsyncStream
from openai.types.chat import ChatCompletion, ChatCompletionChunk
from pydantic import BaseModel

from epistrel.orchestrator.models import call_trace
from epistrel.orchestrator.models.adapter import (
    DEFAULT_TIMEOUT_S,
    PROBE_MESSAGES,
    PROBE_TIMEOUT_S,
    Message,
    ModelParams,
    ModelResult,
    ModelUnavailable,
    ProbeResult,
    Reasoning,
    StreamItem,
    StreamUsage,
)
from epistrel.orchestrator.models.config import EffectiveConfig, KeyBox, key_fingerprint
from epistrel.orchestrator.models.errors import ProviderGarbage
from epistrel.orchestrator.models.metrics import purpose_label
from epistrel.orchestrator.models.provider_schema import (
    DEEPSEEK_HOST,
    OPENROUTER_HOST,
    is_anthropic,
    reasoning_endpoint,
    reasoning_unmapped,
    rejects_grammar_size,
    strict_wire_schema,
)

log = logging.getLogger(__name__)

type ConfigResolver = Callable[[str], Awaitable[EffectiveConfig]]


def request_body(
    model: str,
    messages: Sequence[Message],
    params: ModelParams,
    response_schema: type[BaseModel] | None,
    *,
    legacy_max_tokens: bool = False,
    sampling: bool = True,
    strict: bool = False,
    thinking: bool = False,
    extras: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The Chat Completions arguments (everything but the timeout); without ``sampling``, no
    ``temperature`` or ``top_p``. With a ``response_schema``, ``response_format`` is
    ``{"type": "json_schema", "json_schema": {"name", "schema"}}``; with ``strict`` (an
    api.anthropic.com endpoint, #761) it also carries ``"strict": true`` and the schema is its
    strict wire form (``provider_schema.strict_wire_schema``). A schema with no wire form is sent
    as without ``strict``; ``structured_call`` never asks for one (``json_schema_mode``). A
    message with image parts is sent as a content array of ``text`` and ``image_url`` parts
    (#258). With ``thinking`` (an api.anthropic.com endpoint, #735) the body carries
    ``THINKING_DISABLED`` as ``thinking``; ``_send`` passes it through the SDK's ``extra_body``.
    ``extras`` (#1120, ``reasoning_extras``) are added at the same place, after ``stream``."""
    body: dict[str, Any] = {
        "model": model,
        # A multimodal message's parts go as OpenAI's content array (#258).
        "messages": [m.wire() for m in messages],
        "stream": False,
    }
    if thinking:
        body["thinking"] = dict(THINKING_DISABLED)
    for key, value in (extras or {}).items():
        body[key] = json.loads(json.dumps(value))  # a copy the caller cannot mutate
    if sampling and params.temperature is not None:
        body["temperature"] = params.temperature
    if sampling and params.top_p is not None:
        body["top_p"] = params.top_p
    if params.stop is not None:
        body["stop"] = list(params.stop)
    if params.seed is not None:
        body["seed"] = params.seed
    if params.max_tokens is not None:
        body["max_tokens" if legacy_max_tokens else "max_completion_tokens"] = params.max_tokens
    if response_schema is not None:
        schema = response_schema.model_json_schema()
        wire = strict_wire_schema(schema) if strict else None
        json_schema: dict[str, Any] = {"name": response_schema.__name__}
        if wire is not None:
            json_schema["strict"] = True
        json_schema["schema"] = schema if wire is None else wire
        body["response_format"] = {"type": "json_schema", "json_schema": json_schema}
    return body


STREAM_OPTIONS: dict[str, bool] = {"include_usage": True}
"""A streamed request's ``stream_options`` (#1171): the last chunk carries the call's usage."""


def streamed_body(body: Mapping[str, Any]) -> dict[str, Any]:
    """``request_body``'s ``body`` as a streamed request (#1171): ``stream: true`` and
    ``stream_options`` (``STREAM_OPTIONS``); every other key as it is."""
    out = dict(body)
    out["stream"] = True
    out["stream_options"] = dict(STREAM_OPTIONS)
    return out


THINKING_DISABLED: dict[str, str] = {"type": "disabled"}
"""The ``thinking`` body extra every chat call to api.anthropic.com carries (#735, ADR-201)."""

ANTHROPIC_VERSION = "2023-06-01"
"""The ``anthropic-version`` header Anthropic's ``GET /v1/models`` requires."""


def provider_headers(base_url: str) -> dict[str, str]:
    """Extra headers a provider needs beyond the OpenAI protocol: ``anthropic-version`` for
    ``api.anthropic.com`` (#235); none for any other endpoint."""
    if is_anthropic(base_url):
        return {"anthropic-version": ANTHROPIC_VERSION}
    return {}


def sends_thinking(base_url: str) -> bool:
    """Whether a chat call to ``base_url`` carries ``THINKING_DISABLED`` (api.anthropic.com
    only, #735)."""
    return is_anthropic(base_url)


EXTRA_BODY_KEYS = ("thinking", "reasoning")
"""Body keys the SDK does not name; ``sdk_args`` sends them through ``extra_body``."""


def reasoning_extras(base_url: str, reasoning: Reasoning | None) -> dict[str, Any]:
    """The body keys a chat call to ``base_url`` carries for ``reasoning`` (#1120, ADR-224).

    ``None`` keeps each endpoint's request as it was before the param existed: api.anthropic.com
    ``thinking: {"type": "disabled"}`` (#735), every other endpoint nothing. ``off`` sends
    api.anthropic.com's and api.deepseek.com's ``thinking: {"type": "disabled"}`` and
    openrouter.ai's ``reasoning: {"enabled": false}``. A level sends openrouter.ai's
    ``reasoning: {"effort": <level>}``; api.anthropic.com and api.deepseek.com take no depth
    over this protocol, so a level sends nothing there and the model reasons at its own default.
    An endpoint with no mapping is sent nothing (``reasoning_unmapped`` warns about it)."""
    endpoint = reasoning_endpoint(base_url)
    if endpoint == "anthropic":
        return {"thinking": dict(THINKING_DISABLED)} if reasoning in (None, "off") else {}
    if reasoning is None or endpoint is None:
        return {}
    if endpoint == "openrouter":
        if reasoning == "off":
            return {"reasoning": {"enabled": False}}
        return {"reasoning": {"effort": reasoning}}
    return {"thinking": dict(THINKING_DISABLED)} if reasoning == "off" else {}


def rejects_extra(exc: openai.BadRequestError, keys: Sequence[str]) -> bool:
    """Whether a 400 names one of ``keys`` (the reasoning extras sent; case-insensitive, in its
    message or JSON body)."""
    try:
        body = json.dumps(exc.body) if exc.body is not None else ""
    except TypeError, ValueError:
        body = ""
    text = f"{exc.message} {body}".casefold()
    return any(key.casefold() in text for key in keys)


def reasoning_tokens(usage: object) -> int | None:
    """``usage.completion_tokens_details.reasoning_tokens`` when the provider reports a count
    (#1120), else ``None``."""
    details = getattr(usage, "completion_tokens_details", None)
    count = getattr(details, "reasoning_tokens", None)
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return None
    return count


def rejects_thinking(exc: openai.BadRequestError) -> bool:
    """Whether a 400 names ``thinking`` (case-insensitive, in its message or JSON body)."""
    try:
        body = json.dumps(exc.body) if exc.body is not None else ""
    except TypeError, ValueError:
        body = ""
    return "thinking" in f"{exc.message} {body}".casefold()


_STREAM_WORD = re.compile(r"\bstream(?:ing|_options)?\b", re.IGNORECASE)


def rejects_stream(exc: openai.BadRequestError) -> bool:
    """Whether a 400 names ``stream``, ``streaming`` or ``stream_options`` as a word, in its
    message or JSON body (#1171): an endpoint that does not stream. ``upstream`` is no match."""
    try:
        body = json.dumps(exc.body) if exc.body is not None else ""
    except TypeError, ValueError:
        body = ""
    return _STREAM_WORD.search(f"{exc.message} {body}") is not None


def rejects_sampling(exc: openai.BadRequestError) -> bool:
    """Whether a 400 names ``temperature`` or ``top_p`` (a model that takes only its default
    sampling)."""
    try:
        body = json.dumps(exc.body) if exc.body is not None else ""
    except TypeError, ValueError:
        body = ""
    text = f"{exc.message} {body}"
    return "temperature" in text or "top_p" in text


def versions_of(models: Sequence[Any]) -> dict[str, str]:
    """#710: each listed model's ``version`` field (an extra field of the SDK's ``Model``),
    when it carries a non-empty one; at most 200 characters."""
    found: dict[str, str] = {}
    for model in models:
        version = (getattr(model, "model_extra", None) or {}).get("version")
        if isinstance(version, str | int | float) and str(version).strip():
            found[str(model.id)] = str(version).strip()[:200]
    return found


def reported_cost(usage: object) -> float | None:
    """``usage.cost`` when the endpoint reports one (some gateways do; the SDK keeps it as an
    extra field), else ``None``: cost is never estimated (FR-MODEL-12)."""
    extra = getattr(usage, "model_extra", None) or {}
    cost = extra.get("cost")
    if isinstance(cost, bool) or not isinstance(cost, int | float) or cost < 0:
        return None
    return float(cost)


def traced_response(completion: object) -> dict[str, Any]:
    """What an eval run's call trace keeps of a response (#737, ``call_trace``): the text, the
    finish reason, the refusal, token use with the provider's breakdown when it sends one
    (``completion_tokens_details``: reasoning tokens, #735), the request id and the reported
    version. Anything the SDK could not parse as a chat completion is kept as its type only."""
    if not isinstance(completion, ChatCompletion):
        return {"unparsed": type(completion).__name__}
    choice = completion.choices[0] if completion.choices else None
    message = getattr(choice, "message", None)
    usage = completion.usage
    details = getattr(usage, "completion_tokens_details", None) if usage is not None else None
    text = (message.content if message is not None else None) or ""
    return {
        "text": text,
        "text_len": len(text),
        "finish_reason": choice.finish_reason if choice is not None else None,
        "refusal": message.refusal if message is not None else None,
        "tokens_in": usage.prompt_tokens if usage is not None else None,
        "tokens_out": usage.completion_tokens if usage is not None else None,
        "completion_tokens_details": details.model_dump(exclude_none=True)
        if details is not None
        else None,
        "request_id": completion.id or None,
        "reported_version": getattr(completion, "system_fingerprint", None) or None,
        "model": completion.model,
    }


@dataclass(eq=False)
class _Client:
    """One SDK client and the number of calls currently using it."""

    sdk: openai.AsyncOpenAI
    in_flight: int = 0
    retired: bool = False


class OpenAICompatibleAdapter:
    """Chat Completions over the ``openai`` SDK, configured per purpose from ``model_config``."""

    name = "openai"

    def __init__(self, resolve: ConfigResolver, keybox: KeyBox) -> None:
        self._resolve = resolve
        self._keybox = keybox
        self._clients: dict[tuple[str, str], _Client] = {}
        self._revision: int | None = None
        self._legacy_max_tokens: set[str] = set()
        self._default_sampling: set[tuple[str, str]] = set()
        """``(base_url, model)`` pairs that refused ``temperature``/``top_p``."""
        self._no_thinking: set[tuple[str, str]] = set()
        """``(base_url, model)`` pairs that refused ``thinking`` (#735), until the revision
        moves."""
        self.closed_clients = 0
        """How many superseded clients have been closed (observable by tests)."""

    async def _acquire(self, config: EffectiveConfig, base_url: str, api_key: str) -> _Client:
        if config.revision != self._revision:
            # A configuration write: the next calls use new clients. A superseded client is
            # closed now if idle, else by the last of its in-flight calls (``_release``).
            superseded, self._clients = list(self._clients.values()), {}
            self._revision = config.revision
            self._no_thinking.clear()
            for old in superseded:
                old.retired = True
                if old.in_flight == 0:
                    await self._close(old)
        key = (base_url, key_fingerprint(api_key))
        client = self._clients.get(key)
        if client is None:
            sdk = openai.AsyncOpenAI(
                base_url=base_url,
                api_key=api_key,
                max_retries=0,
                default_headers=provider_headers(base_url),
            )
            client = self._clients[key] = _Client(sdk)
        client.in_flight += 1
        return client

    async def _release(self, client: _Client) -> None:
        client.in_flight -= 1
        if client.retired and client.in_flight == 0:
            await self._close(client)

    async def _close(self, client: _Client) -> None:
        await client.sdk.close()
        self.closed_clients += 1

    async def complete(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[BaseModel] | None = None,
    ) -> ModelResult:
        config = await self._resolve(purpose)
        if config.base_url is None or config.model is None:
            raise ModelUnavailable(purpose, "not_configured")
        if config.api_key_ciphertext is None:
            raise ModelUnavailable(purpose, "no_api_key")
        api_key = self._keybox.decrypt(config.api_key_ciphertext, purpose=purpose)
        secret = api_key.get_secret_value()
        client = await self._acquire(config, config.base_url, secret)
        try:
            return await self._send(
                client.sdk,
                config,
                messages,
                params,
                response_schema,
                secret,
                config.base_url,
                config.model,
            )
        finally:
            await self._release(client)

    async def _request(
        self,
        client: openai.AsyncOpenAI,
        config: EffectiveConfig,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[BaseModel] | None,
        base_url: str,
        model: str,
        *,
        stream: bool = False,
    ) -> tuple[Any, call_trace.Exchange | None, float, float]:
        """Send one request, retrying once per 400 the module docstring names; answers the SDK's
        answer (a ``ChatCompletion``, or with ``stream`` an ``AsyncStream`` of chunks), its
        trace exchange, when it was sent (``perf_counter``) and its total deadline (loop
        time). With ``stream``, a 400 naming ``stream`` escapes at once (#1171)."""
        purpose = config.purpose
        effective = config.params.merged(params)
        timeout = effective.timeout or DEFAULT_TIMEOUT_S
        legacy = base_url in self._legacy_max_tokens
        sampling = (base_url, model) not in self._default_sampling
        extras = (
            reasoning_extras(base_url, effective.reasoning)
            if (base_url, model) not in self._no_thinking
            else {}
        )
        while True:
            body = request_body(
                model,
                messages,
                effective,
                response_schema,
                legacy_max_tokens=legacy,
                sampling=sampling,
                strict=is_anthropic(base_url),
                extras=extras,
            )
            if stream:
                body = streamed_body(body)
            traced = call_trace.exchange(body)
            sent_at = time.perf_counter()
            deadline = asyncio.get_running_loop().time() + timeout
            try:
                answer = await _until(
                    client.chat.completions.create(**sdk_args(body), timeout=timeout),
                    deadline,
                    base_url,
                )
                return answer, traced, sent_at, deadline
            except BaseException as exc:
                if traced is not None:
                    traced.latency_ms = round((time.perf_counter() - sent_at) * 1000)
                    traced.error = call_trace.error_of(exc)
                if not isinstance(exc, openai.BadRequestError):
                    raise
                if rejects_grammar_size(exc.message):
                    raise  # #1009: the schema, not a body setting; structured_call falls back
                if stream and rejects_stream(exc):
                    raise  # #1171: the Model Access Layer sends the call whole
                if extras and rejects_extra(exc, tuple(extras)):
                    self._no_thinking.add((base_url, model))
                    extras = {}
                    log.info(
                        "model_call_thinking_fallback purpose=%s model=%s",
                        purpose_label(purpose),
                        model,
                    )
                    continue
                sent = "temperature" in body or "top_p" in body
                if sampling and sent and rejects_sampling(exc):
                    self._default_sampling.add((base_url, model))
                    sampling = False
                    continue
                if legacy or effective.max_tokens is None or "response_format" in exc.message:
                    raise
                self._legacy_max_tokens.add(base_url)
                legacy = True
                continue

    async def _send(
        self,
        client: openai.AsyncOpenAI,
        config: EffectiveConfig,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[BaseModel] | None,
        secret: str,
        base_url: str,
        model: str,
    ) -> ModelResult:
        purpose = config.purpose
        started = time.perf_counter()
        completion, traced, sent_at, _ = await self._request(
            client, config, messages, params, response_schema, base_url, model
        )
        if traced is not None:
            traced.latency_ms = round((time.perf_counter() - sent_at) * 1000)
            traced.response = traced_response(completion)
        latency_ms = round((time.perf_counter() - started) * 1000)
        # A 200 whose body is not a chat completion (an HTML page, ``{}``, no choices) is
        # garbage, not an empty answer.
        if not isinstance(completion, ChatCompletion) or not completion.choices:
            raise ProviderGarbage(f"{purpose}: the response is not a chat completion")
        choice = completion.choices[0]
        if getattr(choice, "message", None) is None:
            raise ProviderGarbage(f"{purpose}: the response has no message")
        usage = completion.usage
        result = ModelResult(
            text=choice.message.content or "",
            finish_reason=choice.finish_reason,
            refused=bool(choice.message.refusal),
            model=completion.model or model,
            latency_ms=latency_ms,
            tokens_in=usage.prompt_tokens if usage is not None else None,
            tokens_out=usage.completion_tokens if usage is not None else None,
            cost=reported_cost(usage),
            request_id=completion.id or None,
            reported_version=getattr(completion, "system_fingerprint", None) or None,
            reasoning_tokens=reasoning_tokens(usage),
        )
        log.info(
            "model call purpose=%s model=%s latency_ms=%d key=%s",
            purpose_label(purpose),
            result.model,
            latency_ms,
            key_fingerprint(secret),
        )
        return result

    async def complete_stream(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[BaseModel] | None = None,
    ) -> AsyncGenerator[StreamItem]:
        """``complete`` as a stream (#1171, the module docstring): the text deltas, any usage a
        chunk reports before the end, then the assembled ``ModelResult``."""
        config = await self._resolve(purpose)
        if config.base_url is None or config.model is None:
            raise ModelUnavailable(purpose, "not_configured")
        if config.api_key_ciphertext is None:
            raise ModelUnavailable(purpose, "no_api_key")
        base_url, model = config.base_url, config.model
        secret = self._keybox.decrypt(config.api_key_ciphertext, purpose=purpose)
        client = await self._acquire(config, base_url, secret.get_secret_value())
        try:
            started = time.perf_counter()
            answer, traced, sent_at, deadline = await self._request(
                client.sdk, config, messages, params, response_schema, base_url, model, stream=True
            )
            if not isinstance(answer, AsyncStream):
                raise ProviderGarbage(f"{purpose}: the response is not a stream")
            stream = cast(AsyncStream[ChatCompletionChunk], answer)
            assembly = _Assembly(model)
            finished = False
            try:
                while True:
                    try:
                        chunk = await _until(anext(stream), deadline, base_url)
                    except StopAsyncIteration:
                        break
                    delta, usage = assembly.add(purpose, chunk)
                    if delta:
                        yield delta
                    if usage is not None:
                        yield usage
                latency_ms = round((time.perf_counter() - started) * 1000)
                result = assembly.result(purpose, latency_ms)
                finished = True
                if traced is not None:
                    traced.latency_ms = round((time.perf_counter() - sent_at) * 1000)
                    traced.response = assembly.traced()
                log.info(
                    "model call purpose=%s model=%s latency_ms=%d key=%s streamed=true",
                    purpose_label(purpose),
                    result.model,
                    latency_ms,
                    key_fingerprint(secret.get_secret_value()),
                )
                yield result
            except BaseException as exc:
                if traced is not None and not finished:
                    traced.latency_ms = round((time.perf_counter() - sent_at) * 1000)
                    traced.response = assembly.traced()
                    traced.error = (
                        {"type": "cancelled"}
                        if isinstance(exc, GeneratorExit | asyncio.CancelledError)
                        else call_trace.error_of(exc)
                    )
                raise
            finally:
                await stream.close()  # #1171: an early close ends the HTTP stream
        finally:
            await self._release(client)

    async def probe(self, purpose: str) -> ProbeResult:
        """Protocol compatibility for ``purpose``'s endpoint: ``GET /models`` answers with a
        model list, and one minimal chat completion succeeds (NFR-PORT-1). Failures escape as
        the SDK's exceptions, like ``complete``."""
        config = await self._resolve(purpose)
        if config.base_url is None or config.model is None:
            raise ModelUnavailable(purpose, "not_configured")
        if config.api_key_ciphertext is None:
            raise ModelUnavailable(purpose, "no_api_key")
        secret = self._keybox.decrypt(config.api_key_ciphertext, purpose=purpose)
        client = await self._acquire(config, config.base_url, secret.get_secret_value())
        try:
            page = await client.sdk.models.list(timeout=config.params.timeout or PROBE_TIMEOUT_S)
            listed = tuple(sorted(model.id for model in page.data))
        finally:
            await self._release(client)
        result = await self.complete(purpose, PROBE_MESSAGES, ModelParams(max_tokens=16))
        return ProbeResult(models=listed, model=result.model)

    async def listed_versions(self, purpose: str) -> dict[str, str]:
        """#710 (FR-PROF-16): the ``version`` field of each ``GET /models`` entry of
        ``purpose``'s endpoint that carries one (an OpenAI-compatible extension; the OpenAI API
        itself sends none). Failures escape as the SDK's exceptions."""
        config = await self._resolve(purpose)
        if config.base_url is None or config.api_key_ciphertext is None:
            return {}
        secret = self._keybox.decrypt(config.api_key_ciphertext, purpose=purpose)
        client = await self._acquire(config, config.base_url, secret.get_secret_value())
        try:
            page = await client.sdk.models.list(timeout=config.params.timeout or PROBE_TIMEOUT_S)
        finally:
            await self._release(client)
        return versions_of(page.data)

    async def aclose(self) -> None:
        clients, self._clients = list(self._clients.values()), {}
        for client in clients:
            await client.sdk.close()


def sdk_args(body: dict[str, Any]) -> dict[str, Any]:
    """``body`` as ``chat.completions.create`` keyword arguments: a key the SDK does not name
    (``EXTRA_BODY_KEYS``: ``thinking``, ``reasoning``) goes through ``extra_body``, so the wire
    body is ``body`` itself."""
    args = {k: v for k, v in body.items() if k not in EXTRA_BODY_KEYS}
    extra = {k: body[k] for k in EXTRA_BODY_KEYS if k in body}
    if extra:
        args["extra_body"] = extra
    return args


async def _within[T](call: Awaitable[T], seconds: float, base_url: str) -> T:
    """``call`` under a total deadline of ``seconds`` (#1120): the SDK's ``timeout`` is
    httpx's per-read one, which a server that keeps trickling bytes never trips. Expiry raises
    the SDK's ``APITimeoutError``, as its own timeout does."""
    return await _until(call, asyncio.get_running_loop().time() + seconds, base_url)


async def _until[T](call: Awaitable[T], when: float, base_url: str) -> T:
    """``call`` under the total deadline ``when`` (the event loop's clock): ``_within``'s
    bound, which a stream's request and each of its chunks share (#1171)."""
    deadline = asyncio.timeout_at(when)
    try:
        async with deadline:
            return await call
    except TimeoutError:
        if not deadline.expired():
            raise
        request = httpx2.Request("POST", f"{base_url.rstrip('/')}/chat/completions")
        raise openai.APITimeoutError(request=request) from None


@dataclass(eq=False)
class _Assembly:
    """A streamed reply put together from its chunks (#1171): the content deltas, the refusal,
    the finish reason, and the usage the last chunk carries."""

    model: str
    parts: list[str] = field(default_factory=list)
    refusal: list[str] = field(default_factory=list)
    finish_reason: str | None = None
    choices: int = 0
    chunks: int = 0
    seen_model: str | None = None
    request_id: str | None = None
    reported_version: str | None = None
    usage: Any = None

    def add(self, purpose: str, chunk: object) -> tuple[str, StreamUsage | None]:
        """Take one chunk: its content delta (``""`` when none) and the usage it carries."""
        if not isinstance(chunk, ChatCompletionChunk):
            raise ProviderGarbage(f"{purpose}: a stream chunk is not a chat completion chunk")
        self.chunks += 1
        self.seen_model = chunk.model or self.seen_model
        self.request_id = chunk.id or self.request_id
        self.reported_version = getattr(chunk, "system_fingerprint", None) or self.reported_version
        delta = ""
        for choice in chunk.choices:
            if choice.index != 0:
                continue
            self.choices += 1
            if choice.delta.content:
                delta = choice.delta.content
                self.parts.append(delta)
            if choice.delta.refusal:
                self.refusal.append(choice.delta.refusal)
            if choice.finish_reason is not None:
                self.finish_reason = choice.finish_reason
        if chunk.usage is None:
            return delta, None
        self.usage = chunk.usage
        return delta, StreamUsage(chunk.usage.prompt_tokens, chunk.usage.completion_tokens)

    def result(self, purpose: str, latency_ms: int) -> ModelResult:
        """The assembled answer, as ``_send`` builds a whole one's."""
        if not self.choices:
            raise ProviderGarbage(f"{purpose}: the stream carried no completion")
        usage = self.usage
        return ModelResult(
            text="".join(self.parts),
            finish_reason=self.finish_reason,
            refused=bool(self.refusal),
            model=self.seen_model or self.model,
            latency_ms=latency_ms,
            tokens_in=usage.prompt_tokens if usage is not None else None,
            tokens_out=usage.completion_tokens if usage is not None else None,
            cost=reported_cost(usage),
            request_id=self.request_id,
            reported_version=self.reported_version,
            reasoning_tokens=reasoning_tokens(usage),
        )

    def traced(self) -> dict[str, Any]:
        """``traced_response``'s fields for the reply so far, plus ``streamed`` and the number
        of ``chunks`` (an eval run's call trace only, #737)."""
        usage = self.usage
        details = getattr(usage, "completion_tokens_details", None) if usage is not None else None
        text = "".join(self.parts)
        return {
            "text": text,
            "text_len": len(text),
            "finish_reason": self.finish_reason,
            "refusal": "".join(self.refusal) or None,
            "tokens_in": usage.prompt_tokens if usage is not None else None,
            "tokens_out": usage.completion_tokens if usage is not None else None,
            "completion_tokens_details": details.model_dump(exclude_none=True)
            if details is not None
            else None,
            "request_id": self.request_id,
            "reported_version": self.reported_version,
            "model": self.seen_model or self.model,
            "streamed": True,
            "chunks": self.chunks,
        }


__all__ = [
    "DEEPSEEK_HOST",
    "EXTRA_BODY_KEYS",
    "OPENROUTER_HOST",
    "STREAM_OPTIONS",
    "THINKING_DISABLED",
    "OpenAICompatibleAdapter",
    "provider_headers",
    "reasoning_endpoint",
    "reasoning_extras",
    "reasoning_tokens",
    "reasoning_unmapped",
    "rejects_extra",
    "rejects_sampling",
    "rejects_stream",
    "rejects_thinking",
    "reported_cost",
    "request_body",
    "sdk_args",
    "sends_thinking",
    "streamed_body",
    "traced_response",
]
