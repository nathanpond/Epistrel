"""P-12: time to first delivery (docs/04 §11), the M12 part (NFR-PERF-9; #1130).

- ``test_p_12__reporting``: every structured turn reports ``time_to_first_delivery_ms`` in its
  turn report, observes ``epistrel_turn_first_delivery_seconds`` once, and carries the figure on
  its span. A three-primary ``progressive`` turn and the same turn under ``whole`` (where the
  figure is the time to the finished response) both do. Complement (invariant 3): the histogram
  has no labels, and no attribute of any span the turns made carries the player's words or a
  character's line.
- ``test_p_12__benchmark`` (``perf_smoke``): the stub-latency benchmark (#1105's scenario,
  ``tests/perf/stub_latency_support.py``) under the Interactive preset, one and three primaries,
  ``whole`` against ``progressive``. Per scenario it reports the time to first delivery (the
  turn report's), the gaps between speakers (one primary's settle to the next one's), and the
  turn's total wall time, beside the Phase 0 baseline (#1105, the Full preset under ``whole``,
  where the first delivery is the finished turn). The report goes to
  ``build/perf/p_12.{json,md}``. PR CI runs it in the ``scenario-perf`` shard at
  ``STUB_LATENCY_S`` (1.0 s: the model wait, not the runner's CPU, dominates) and
  ``DEFAULT_TURNS``; P-12's own figure is the stub at 1.5 s:

      EPISTREL_TEST_LATENCY_TURNS=8 EPISTREL_TEST_LATENCY_STUB_S=1.5 \\
      EPISTREL_TEST_PERF_HOST=local-mac uv run pytest tests/perf/test_p_12.py -k benchmark -s

  The renders are ``complete`` (``sl.COMPLETE_RENDER``: each ``say`` and ``do`` declares a
  proposition canon holds, as the beat contract asks), so gated extraction reads nothing before
  a speaker settles. The three-primary progressive scenario is played once more with
  ``incomplete`` renders (one ``say`` declaring nothing: gated extraction reads each), recorded
  only. Asserted (relative, never a wall-clock bound off the reference host): every turn
  reports its first delivery; a progressive three-primary turn delivers first before the same
  turn under ``whole`` does and before its own end, with one gap per later speaker; a ``whole``
  turn has no gaps (complement). Host-independent: the model calls the first delivery waited
  on (``serial_before``), at P-12's 1.5 s each, fit under 3.5 s. NFR-PERF-9's 3.5 s p50 on the
  wall clock is asserted only at 1.5 s on the reference host
  (``EPISTREL_TEST_PERF_HOST_CLASS=reference``, ADR-190); elsewhere it is recorded.
- ``test_p_12__haiku`` (``live_model``; paid, never run by CI): ``SEASON_TURNS`` three-primary
  turns under Interactive with ``delivery: progressive`` on the endpoint ``tests/live_support``
  names (``claude-haiku-5-5`` for P-12). It records each turn's time to first delivery, its
  gaps and its total, and reports p50/p90 and the input and output tokens the endpoint counted
  to ``build/perf/p_12_haiku.{json,md}``. A miss of 3.5 s is recorded, not failed (NFR-PERF-9 is
  measured, not CI-gated). It stops before the next turn once the spend passes
  ``EPISTREL_TEST_P12_MAX_USD`` (default ``MAX_USD``). Embeddings stay on the stub. Run:

      set -a; . ./.env; set +a
      EPISTREL_LIVE_BASE_URL=https://api.anthropic.com/v1 EPISTREL_LIVE_MODEL=claude-haiku-5-5 \\
      EPISTREL_LIVE_API_KEY="$EPISTREL_EVALS_API_KEY" \\
          uv run pytest tests/perf/test_p_12.py -m live_model -k haiku -s

- ``test_p_12__haiku_estimate`` (free; PR CI runs it as the harness's plumbing check): the
  same season on the stub at 0 s. It prints the model calls and the estimated tokens and
  dollars of the paid run without calling a model: input tokens are the prompts' characters / 4
  times ``SAFETY``, output tokens ``OUTPUT_TOKENS_PER_CALL`` times ``SAFETY`` per call, priced at
  Haiku 5.5's ``INPUT_USD_PER_M`` and ``OUTPUT_USD_PER_M``. Asserted: the default season's
  estimate is under ``MAX_USD``. ``EPISTREL_TEST_P12_TURNS`` sets both seasons' turns.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

import pytest
from cryptography.fernet import Fernet
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import REGISTRY
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.observability import stages, tracing
from epistrel.orchestrator.models import config as model_config
from epistrel.orchestrator.models.adapter import ModelParams
from epistrel.orchestrator.models.registry import DEFAULT_MODEL_KEY
from epistrel.orchestrator.models.stub import StubAdapter
from epistrel.orchestrator.structured import progressive
from epistrel.testing import perf
from tests import multi_support as ms
from tests.auth_support import auth_settings
from tests.live_support import live_target  # at import: the autouse fixture strips EPISTREL_*
from tests.perf import stub_latency_support as sl
from tests.perf.scale_support import (
    REFERENCE,
    RESULT_DIR,
    host_class,
    host_info,
    record,
    server_info,
)
from tests.respond_support import body, respond, respond_client
from tests.story_support import WRITE
from tests.structured_turn_support import beat, turn_report

TURNS_VAR = "EPISTREL_TEST_LATENCY_TURNS"
STUB_VAR = "EPISTREL_TEST_LATENCY_STUB_S"
SEASON_VAR = "EPISTREL_TEST_P12_TURNS"
MAX_USD_VAR = "EPISTREL_TEST_P12_MAX_USD"
STUB_LATENCY_S = 1.0
"""PR CI's stub latency (round 23: ≥ 1.0 s so the model wait dominates); P-12's own is 1.5."""
P12_STUB_LATENCY_S = 1.5
BOUND_MS = 3500
"""NFR-PERF-9: p50 time to first delivery."""
PROFILE = "interactive"
DELIVERIES = ("whole", "progressive")
FIRST_DELIVERY = "time_to_first_delivery_ms"
HISTOGRAM = "epistrel_turn_first_delivery_seconds"
SPAN_ATTRIBUTE = "epistrel.time_to_first_delivery_ms"
LINES = {
    "Ada": "I was by the fountain all evening.",
    "Brann": "Ask the steward, not me.",
    "Corin": "Someone moved the portrait before midnight.",
}
COMPLETE = "complete"
INCOMPLETE = "incomplete"
RENDERS: dict[str, Callable[[StubAdapter], None]] = {}
"""Filled below ``_lines``: ``complete`` is ``sl.complete_renders``, ``incomplete`` ``_lines``."""
BASELINE_SOURCE = "docs/perf.md, Stub-latency baseline (#1105): Full, whole, stub 1.5 s, 8 turns"
BASELINE_P50_MS = {1: 8540, 3: 17983}
"""Phase 0's wall p50 by primaries: no progressive delivery, so the first delivery is the
finished turn."""

SEASON_TURNS = 10
"""The paid season's measured turns (after one warm-up)."""
MAX_USD = 2.0
SAFETY = 1.8
CHARS_PER_TOKEN = 4
OUTPUT_TOKENS_PER_CALL = 500
"""A structured render or check's answer on a real model, before ``SAFETY`` (the stub's are
shorter than any real one, so they are not counted)."""
INPUT_USD_PER_M = 0.10
OUTPUT_USD_PER_M = 0.50
"""``claude-haiku-5-5``'s prices per million tokens."""


@dataclass
class Season:
    """One scenario's turns: per turn its first delivery, its gaps and its total."""

    delivery: str
    primaries: int
    renders: str = "lines"
    first_ms: list[int] = field(default_factory=list)
    gaps_ms: list[list[float]] = field(default_factory=list)
    total_ms: list[float] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    calls_before_first: list[int] = field(default_factory=list)
    """Per progressive turn (on the stub): the model calls the first speaker waited on before
    its stage committed (``serial_before``)."""

    def summary(self) -> dict[str, Any]:
        gaps = [g for turn in self.gaps_ms for g in turn]
        return {
            "renders": self.renders,
            "delivery": self.delivery,
            "primaries": self.primaries,
            "turns": len(self.first_ms),
            "first_delivery_ms": _percentiles([float(f) for f in self.first_ms]),
            "gap_ms": _percentiles(gaps),
            "gap_by_speaker_ms": [
                round(sum(t[i] for t in self.gaps_ms) / len(self.gaps_ms), 1)
                for i in range(self.primaries - 1)
            ]
            if gaps
            else [],
            "total_ms": _percentiles(self.total_ms),
            "problems": self.problems,
            "calls_before_first_delivery": self.calls_before_first,
            "samples": {"first_ms": self.first_ms, "total_ms": self.total_ms},
        }


def _percentiles(values: list[float]) -> dict[str, float] | None:
    if not values:
        return None
    return {
        "p50": round(perf.percentile(values, 50), 1),
        "p90": round(perf.percentile(values, 90), 1),
        "mean": round(sum(values) / len(values), 1),
    }


def _env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, str(default)))


def _lines(stub: StubAdapter) -> None:
    for name, line in LINES.items():
        ms.renders_for(stub, name, ms.render(beat("say", line, intent="sincere")))


RENDERS.update({COMPLETE: sl.complete_renders, INCOMPLETE: _lines})


def serial_before(stub: StubAdapter, scenario: sl.Scenario, first: str) -> int:
    """The calls in the stub's log when ``first``'s stage settled, less the renders of the later
    speakers (next-speaker speculation starts one during the first speaker's check; the first
    delivery does not wait on it)."""
    later = [f"## You are {scenario.names[c]}\n" for c in scenario.addressed if c != first]
    return sum(
        1
        for call in list(stub.calls)
        if not (
            call.response_schema == sl.RENDER_SCHEMA
            and any(n in m.content for m in call.messages for n in later)
        )
    )


async def _scenario(client: Any, engine: AsyncEngine, primaries: int, delivery: str) -> sl.Scenario:
    scenario = await sl.build(client, engine, primaries, PROFILE)
    answer = await client.patch(
        f"/stories/{scenario.story_id}/settings", json={"delivery": delivery}, headers=WRITE
    )
    assert answer.status_code == 200, answer.text
    return scenario


async def _season(
    client: Any,
    engine: AsyncEngine,
    scenario: sl.Scenario,
    delivery: str,
    turns: int,
    *,
    stub: StubAdapter | None,
    strict: bool = True,
    stop: Callable[[], bool] | None = None,
    tally: Callable[[StubAdapter], None] | None = None,
    script: Callable[[StubAdapter], None] | None = None,
) -> Season:
    """One warm-up turn, then ``turns`` measured ones. With ``stub``, ``script`` (default
    ``_lines``: each character answers its own line) scripts it before every turn. ``strict``
    raises on a failed, reduced or deferred turn (``sl.TurnProblem``); otherwise the problem is
    recorded and the turn not measured. ``stop()`` true ends the season before the next turn.
    ``tally(stub)`` sees the stub's call log before each reset and once at the end."""
    found = Season(delivery=delivery, primaries=scenario.primaries)
    settles: dict[str, list[float]] = {}
    first_calls: list[int] = []

    def observe(operation_id: str, part: progressive.Part) -> None:
        times = settles.setdefault(operation_id, [])
        times.append(time.perf_counter())
        if len(times) == 1 and stub is not None and part.character_id is not None:
            first_calls.append(serial_before(stub, scenario, part.character_id))

    async def turn() -> dict[str, Any] | None:
        if strict:
            return await sl.play(client, scenario)
        answer = await respond(
            client,
            scenario.story_id,
            body(scenario.player, sl.SAY, render_character_ids=list(scenario.addressed)),
        )
        if answer.status_code != 200:
            found.problems.append(f"status {answer.status_code}")
            return None
        played: dict[str, Any] = answer.json()
        problems = sl._problems(played)
        found.problems.extend(problems)
        return None if problems else played

    def reset() -> None:
        if stub is not None:
            if tally is not None:
                tally(stub)
            stub.reset()
            (script or _lines)(stub)

    reset()
    await turn()  # warm-up
    with progressive.observe_settles(observe):
        for _ in range(turns):
            if stop is not None and stop():
                found.problems.append("stopped: spend cap")
                break
            reset()
            settles.clear()
            first_calls.clear()
            started = time.perf_counter()
            played = await turn()
            total = (time.perf_counter() - started) * 1000
            if played is None:
                continue
            report = await turn_report(engine, scenario.story_id)
            first = report[FIRST_DELIVERY]
            assert isinstance(first, int), report
            found.first_ms.append(first)
            found.total_ms.append(round(total, 1))
            times = next(iter(settles.values()), [])
            found.gaps_ms.append([round((b - a) * 1000, 1) for a, b in pairwise(times)])
            found.calls_before_first.extend(first_calls)
    if stub is not None and tally is not None:
        tally(stub)
    return found


def _first_deliveries() -> float:
    return REGISTRY.get_sample_value(f"{HISTOGRAM}_count") or 0.0


def _tokens() -> dict[str, float]:
    """The tokens the endpoint reported so far (``epistrel_model_tokens_total``), by kind."""
    found = {"input": 0.0, "output": 0.0}
    for metric in REGISTRY.collect():
        if metric.name != "epistrel_model_tokens":
            continue
        for sample in metric.samples:
            if sample.name == "epistrel_model_tokens_total":
                found[sample.labels["kind"]] += sample.value
    return found


def _usd(input_tokens: float, output_tokens: float) -> float:
    return (input_tokens * INPUT_USD_PER_M + output_tokens * OUTPUT_USD_PER_M) / 1_000_000


# -- per-turn reporting ---------------------------------------------------------------------------


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@pytest.fixture
def spans() -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    previous = tracing.install(tracing.provider_for(exporter, processor=SimpleSpanProcessor))
    try:
        yield exporter
    finally:
        tracing.install(previous)


@pytest.mark.part("M12", "NFR-PERF-9")
async def test_p_12__reporting(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    spans: InMemorySpanExporter,
) -> None:
    """See the module docstring."""
    content = {sl.SAY, *LINES.values()}
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        for delivery in DELIVERIES:
            scenario = await _scenario(client, engine, 3, delivery)
            stub.reset()
            _lines(stub)
            observed = _first_deliveries()
            turn = await sl.play(client, scenario)
            report = await turn_report(engine, scenario.story_id)
            first = report[FIRST_DELIVERY]
            assert isinstance(first, int), (delivery, report)
            assert first >= 0
            assert _first_deliveries() == observed + 1, delivery
            await epistrel.drainer.idle()
            operation = turn["beats"][0]["operation_id"]
            carried = [
                dict(s.attributes or {})[SPAN_ATTRIBUTE]
                for s in spans.get_finished_spans()
                if SPAN_ATTRIBUTE in (s.attributes or {})
                and (s.attributes or {}).get("epistrel.operation_id") == operation
            ]
            assert carried == [first], (delivery, carried)
    # Invariant 3 (complement): a number only, with no story content anywhere.
    assert stages.TURN_FIRST_DELIVERY._labelnames == ()
    finished = spans.get_finished_spans()
    assert finished
    for span in finished:
        for key, value in (span.attributes or {}).items():
            text = json.dumps(value) if not isinstance(value, str) else value
            assert not any(c in text for c in content), (span.name, key)
        assert not any(c in span.name for c in content)


# -- the stub-latency benchmark -------------------------------------------------------------------


@pytest.fixture
def latency_settings(pg_url: str) -> Settings:
    return auth_settings(
        pg_url, model_adapter="stub", stub_latency_s=_env_float(STUB_VAR, STUB_LATENCY_S)
    )


def _page(found: dict[str, Any]) -> str:
    setup = found["setup"]
    lines = [
        f"# P-12 stub-latency benchmark: {found.get('measured_at', '')}",
        "",
        f"Profile `{setup['profile']}`, the stub at {setup['stub_latency_s']:g} s per call, "
        f"1 warm-up turn then {setup['measured_turns']} measured turns per scenario. Host: "
        f"{found['host'].get('host')} (not the reference host). Percentiles are nearest-rank. "
        f"Baseline: {BASELINE_SOURCE}.",
        "",
        "| Renders | Primaries | Delivery | First delivery p50 (ms) | p90 | Gap between "
        "speakers, mean (ms) | Total p50 (ms) | Phase 0 first delivery = total p50 (ms) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for s in found["scenarios"]:
        gap = s["gap_ms"]["mean"] if s["gap_ms"] else "—"
        lines.append(
            f"| {s['renders']} | {s['primaries']} | {s['delivery']} "
            f"| {s['first_delivery_ms']['p50']:g} "
            f"| {s['first_delivery_ms']['p90']:g} | {gap} | {s['total_ms']['p50']:g} "
            f"| {BASELINE_P50_MS[s['primaries']]:,} |"
        )
    lines += [
        "",
        f"NFR-PERF-9: three-primary progressive first delivery p50 ≤ {BOUND_MS} ms "
        f"({COMPLETE} renders) "
        f"({found['bound']['verdict']}; gated only at {P12_STUB_LATENCY_S:g} s on the reference "
        f"host). Model calls the first delivery waited on, per turn: "
        f"{found['bound']['calls_before_first_delivery']}.",
        "",
    ]
    return "\n".join(lines)


@pytest.mark.perf_smoke
@pytest.mark.part("M12", "NFR-PERF-9")
async def test_p_12__benchmark(
    latency_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    turns = int(os.environ.get(TURNS_VAR, str(sl.DEFAULT_TURNS)))
    stub_latency_s = _env_float(STUB_VAR, STUB_LATENCY_S)
    seasons: dict[tuple[str, int, str], Season] = {}
    plays = [(COMPLETE, p, d) for p in sl.SCENARIOS for d in DELIVERIES]
    plays.append((INCOMPLETE, 3, "progressive"))
    async with respond_client(latency_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        assert stub.latency_s == stub_latency_s
        for renders, primaries, delivery in plays:
            scenario = await _scenario(client, engine, primaries, delivery)
            season = await _season(
                client, engine, scenario, delivery, turns, stub=stub, script=RENDERS[renders]
            )
            season.renders = renders
            seasons[(renders, primaries, delivery)] = season
            print(f"[p-12] {renders} {primaries} {delivery}: {season.summary()}", flush=True)
    three = seasons[(COMPLETE, 3, "progressive")].summary()
    first_p50 = three["first_delivery_ms"]["p50"]
    gated = stub_latency_s >= P12_STUB_LATENCY_S and host_class() == REFERENCE
    serial = seasons[(COMPLETE, 3, "progressive")].calls_before_first
    verdict = "meets" if first_p50 <= BOUND_MS else "miss"
    document = {
        "benchmark": "P-12 time to first delivery, stub latency (#1130)",
        "host": host_info(await server_info(engine)),
        "setup": {
            "profile": PROFILE,
            "stub_latency_s": stub_latency_s,
            "measured_turns": turns,
            "cast": {"player": sl.PLAYER, "others": list(sl.NPCS)},
            "renders": "per_character",
            "render_variants": {
                COMPLETE: "each render declares a proposition canon holds on its say and do "
                "(sl.COMPLETE_RENDER: the beat contract); the gated figure",
                INCOMPLETE: "each render is one say with no proposition (gated extraction "
                "reads it): three primaries, progressive, recorded only",
            },
        },
        "baseline": {"source": BASELINE_SOURCE, "wall_p50_ms": BASELINE_P50_MS},
        "bound": {
            "p50_ms": BOUND_MS,
            "first_delivery_p50_ms": first_p50,
            "verdict": verdict,
            "gated": gated,
            "calls_before_first_delivery": serial,
        },
        "scenarios": [s.summary() for s in seasons.values()],
    }
    found = json.loads(record("p_12", document).read_text())
    (RESULT_DIR / "p_12.md").write_text(_page(found))

    for (renders, primaries, delivery), season in seasons.items():
        assert len(season.first_ms) == turns == len(season.total_ms), (renders, primaries)
        assert all(f >= 0 for f in season.first_ms)
        if delivery == "progressive":
            assert all(len(g) == primaries - 1 for g in season.gaps_ms), season.gaps_ms
        else:  # complement: a whole turn delivers once, at its end
            assert all(g == [] for g in season.gaps_ms), season.gaps_ms
    whole = seasons[(COMPLETE, 3, "whole")].summary()
    assert first_p50 < whole["first_delivery_ms"]["p50"], (three, whole)
    assert first_p50 < three["total_ms"]["p50"], three
    # Host-independent: the calls the first delivery waits on, at P-12's 1.5 s each, fit the
    # bound (one render: the first speaker's stage commits before any check call).
    assert len(serial) == turns, serial
    assert max(serial) * P12_STUB_LATENCY_S * 1000 < BOUND_MS, serial
    if gated:
        assert verdict == "meets", three


# -- the paid Haiku season and its estimate -------------------------------------------------------


@pytest.fixture
def estimate_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@pytest.mark.part("M12", "NFR-PERF-9")
async def test_p_12__haiku_estimate(
    estimate_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    turns = int(os.environ.get(SEASON_VAR, str(SEASON_TURNS)))
    async with respond_client(estimate_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        scenario = await _scenario(client, engine, 3, "progressive")
        calls = 0
        chars = 0

        def tally(seen: StubAdapter) -> None:
            nonlocal calls, chars
            calls += len(seen.calls)
            chars += sum(len(m.content) for c in seen.calls for m in c.messages)

        season = await _season(
            client, engine, scenario, "progressive", turns, stub=stub, tally=tally
        )
    input_tokens = chars / CHARS_PER_TOKEN * SAFETY
    output_tokens = calls * OUTPUT_TOKENS_PER_CALL * SAFETY
    usd = _usd(input_tokens, output_tokens)
    estimate = {
        "turns": turns + 1,
        "model_calls": calls,
        "prompt_chars": chars,
        "input_tokens": round(input_tokens),
        "output_tokens": round(output_tokens),
        "usd": round(usd, 4),
        "basis": f"chars/{CHARS_PER_TOKEN} x {SAFETY}; {OUTPUT_TOKENS_PER_CALL} output tokens "
        f"per call x {SAFETY}; ${INPUT_USD_PER_M}/M in, ${OUTPUT_USD_PER_M}/M out",
    }
    print(f"[p-12 haiku estimate] {json.dumps(estimate)}", flush=True)
    assert len(season.first_ms) == turns
    assert calls >= (turns + 1) * 3  # at least one render per primary per turn
    if turns <= SEASON_TURNS:
        assert usd < MAX_USD, estimate


@pytest.fixture
def live_settings(pg_url: str) -> Settings:
    return auth_settings(
        pg_url,
        model_adapter="openai",
        embedding_adapter="stub",
        config_key=Fernet.generate_key().decode(),
    )


@pytest.mark.live_model
@pytest.mark.part("M12", "NFR-PERF-9")
async def test_p_12__haiku(
    live_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring. Paid: run only by hand, under the owner's dollar cap."""

    target = live_target()
    turns = int(os.environ.get(SEASON_VAR, str(SEASON_TURNS)))
    cap = _env_float(MAX_USD_VAR, MAX_USD)
    before = _tokens()

    def spent() -> float:
        now = _tokens()
        return _usd(now["input"] - before["input"], now["output"] - before["output"])

    async with respond_client(live_settings, engine) as (client, epistrel):
        await model_config.write_config(
            engine,
            DEFAULT_MODEL_KEY,
            keybox=epistrel.models.keybox,
            principal="system:p-12",
            base_url=target.base_url,
            model=target.model,
            api_key=target.api_key,
            params=ModelParams(timeout=210.0),
        )
        scenario = await _scenario(client, engine, 3, "progressive")
        season = await _season(
            client,
            engine,
            scenario,
            "progressive",
            turns,
            stub=None,
            strict=False,
            stop=lambda: spent() >= cap,
        )
    after = _tokens()
    tokens = {k: after[k] - before[k] for k in after}
    summary = season.summary()
    first = summary["first_delivery_ms"] if season.first_ms else None
    verdict = None if first is None else ("meets" if first["p50"] <= BOUND_MS else "miss")
    document = {
        "benchmark": "P-12 time to first delivery, paid (#1130)",
        "host": host_info(await server_info(engine)),
        "setup": {
            "model": target.model,
            "base_url": target.base_url,
            "profile": PROFILE,
            "delivery": "progressive",
            "primaries": 3,
            "measured_turns": turns,
            "embeddings": "stub",
        },
        "season": summary,
        "tokens": tokens,
        "usd": round(spent(), 4),
        "bound": {"p50_ms": BOUND_MS, "verdict": verdict},
    }
    found = json.loads(record("p_12_haiku", document).read_text())
    gap = summary["gap_ms"]
    (RESULT_DIR / "p_12_haiku.md").write_text(
        f"# P-12 on {target.model}: {found['measured_at']}\n\n"
        "| Turns | First delivery p50 / p90 (ms) | Gap mean (ms) | Total p50 / p90 (ms) "
        "| Input tokens | Output tokens | USD | NFR-PERF-9 |\n|---|---|---|---|---|---|---|---|\n"
        f"| {summary['turns']} | {first and first['p50']} / {first and first['p90']} "
        f"| {gap and gap['mean']} | {summary['total_ms']['p50'] if season.total_ms else None} / "
        f"{summary['total_ms']['p90'] if season.total_ms else None} | {tokens['input']:.0f} "
        f"| {tokens['output']:.0f} | {document['usd']} | {verdict} |\n"
    )
    assert season.first_ms, f"no turn measured: {season.problems}"
