"""#1171's paid probe: does an OpenAI-compatible endpoint stream a render with ``beats`` first?
Two tiny calls, about $0.007 together on ``claude-haiku-5-5`` (under $0.01).

    uv run python -m tools.probes.stream_probe --i-accept-cost
    uv run python -m tools.probes.stream_probe --dry-run   # prints the requests, sends nothing
    uv run python -m tools.probes.stream_probe --i-accept-cost --only strict   # one call

Defaults: ``https://api.anthropic.com/v1``, model ``claude-haiku-5-5``, the key from
``ANTHROPIC_API_KEY`` (``--api-key-env`` names another variable; the key is never printed).

Each call goes through the engine's own ``OpenAICompatibleAdapter.complete_stream``, so the body
is what a streamed call sends: ``stream: true``, ``stream_options.include_usage`` and, on
api.anthropic.com, ``thinking: {"type": "disabled"}``. The prompt is synthetic. The cases:

- ``strict``: a small render-shaped schema with a strict wire form (``beats`` first, each beat
  ``{kind, text}``), sent as ``response_format.json_schema`` with ``strict: true`` on
  api.anthropic.com: the #1171 acceptance criterion (a strict ``json_schema`` reply streams
  with ``beats`` first).
- ``render``: the render's real response schema (``render_schema``: two cast members, at most
  four beats) in the mode the engine sends it to this endpoint. On api.anthropic.com that is
  parse-validate-retry, because the render schema has no strict wire form
  (``PropositionSketch.qualifiers`` is a free-form map; ADR-213's note under ADR-226): no
  ``response_format``, the schema in the system message (``structured.with_schema``). It shows
  whether that reply also streams with ``beats`` first, or comes fenced (#1172, #1174).

One JSON report per case (no reply text unless ``--show-text``):

- ``mode`` (``json_schema`` or ``parse_validate_retry``) and ``strict``;
- ``streamed`` (more than one content chunk), ``chunks``, ``ttft_ms`` (first content chunk),
  ``total_ms``;
- ``fenced`` (the reply opens with a code fence); ``beats_first`` (its first key is ``beats``,
  after any fence); ``first_beat_closed_ms`` and ``first_beat_closed_chunk``: when the first
  element of ``beats`` closed (a string-aware scan of the text so far);
- ``valid`` (it validates against the schema, after any fence), ``beats`` and ``kinds``;
- ``finish_reason``, ``tokens_in``, ``tokens_out`` and ``estimated_cost_usd`` at
  ``--input-price`` / ``--output-price`` USD per million tokens (defaults 1.00 and 5.00: check
  them against the provider's current prices).

Exit 0 when every case run streamed with ``beats`` first and validated, 1 otherwise, 2 when
refused (no ``--i-accept-cost``, or no key). Record the reports on #1158.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Sequence
from typing import Any, Literal

from cryptography.fernet import Fernet
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from epistrel.orchestrator.models.adapter import Message, ModelParams, ModelResult, StreamUsage
from epistrel.orchestrator.models.config import EffectiveConfig, KeyBox
from epistrel.orchestrator.models.openai_compatible import (
    OpenAICompatibleAdapter,
    reasoning_extras,
    request_body,
    streamed_body,
)
from epistrel.orchestrator.models.provider_schema import is_anthropic, json_schema_mode
from epistrel.orchestrator.models.structured import unfence, with_schema
from epistrel.orchestrator.structured.render import render_schema

DEFAULT_BASE_URL = "https://api.anthropic.com/v1"
DEFAULT_MODEL = "claude-haiku-5-5"
CASES = ("strict", "render")
CAST = {"c1": "Maren Holt", "c2": "Wren Asher"}
MESSAGES = (
    Message(
        role="system",
        content=(
            "You are Maren Holt, who keeps the ferry on a quiet canal, speaking with Wren Asher. "
            "Reply as Maren in two or three short beats: a gesture, then a line of speech."
        ),
    ),
    Message(role="user", content="Wren Asher: Is the ferry late tonight?"),
)


class ProbeBeat(BaseModel):
    """One beat of the ``strict`` case's render-shaped reply."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["say", "do", "think"]
    text: str = Field(min_length=1)


class ProbeRender(BaseModel):
    """The ``strict`` case's schema: ``beats`` first, as the render's is."""

    model_config = ConfigDict(extra="forbid")

    beats: list[ProbeBeat] = Field(min_length=1, max_length=4)
    introduces: list[str]


def first_beat_closed(text: str) -> bool:
    """Whether ``text`` (a reply so far) holds the whole first element of a ``beats`` array: a
    string-aware scan of braces and brackets after the ``"beats"`` key."""
    key = text.find('"beats"')
    if key < 0:
        return False
    depth = 0
    in_string = escaped = started = False
    for ch in text[key + len('"beats"') :]:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            if depth == 2 and ch == "{":
                started = True
        elif ch in "]}":
            depth -= 1
            if started and depth == 1:
                return True
    return False


def _schema(case: str) -> type[BaseModel]:
    if case == "strict":
        return ProbeRender
    return render_schema(
        actor_id="c1", player_id=None, cast_ids=list(CAST), cast_names=CAST, max_beats=4
    )


def _request(case: str, base_url: str) -> tuple[Sequence[Message], type[BaseModel] | None]:
    """The messages and the response schema the case sends (``None``: parse-validate-retry,
    the schema in the system message, as ``structured_messages`` sends it)."""
    schema = _schema(case)
    if json_schema_mode(base_url, schema):
        return MESSAGES, schema
    return with_schema(MESSAGES, schema), None


def _params(args: argparse.Namespace) -> ModelParams:
    return ModelParams(max_tokens=args.max_tokens, timeout=60.0, temperature=0.7)


async def probe(args: argparse.Namespace, case: str, api_key: str) -> dict[str, Any]:
    schema = _schema(case)
    messages, response_schema = _request(case, args.base_url)
    keybox = KeyBox(SecretStr(Fernet.generate_key().decode()))
    config = EffectiveConfig(
        purpose="generation",
        base_url=args.base_url,
        model=args.model,
        api_key_ciphertext=keybox.encrypt(api_key),
        params=ModelParams(),
        revision=1,
    )

    async def resolve(_: str) -> EffectiveConfig:
        return config

    adapter = OpenAICompatibleAdapter(resolve, keybox)
    parts: list[str] = []
    stamps: list[float] = []
    closed_at: tuple[float, int] | None = None
    result: ModelResult | None = None
    started = time.perf_counter()
    try:
        async for item in adapter.complete_stream(
            "generation", messages, _params(args), response_schema
        ):
            now = (time.perf_counter() - started) * 1000
            if isinstance(item, ModelResult):
                result = item
            elif isinstance(item, StreamUsage):
                continue
            else:
                parts.append(item)
                stamps.append(now)
                if closed_at is None and first_beat_closed("".join(parts)):
                    closed_at = (now, len(parts))
    finally:
        await adapter.aclose()
    total_ms = (time.perf_counter() - started) * 1000
    if result is None:
        raise RuntimeError("the stream ended without a result")
    text = "".join(parts)
    body = unfence(text).strip()
    report: dict[str, Any] = {
        "case": case,
        "base_url": args.base_url,
        "model": result.model,
        "mode": "json_schema" if response_schema is not None else "parse_validate_retry",
        "strict": response_schema is not None and is_anthropic(args.base_url),
        "streamed": len(parts) > 1,
        "chunks": len(parts),
        "ttft_ms": round(stamps[0]) if stamps else None,
        "first_beat_closed_ms": round(closed_at[0]) if closed_at else None,
        "first_beat_closed_chunk": closed_at[1] if closed_at else None,
        "total_ms": round(total_ms),
        "fenced": text.lstrip().startswith("```"),
        "finish_reason": result.finish_reason,
        "tokens_in": result.tokens_in,
        "tokens_out": result.tokens_out,
        "estimated_cost_usd": round(
            (result.tokens_in or 0) * args.input_price / 1e6
            + (result.tokens_out or 0) * args.output_price / 1e6,
            5,
        ),
        "assembled_equals_result": text == result.text,
    }
    try:
        document = json.loads(body)
        report["beats_first"] = isinstance(document, dict) and next(iter(document), None) == "beats"
    except ValueError:
        report["beats_first"] = False
    try:
        found = schema.model_validate_json(body, strict=True)
        beats = getattr(found, "beats", [])
        report["valid"] = True
        report["beats"] = len(beats)
        report["kinds"] = [beat.kind for beat in beats]
    except ValidationError as exc:
        report["valid"] = False
        report["errors"] = [".".join(map(str, e["loc"])) for e in exc.errors()][:5]
    if args.show_text:
        report["text"] = text
    return report


def dry_run(args: argparse.Namespace, cases: Sequence[str]) -> list[dict[str, Any]]:
    out = []
    for case in cases:
        messages, response_schema = _request(case, args.base_url)
        body = streamed_body(
            request_body(
                args.model,
                messages,
                _params(args),
                response_schema,
                strict=is_anthropic(args.base_url),
                extras=reasoning_extras(args.base_url, None),
            )
        )
        out.append({"case": case, "json_schema_mode": response_schema is not None, "body": body})
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--api-key-env", default="ANTHROPIC_API_KEY")
    parser.add_argument("--only", choices=CASES)
    parser.add_argument("--max-tokens", type=int, default=400)
    parser.add_argument("--input-price", type=float, default=1.0, help="USD per million")
    parser.add_argument("--output-price", type=float, default=5.0, help="USD per million")
    parser.add_argument("--show-text", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--i-accept-cost", action="store_true")
    args = parser.parse_args(argv)
    cases = (args.only,) if args.only else CASES
    if args.dry_run:
        print(json.dumps(dry_run(args, cases), indent=1))
        return 0
    if not args.i_accept_cost:
        print("refused: this spends real money (two calls, < $0.01); pass --i-accept-cost")
        return 2
    api_key = os.environ.get(args.api_key_env, "")
    if not api_key:
        print("refused: the API key variable named by --api-key-env is not set")
        return 2
    reports = [asyncio.run(probe(args, case, api_key)) for case in cases]
    print(json.dumps(reports, indent=1))
    ok = all(r["streamed"] and r["beats_first"] and r["valid"] for r in reports)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
