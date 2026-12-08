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
- ``test_p_12__haiku`` (``live_model``; paid, never run by CI): the gala alone (P-12's stress
  case), ``SEASON_TURNS`` three-primary turns under Interactive with ``delivery: progressive``
  on the endpoint ``tests/live_support`` names (``claude-haiku-5-5`` for P-12). It records each
  turn's time to first delivery, its gaps and its total, and reports p50/p90 and the input and
  output tokens the endpoint counted to ``build/perf/p_12_haiku.{json,md}``. A miss of 3.5 s is
  recorded, not failed (NFR-PERF-9 is measured, not CI-gated). It stops before the next turn
  once the spend passes ``EPISTREL_TEST_P12_MAX_USD`` (default ``MAX_USD``). Embeddings stay on
  the stub. #1137: each measured turn keeps its timeline (``CallLog``, ``TurnTrace``): every
  model call attempt with its purpose, budget stage, schema, render speaker, tokens and start/end
  ms from the request, the first delivery and the speakers' settles on the same clock, and the
  turn report (in the JSON's ``season.turn_traces``); the page adds the calls each turn started
  before its first delivery (``breakdown``). Run:

      set -a; . ./.env; set +a
      EPISTREL_LIVE_BASE_URL=https://api.anthropic.com/v1 EPISTREL_LIVE_MODEL=claude-haiku-5-5 \\
      EPISTREL_LIVE_API_KEY="$EPISTREL_EVALS_API_KEY" \\
          uv run pytest tests/perf/test_p_12.py -m live_model -k "haiku and not scenarios" -s

- ``test_p_12__haiku_estimate`` (free; PR CI runs it as the harness's plumbing check): the
  same season on the stub at 0 s. It prints the model calls and the estimated tokens and
  dollars of the paid run without calling a model: input tokens are the prompts' characters / 4
  times ``SAFETY``, output tokens ``OUTPUT_TOKENS_PER_CALL`` times ``SAFETY`` per call, priced at
  Haiku 5.5's ``INPUT_USD_PER_M`` and ``OUTPUT_USD_PER_M``. Asserted: the default season's
  estimate is under ``MAX_USD``. ``EPISTREL_TEST_P12_TURNS`` sets both seasons' turns. It also
  checks the paid run's call log on the stub (``_check_traces``, #1137). On a real model the
  input tokens run about four times the estimate (the histories grow): budget with that factor.
- ``test_p_12__haiku_scenarios`` (``live_model``; paid, never run by CI): NFR-PERF-9's figure
  since the owner's decision of 2026-12-07 (ADR-256). The gala above is a worst case (three
  characters with names only, invited every turn to talk about each other) and on Haiku mostly
  measures which opener it picks, so this run plays ``tests/perf/p12_scenarios.py``'s
  ``SCENARIOS``: five ordinary scenes with one to three described characters, every one
  addressed, and the player saying a different line each turn (an inn, a market stall, a night
  camp, a smithy, a ship), plus the gala as the stress case. Each scenario plays its warm-up and
  its measured turns (``Spec.lines``) as ``test_p_12__haiku`` does: Interactive,
  ``delivery: progressive``, ``CallLog`` traces, a failed or reduced turn recorded and not
  measured, the same ``EPISTREL_TEST_P12_MAX_USD`` spend stop (a scenario not started once the
  spend passes it is listed as ``skipped``). It records per scenario the first delivery's p50
  and p90, its tokens and dollars and its ``turn_traces``; the first delivery's p50 and p90
  pooled over every measured turn, and pooled without the stress case, which NFR-PERF-9 is
  judged on (recorded, not failed). Report: ``build/perf/p_12_haiku_scenarios.{json,md}``.
  ``EPISTREL_TEST_P12_SCENARIOS`` (comma-separated keys) plays a subset. Run as above, with
  ``-k haiku_scenarios`` (``docs/perf.md``). #1164 (ADR-258): Interactive defaults to
  ``early_delivery: lead``, so each season also records how many measured turns delivered the
  first speaker's lead early and why the others did not (``Season.leads``, the turn report's
  ``multi.lead``); a speaker's settle time is its last part's (a lead and the rest after it are
  one speaker), so the gaps stay one per later speaker.
- ``test_p_12__haiku_scenarios_estimate`` (free; PR CI runs it): the same scenarios on the stub
  at 0 s, each character's render answering its ``Member.reply``. It prints each scenario's and
  the whole run's model calls and estimated tokens and dollars (as ``test_p_12__haiku_estimate``
  counts them). Asserted: every scenario plays every turn with no ``sl.TurnProblem``, its call
  log passes ``_check_traces``, and the whole run's estimate is under ``MAX_USD``.

**The streamed variant** (#1177, ADR-261). ``EPISTREL_TEST_P12_EARLY_DELIVERY`` (``EARLY_VAR``)
picks the early delivery the paid seasons, their estimates and the dry run play: ``lead`` (the
default: the Interactive preset's own, the story setting left unset) or ``stream`` (set on each
story). Every season records, per measured turn, the turn report's ``multi.lead.stream`` (how the
first render came: ``used``, ``fallback`` or ``unsupported``), ``first_beat_ms`` and ``ttft_ms``
(from the request's acceptance, as ``time_to_first_delivery_ms``; null unless the render
streamed), and summarizes them (``Season.stream_summary``); the scenarios run pools them beside
the first delivery, over every measured turn and without the stress case
(``stream_pooled``, ``stream_pooled_excluding_stress``), prints that line, and writes its report
as ``p_12_haiku_scenarios_stream.{json,md}`` (the gala season ``p_12_haiku_stream``) so a
``stream`` run never overwrites a ``lead`` one. The spend cap is the same.

- ``test_p_12__scenarios_dry_run`` (free; PR CI runs it): the paid scenarios run's harness on
  the stub at 0 s under ``stream``: the same seasons, document and page as the paid run
  (``_scenarios_document``, ``_scenarios_page``), recorded as
  ``p_12_scenarios_dry_run_stream[_undeclared].{json,md}``. First as the Interactive preset
  plays ``DRY_RUN_SCENARIOS`` (two ordinary scenes and the stress case): its renders declare
  salience (ADR-233), whose render-level ``characters`` come after the beats, so no first render
  is asked to stream (#1174) and every turn reports ``mode`` ``lead``, ``stream`` null and no
  times. Then ``STREAMING_SCENARIOS`` with salience not declared (``UNDECLARED``, a story
  override): every measured turn streamed (``mode`` ``stream``, ``stream`` ``used``) with its
  first token no later than its first beat and its first beat no later than its first delivery;
  the pooled stream figures exclude the stress case, and the page carries them. The complement:
  the same harness under ``lead`` records no stream figures.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import pairwise
from typing import Any

import pytest
from cryptography.fernet import Fernet
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import REGISTRY
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.observability import stages, tracing
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.models import config as model_config
from epistrel.orchestrator.models.access import ModelAccessLayer
from epistrel.orchestrator.models.adapter import Message, ModelParams, ModelResult
from epistrel.orchestrator.models.registry import DEFAULT_MODEL_KEY
from epistrel.orchestrator.models.stub import StubAdapter
from epistrel.orchestrator.structured import progressive
from epistrel.testing import perf
from epistrel.tools.model_matrix import Target
from tests import multi_support as ms
from tests.auth_support import auth_settings
from tests.live_support import live_target  # at import: the autouse fixture strips EPISTREL_*
from tests.perf import p12_scenarios as p12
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
from tests.story_support import WRITE, override
from tests.structured_turn_support import beat, turn_report

TURNS_VAR = "EPISTREL_TEST_LATENCY_TURNS"
STUB_VAR = "EPISTREL_TEST_LATENCY_STUB_S"
SEASON_VAR = "EPISTREL_TEST_P12_TURNS"
MAX_USD_VAR = "EPISTREL_TEST_P12_MAX_USD"
EARLY_VAR = "EPISTREL_TEST_P12_EARLY_DELIVERY"
"""#1177: the paid seasons' early delivery, ``lead`` (default) or ``stream``."""
EARLY_VALUES = (progressive.LEAD, progressive.STREAM)
DRY_RUN_SCENARIOS = ("inn", "camp", "gala")
"""#1177: the dry run's scenarios: two ordinary scenes and the stress case."""
STREAMING_SCENARIOS = ("camp", "gala")
"""#1177: the dry run's streamed pass (an ordinary scene and the stress case). Not the inn:
with its render streamed, its turn fails ``ReadSetInconsistent`` (the whole render's check
verifies the committed lead's possession claim again; ``test_m12_1177_inn_streamed``)."""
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
LINES = p12.GALA.replies()
"""Each gala character's stub line (Ada, Brann, Corin)."""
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
BASIS = (
    f"chars/{CHARS_PER_TOKEN} x {SAFETY}; {OUTPUT_TOKENS_PER_CALL} output tokens "
    f"per call x {SAFETY}; ${INPUT_USD_PER_M}/M in, ${OUTPUT_USD_PER_M}/M out"
)


SPEAKER = re.compile(r"## You are ([^\n]+)\n")
"""A character render's prompt heading (``serial_before``'s needle): who the render is for."""


@dataclass(frozen=True)
class CallRecord:
    """One model call attempt of a turn, timed from the turn's request (#1137)."""

    purpose: str
    stage: str | None
    """The budget kind the call was charged to (``TurnBudget.kind_of``: render, extraction,
    repair, ...); ``None`` for a call made outside a turn budget."""
    schema: str | None
    speaker: str | None
    """For a character render, the character's name (``SPEAKER``); else ``None``."""
    attempt: int
    start_ms: float
    end_ms: float
    outcome: str
    tokens_in: int | None
    tokens_out: int | None

    @property
    def ms(self) -> float:
        return round(self.end_ms - self.start_ms, 1)

    def row(self, first_ms: float | None) -> dict[str, Any]:
        """The record as a report row; ``before_first``: it started before the first delivery,
        ``awaited``: it also ended before it (the first delivery could have waited on it)."""
        found: dict[str, Any] = {
            "purpose": self.purpose,
            "stage": self.stage,
            "schema": self.schema,
            "speaker": self.speaker,
            "attempt": self.attempt,
            "start_ms": self.start_ms,
            "end_ms": self.end_ms,
            "ms": self.ms,
            "outcome": self.outcome,
            "tokens_in": self.tokens_in,
            "tokens_out": self.tokens_out,
        }
        if first_ms is not None:
            found["before_first"] = self.start_ms < first_ms
            found["awaited"] = self.end_ms <= first_ms
        return found


class CallLog:
    """#1137: every model call attempt (``ModelAccessLayer.send``) with its purpose, budget
    stage, schema, speaker and start/end times relative to ``begin()`` (the turn's request), on
    the stub and on a live endpoint alike, and the moment the turn's first delivery was observed
    (``delivered_ms``, on the same clock: the turn report's figure counts from the request's
    acceptance, a little later). ``install(layer)`` wraps the layer's ``send`` and
    ``stages.observe_first_delivery`` for the ``with`` block. The records stay in the test
    (never logged)."""

    def __init__(self) -> None:
        self.started = time.perf_counter()
        self.calls: list[CallRecord] = []
        self.delivered_ms: float | None = None

    def begin(self) -> None:
        """A new turn: the clock restarts and the records so far are left to the last turn."""
        self.started = time.perf_counter()
        self.calls = []
        self.delivered_ms = None

    def _ms(self, started: float) -> float:
        return round((time.perf_counter() - started) * 1000, 1)

    @contextmanager
    def install(self, layer: ModelAccessLayer) -> Iterator[None]:
        original = layer.send

        async def send(
            purpose: str,
            messages: Sequence[Message],
            params: ModelParams | None,
            response_schema: type[BaseModel] | None,
            **kwargs: Any,
        ) -> ModelResult:
            budget: TurnBudget | None = kwargs.get("budget")
            speaker = next(
                (m.group(1) for msg in messages for m in [SPEAKER.search(msg.content)] if m),
                None,
            )
            # A call belongs to the turn it started in, even if it ends after the next began.
            bucket, origin = self.calls, self.started
            start = self._ms(origin)
            outcome = "ok"
            result: ModelResult | None = None
            try:
                result = await original(purpose, messages, params, response_schema, **kwargs)
                return result
            except BaseException as exc:
                outcome = type(exc).__name__
                raise
            finally:
                bucket.append(
                    CallRecord(
                        purpose=purpose,
                        stage=None if budget is None else budget.kind_of(purpose),
                        schema=None if response_schema is None else response_schema.__name__,
                        speaker=speaker,
                        attempt=int(kwargs.get("attempt", 1)),
                        start_ms=start,
                        end_ms=self._ms(origin),
                        outcome=outcome,
                        tokens_in=None if result is None else result.tokens_in,
                        tokens_out=None if result is None else result.tokens_out,
                    )
                )

        observed = stages.observe_first_delivery

        def first_delivery(seconds: float) -> None:
            if self.delivered_ms is None:
                self.delivered_ms = self._ms(self.started)
            observed(seconds)

        layer.send = send  # type: ignore[method-assign]
        stages.observe_first_delivery = first_delivery
        try:
            yield
        finally:
            del layer.send
            stages.observe_first_delivery = observed


@dataclass
class TurnTrace:
    """One measured turn's timeline (#1137): its first delivery and speakers' settles (ms from
    the request), its model calls and its turn report."""

    first_ms: int
    """The turn report's time to first delivery (from the request's acceptance)."""
    delivered_ms: float
    """The first delivery on the calls' clock (``CallLog.delivered_ms``)."""
    total_ms: float
    first_speaker: str | None
    settles_ms: list[float]
    calls: list[CallRecord]
    report: dict[str, Any]

    def document(self) -> dict[str, Any]:
        return {
            "first_ms": self.first_ms,
            "delivered_ms": self.delivered_ms,
            "total_ms": self.total_ms,
            "first_speaker": self.first_speaker,
            "settles_ms": self.settles_ms,
            "calls": [c.row(self.delivered_ms) for c in self.calls],
            "turn_report": self.report,
        }

    def before_first(self) -> list[CallRecord]:
        """The calls that started before the first delivery."""
        return [c for c in self.calls if c.start_ms < self.delivered_ms]


def _label(call: CallRecord) -> str:
    """A call's short label for the breakdown: stage/purpose, the speaker of a render."""
    kind = call.stage or call.purpose
    name = f"{kind}:{call.purpose}" if call.stage and call.stage != call.purpose else kind
    if call.speaker:
        name += f"({call.speaker})"
    if call.attempt > 1:
        name += f"#{call.attempt}"
    if call.outcome != "ok":
        name += f"!{call.outcome}"
    return name


def breakdown(traces: Sequence[TurnTrace]) -> str:
    """The per-turn table of the calls before the first delivery (markdown): each as
    ``label start→end (ms, out tokens)``, a call still running at the delivery marked ``…``."""
    lines = [
        "| Turn | First delivery (ms) | First speaker | Calls before first delivery "
        "(start→end ms, duration, output tokens) |",
        "|---|---|---|---|",
    ]
    for n, trace in enumerate(traces, 1):
        cells = []
        for call in trace.before_first():
            running = "" if call.end_ms <= trace.delivered_ms else " …"
            cells.append(
                f"{_label(call)} {call.start_ms:.0f}→{call.end_ms:.0f} "
                f"({call.ms:.0f}, {call.tokens_out}){running}"
            )
        lines.append(
            f"| {n} | {trace.first_ms} | {trace.first_speaker} | {'; '.join(cells) or '—'} |"
        )
    return "\n".join(lines) + "\n"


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
    traces: list[TurnTrace] = field(default_factory=list)
    """Per measured turn, with a ``CallLog``: its timeline (#1137)."""
    leads: list[str] = field(default_factory=list)
    """#1164: per measured progressive turn, ``delivered`` when it delivered the first speaker's
    lead early, else the report's stop code (``multi.lead.stop``; ``off`` with no lead
    report)."""
    streams: list[str | None] = field(default_factory=list)
    first_beats_ms: list[int | None] = field(default_factory=list)
    ttfts_ms: list[int | None] = field(default_factory=list)
    """#1177: per measured turn under ``early_delivery: stream``, the report's
    ``multi.lead.stream``, ``first_beat_ms`` and ``ttft_ms`` (empty under ``lead``)."""

    def stream_summary(self) -> dict[str, Any] | None:
        """#1177: the stream outcomes and the first beat's and first token's percentiles
        (``None`` with no turn under ``stream``)."""
        return _stream_figures([self])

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
            "leads": {
                "delivered": self.leads.count(progressive.DELIVERED),
                "turns": len(self.leads),
                "stops": {c: self.leads.count(c) for c in sorted(set(self.leads))},
            },
            "stream": self.stream_summary(),
            "samples": {
                "first_ms": self.first_ms,
                "total_ms": self.total_ms,
                "first_beat_ms": self.first_beats_ms,
                "ttft_ms": self.ttfts_ms,
                "stream": self.streams,
            },
            "turn_traces": [t.document() for t in self.traces],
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


def _early() -> str:
    """#1177: ``EARLY_VAR``'s early delivery (``lead`` by default)."""
    found = os.environ.get(EARLY_VAR, progressive.LEAD).strip() or progressive.LEAD
    if found not in EARLY_VALUES:
        raise ValueError(f"{EARLY_VAR}: {found!r}; known {list(EARLY_VALUES)}")
    return found


def _suffix(early: str) -> str:
    """#1177: a ``stream`` run's report names end in ``_stream`` (a ``lead`` run's as before)."""
    return "" if early == progressive.LEAD else f"_{early}"


def _stream_figures(seasons: Iterable[Season]) -> dict[str, Any] | None:
    """#1177: over every measured turn of ``seasons`` under ``stream``: the turns, the stream
    outcomes, and the first beat's and first token's percentiles (over the turns that streamed);
    ``None`` with none."""
    chosen = list(seasons)
    streams = [s for season in chosen for s in season.streams]
    if not streams:
        return None

    def figures(values: list[int | None]) -> dict[str, float] | None:
        found = _percentiles([float(v) for v in values if v is not None])
        return None if found is None else {"turns": sum(v is not None for v in values), **found}

    return {
        "turns": len(streams),
        "outcomes": {str(o or "none"): streams.count(o) for o in sorted(set(streams), key=str)},
        "first_beat_ms": figures([v for season in chosen for v in season.first_beats_ms]),
        "ttft_ms": figures([v for season in chosen for v in season.ttfts_ms]),
    }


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


async def _deliver(
    client: Any, scenario: sl.Scenario, delivery: str, early: str = progressive.LEAD
) -> sl.Scenario:
    """The story's ``delivery``; #1177: ``early_delivery: stream`` too when ``early`` says so
    (``lead`` leaves it unset: the Interactive preset's own)."""
    values: dict[str, Any] = {"delivery": delivery}
    if early != progressive.LEAD:
        values["early_delivery"] = early
    answer = await client.patch(
        f"/stories/{scenario.story_id}/settings", json=values, headers=WRITE
    )
    assert answer.status_code == 200, answer.text
    return scenario


async def _scenario(
    client: Any,
    engine: AsyncEngine,
    primaries: int,
    delivery: str,
    early: str = progressive.LEAD,
) -> sl.Scenario:
    scenario = await sl.build(client, engine, primaries, PROFILE)
    return await _deliver(client, scenario, delivery, early)


async def _spec_scenario(
    client: Any, engine: AsyncEngine, spec: p12.Spec, delivery: str, early: str = progressive.LEAD
) -> sl.Scenario:
    return await _deliver(client, await p12.build(client, engine, spec, PROFILE), delivery, early)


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
    calls: CallLog | None = None,
    says: Sequence[str] = (sl.SAY,),
) -> Season:
    """One warm-up turn, then ``turns`` measured ones. With ``stub``, ``script`` (default
    ``_lines``: each character answers its own line) scripts it before every turn. ``strict``
    raises on a failed, reduced or deferred turn (``sl.TurnProblem``); otherwise the problem is
    recorded and the turn not measured. ``stop()`` true ends the season before the next turn.
    ``tally(stub)`` sees the stub's call log before each reset and once at the end. With
    ``calls`` (installed on the layer by the caller), each measured turn's timeline is kept in
    ``Season.traces`` (#1137); without a stub, ``calls_before_first`` then counts the calls
    each turn started before its first delivery. ``says`` are the player's lines: the warm-up's
    first, then one per measured turn, repeating from the start when there are fewer."""
    found = Season(delivery=delivery, primaries=scenario.primaries)
    settles: dict[str, dict[int, float]] = {}
    first_calls: list[int] = []
    first_speaker: list[str | None] = []

    def observe(operation_id: str, part: progressive.Part) -> None:
        # #1164: a speaker's settle is its last part's (its lead, then the rest after it).
        times = settles.setdefault(operation_id, {})
        first = not times
        times[part.index] = time.perf_counter()
        if first:
            first_speaker.append(scenario.names.get(part.character_id or "", None))
        if first and stub is not None and part.character_id is not None:
            first_calls.append(serial_before(stub, scenario, part.character_id))

    async def turn(n: int) -> dict[str, Any] | None:
        say = says[n % len(says)]
        if strict:
            return await sl.play(client, scenario, say)
        answer = await respond(
            client,
            scenario.story_id,
            body(scenario.player, say, render_character_ids=list(scenario.addressed)),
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
    await turn(0)  # warm-up
    with progressive.observe_settles(observe):
        for n in range(1, turns + 1):
            if stop is not None and stop():
                found.problems.append("stopped: spend cap")
                break
            reset()
            settles.clear()
            first_calls.clear()
            first_speaker.clear()
            if calls is not None:
                calls.begin()
            started = time.perf_counter()
            played = await turn(n)
            total = (time.perf_counter() - started) * 1000
            if played is None:
                continue
            report = await turn_report(engine, scenario.story_id)
            first = report[FIRST_DELIVERY]
            assert isinstance(first, int), report
            found.first_ms.append(first)
            found.total_ms.append(round(total, 1))
            times = [t for _, t in sorted(next(iter(settles.values()), {}).items())]
            found.gaps_ms.append([round((b - a) * 1000, 1) for a, b in pairwise(times)])
            found.calls_before_first.extend(first_calls)
            if delivery == progressive.PROGRESSIVE:
                lead = (report.get("multi") or {}).get("lead")
                found.leads.append(
                    progressive.STOP_OFF
                    if lead is None
                    else progressive.DELIVERED
                    if lead["delivered"]
                    else str(lead["stop"])
                )
                if lead is not None and "mode" in lead:  # #1177: under ``stream``
                    found.streams.append(lead.get("stream"))
                    found.first_beats_ms.append(lead.get("first_beat_ms"))
                    found.ttfts_ms.append(lead.get("ttft_ms"))
            if calls is not None:
                assert calls.delivered_ms is not None, "no first delivery observed"
                trace = TurnTrace(
                    first_ms=first,
                    delivered_ms=calls.delivered_ms,
                    total_ms=round(total, 1),
                    first_speaker=next(iter(first_speaker), None),
                    settles_ms=[round((t - started) * 1000, 1) for t in times],
                    calls=calls.calls,
                    report=report,
                )
                found.traces.append(trace)
                if stub is None:
                    found.calls_before_first.append(len(trace.before_first()))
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


def _estimated(calls: int, chars: int) -> dict[str, Any]:
    """The paid run's estimated tokens and dollars for ``calls`` model calls whose prompts held
    ``chars`` characters on the stub (see the module docstring)."""
    input_tokens = chars / CHARS_PER_TOKEN * SAFETY
    output_tokens = calls * OUTPUT_TOKENS_PER_CALL * SAFETY
    return {
        "model_calls": calls,
        "prompt_chars": chars,
        "input_tokens": round(input_tokens),
        "output_tokens": round(output_tokens),
        "usd": round(_usd(input_tokens, output_tokens), 4),
    }


def _pooled(seasons: Iterable[Season]) -> dict[str, float] | None:
    """The first delivery's percentiles over every measured turn of ``seasons``, and the turns."""
    values = [float(f) for season in seasons for f in season.first_ms]
    found = _percentiles(values)
    return None if found is None else {"turns": len(values), **found}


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
    early = _early()
    async with respond_client(estimate_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        scenario = await _scenario(client, engine, 3, "progressive", early)
        calls = 0
        chars = 0
        per_tally: list[int] = []

        def tally(seen: StubAdapter) -> None:
            nonlocal calls, chars
            calls += len(seen.calls)
            chars += sum(len(m.content) for c in seen.calls for m in c.messages)
            per_tally.append(len(seen.calls))

        log = CallLog()
        with log.install(epistrel.models):
            season = await _season(
                client, engine, scenario, "progressive", turns, stub=stub, tally=tally, calls=log
            )
        # #1137: the call log is the layer's only while installed (complement).
        assert "send" not in vars(epistrel.models)
    estimate = {
        "turns": turns + 1,
        "early_delivery": early,
        **_estimated(calls, chars),
        "basis": BASIS,
    }
    print(f"[p-12 haiku estimate] {json.dumps(estimate)}", flush=True)
    assert len(season.first_ms) == turns
    _check_traces(season, scenario, per_tally)
    assert calls >= (turns + 1) * 3  # at least one render per primary per turn
    if turns <= SEASON_TURNS:
        assert estimate["usd"] < MAX_USD, estimate


def _check_traces(season: Season, scenario: sl.Scenario, per_tally: list[int]) -> None:
    """#1137: the call log of a stub season (the harness's own check, before a paid run uses
    it). Each measured turn's trace holds exactly the stub's calls of that turn (``per_tally``:
    the stub's log at each reset, so [the empty start, the warm-up, the measured turns...]),
    timed from the request, every addressed character's render named by its speaker and
    charged to ``render``, the first speaker's render ended before its settle and the settle
    before the first delivery, which it is ``awaited`` by."""
    names = {scenario.names[c] for c in scenario.addressed}
    assert len(season.traces) == len(season.first_ms)
    assert [len(t.calls) for t in season.traces] == per_tally[2:], per_tally
    for trace in season.traces:
        assert all(0 <= c.start_ms <= c.end_ms <= trace.total_ms for c in trace.calls), trace
        assert all(c.stage is not None for c in trace.calls), trace.calls
        renders = [c for c in trace.calls if c.schema == sl.RENDER_SCHEMA]
        assert {c.speaker for c in renders} == names, renders
        assert all(c.stage == "render" for c in renders), renders
        assert trace.first_speaker in names
        first = next(c for c in renders if c.speaker == trace.first_speaker)
        assert first.end_ms <= trace.settles_ms[0] <= trace.delivered_ms, trace.document()
        assert first in trace.before_first()
        # The report's figure counts from acceptance, whole ms; the log's from the request.
        assert trace.first_ms - 1 <= trace.delivered_ms <= trace.total_ms
        assert len(trace.settles_ms) == scenario.primaries
        assert trace.document()["calls"][trace.calls.index(first)]["awaited"] is True
        assert trace.report[FIRST_DELIVERY] == trace.first_ms
    table = breakdown(season.traces)
    print(f"[p-12 haiku estimate] calls before the first delivery:\n{table}", flush=True)
    assert len(table.splitlines()) == 2 + len(season.traces)
    for row, trace in zip(table.splitlines()[2:], season.traces, strict=True):
        assert f"render:generation({trace.first_speaker})" in row, row


@pytest.fixture
def live_settings(pg_url: str) -> Settings:
    return auth_settings(
        pg_url,
        model_adapter="openai",
        embedding_adapter="stub",
        config_key=Fernet.generate_key().decode(),
    )


async def _use_live(engine: AsyncEngine, models: ModelAccessLayer, target: Target) -> None:
    """The default model is ``target`` (``live_target()``), at a long timeout."""
    await model_config.write_config(
        engine,
        DEFAULT_MODEL_KEY,
        keybox=models.keybox,
        principal="system:p-12",
        base_url=target.base_url,
        model=target.model,
        api_key=target.api_key,
        params=ModelParams(timeout=210.0),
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
    early = _early()
    before = _tokens()

    def spent() -> float:
        now = _tokens()
        return _usd(now["input"] - before["input"], now["output"] - before["output"])

    async with respond_client(live_settings, engine) as (client, epistrel):
        await _use_live(engine, epistrel.models, target)
        scenario = await _scenario(client, engine, 3, "progressive", early)
        log = CallLog()
        with log.install(epistrel.models):
            season = await _season(
                client,
                engine,
                scenario,
                "progressive",
                turns,
                stub=None,
                strict=False,
                stop=lambda: spent() >= cap,
                calls=log,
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
            "early_delivery": early,
            "primaries": 3,
            "measured_turns": turns,
            "embeddings": "stub",
        },
        "season": summary,
        "tokens": tokens,
        "usd": round(spent(), 4),
        "bound": {"p50_ms": BOUND_MS, "verdict": verdict},
    }
    name = f"p_12_haiku{_suffix(early)}"
    found = json.loads(record(name, document).read_text())
    gap = summary["gap_ms"]
    (RESULT_DIR / f"{name}.md").write_text(
        f"# P-12 on {target.model}: {found['measured_at']}\n\n"
        "| Turns | First delivery p50 / p90 (ms) | Gap mean (ms) | Total p50 / p90 (ms) "
        "| Input tokens | Output tokens | USD | NFR-PERF-9 |\n|---|---|---|---|---|---|---|---|\n"
        f"| {summary['turns']} | {first and first['p50']} / {first and first['p90']} "
        f"| {gap and gap['mean']} | {summary['total_ms']['p50'] if season.total_ms else None} / "
        f"{summary['total_ms']['p90'] if season.total_ms else None} | {tokens['input']:.0f} "
        f"| {tokens['output']:.0f} | {document['usd']} | {verdict} |\n\n"
        f"Leads delivered early (#1164): {summary['leads']['delivered']} of "
        f"{summary['leads']['turns']} turns; stops {summary['leads']['stops']}.\n\n"
        f"Early delivery `{early}`. {_stream_line(summary['stream'])}\n\n"
        "## Calls before the first delivery (#1137)\n\n"
        "Times are ms from the request; `…`: still running at the first delivery. "
        "Labels are `stage:purpose(speaker)`.\n\n" + breakdown(season.traces)
    )
    assert season.first_ms, f"no turn measured: {season.problems}"


# -- the multi-scenario Haiku run and its estimate (#1137) ----------------------------------------


@pytest.mark.part("M12", "NFR-PERF-9")
async def test_p_12__haiku_scenarios_estimate(
    estimate_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    specs = p12.selected()
    early = _early()
    found: dict[str, dict[str, Any]] = {}
    async with respond_client(estimate_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        log = CallLog()
        with log.install(epistrel.models):
            for spec in specs:
                scenario = await _spec_scenario(client, engine, spec, "progressive", early)
                seen = {"calls": 0, "chars": 0}
                per_tally: list[int] = []

                def tally(
                    stubbed: StubAdapter,
                    seen: dict[str, int] = seen,
                    per_tally: list[int] = per_tally,
                ) -> None:
                    seen["calls"] += len(stubbed.calls)
                    seen["chars"] += sum(len(m.content) for c in stubbed.calls for m in c.messages)
                    per_tally.append(len(stubbed.calls))

                # strict: a failed, reduced or deferred turn raises sl.TurnProblem.
                season = await _season(
                    client,
                    engine,
                    scenario,
                    "progressive",
                    spec.turns,
                    stub=stub,
                    tally=tally,
                    script=p12.script(spec),
                    calls=log,
                    says=spec.lines,
                )
                assert len(season.first_ms) == spec.turns, (spec.key, season.problems)
                assert not season.problems, (spec.key, season.problems)
                _check_traces(season, scenario, per_tally)
                # At least one render per primary per turn.
                assert seen["calls"] >= len(spec.lines) * spec.primaries, (spec.key, seen)
                found[spec.key] = {
                    "turns": len(spec.lines),
                    "primaries": spec.primaries,
                    **_estimated(seen["calls"], seen["chars"]),
                }
        assert "send" not in vars(epistrel.models)
    calls = sum(e["model_calls"] for e in found.values())
    chars = sum(e["prompt_chars"] for e in found.values())
    estimate = {
        "scenarios": len(found),
        "turns": sum(e["turns"] for e in found.values()),
        "early_delivery": early,
        **_estimated(calls, chars),
        "basis": BASIS,
    }
    for key, each in found.items():
        print(f"[p-12 scenarios estimate] {key}: {json.dumps(each)}", flush=True)
    print(f"[p-12 scenarios estimate] total: {json.dumps(estimate)}", flush=True)
    if specs == p12.SCENARIOS:
        assert estimate["usd"] < MAX_USD, estimate


def _scenarios_page(found: dict[str, Any], seasons: dict[str, Season]) -> str:
    """``p_12_haiku_scenarios.md``: per scenario and pooled, then each scenario's breakdown."""
    setup = found["setup"]
    lines = [
        f"# P-12 scenarios on {setup['model']}: {found['measured_at']}",
        "",
        f"Profile `{setup['profile']}`, `delivery: progressive`, `early_delivery: "
        f"{setup['early_delivery']}`, 1 warm-up turn then the "
        "measured turns per scenario; embeddings on the stub. Percentiles are nearest-rank. "
        f"NFR-PERF-9 (p50 ≤ {BOUND_MS} ms) is judged on the pooled p50 excluding the stress case.",
        "",
        "| Scenario | Primaries | Turns | First delivery p50 / p90 (ms) | Total p50 (ms) "
        "| Leads delivered | Input tokens | Output tokens | USD | Problems |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for row in found["scenarios"]:
        first = row["season"]["first_delivery_ms"]
        total = row["season"]["total_ms"]
        label = f"{row['key']} (stress)" if row["stress"] else row["key"]
        lines.append(
            f"| {label} | {row['primaries']} | {row['season']['turns']} "
            f"| {first and first['p50']} / {first and first['p90']} | {total and total['p50']} "
            f"| {row['season']['leads']['delivered']} / {row['season']['leads']['turns']} "
            f"| {row['tokens']['input']:.0f} | {row['tokens']['output']:.0f} | {row['usd']} "
            f"| {len(row['season']['problems'])} |"
        )
    for name, label in (("pooled", "all"), ("pooled_excluding_stress", "excluding stress")):
        pooled = found[name]
        lines.append(
            f"| **pooled, {label}** | — | {pooled and pooled['turns']} "
            f"| **{pooled and pooled['p50']}** / {pooled and pooled['p90']} | — | — | — | — | — "
            "| — |"
        )
    tokens = found["tokens"]
    skipped = found["skipped"]
    lines += [
        "",
        f"Tokens {tokens['input']:.0f} in, {tokens['output']:.0f} out; USD {found['usd']}. "
        f"NFR-PERF-9: {found['bound']['verdict']}."
        + (f" Not played (spend cap): {', '.join(skipped)}." if skipped else ""),
        *_stream_table(found),
        "",
        "## Calls before the first delivery (#1137)",
        "",
        "Times are ms from the request; `…`: still running at the first delivery. Labels are "
        "`stage:purpose(speaker)`.",
    ]
    for key, season in seasons.items():
        lines += ["", f"### {key}", "", breakdown(season.traces)]
    return "\n".join(lines)


def _stream_line(figures: dict[str, Any] | None) -> str:
    """#1177: one line of stream figures (``_stream_figures``), or that there are none."""
    if figures is None:
        return "No turn streamed its first render (`early_delivery` is not `stream`)."
    beat, token = figures["first_beat_ms"], figures["ttft_ms"]
    return (
        f"First beat p50 / p90 {beat and beat['p50']} / {beat and beat['p90']} ms, first token "
        f"p50 {token and token['p50']} ms, over {figures['turns']} turns; stream outcomes "
        f"{figures['outcomes']}."
    )


def _stream_table(found: dict[str, Any]) -> list[str]:
    """#1177: the scenarios page's stream figures, per scenario and pooled (none under
    ``lead``)."""
    if found.get("stream_pooled") is None:
        return ["", _stream_line(None)]
    lines = [
        "",
        "### The streamed first render (#1177)",
        "",
        "Times from the request's acceptance, as the first delivery's.",
        "",
        "| Scenario | Turns | Stream outcomes | First token p50 (ms) | First beat p50 / p90 (ms) "
        "| First delivery p50 (ms) |",
        "|---|---|---|---|---|---|",
    ]

    def row(label: str, figures: dict[str, Any] | None, first: Any) -> str:
        if figures is None:
            return f"| {label} | 0 | — | — | — | {first} |"
        beat, token = figures["first_beat_ms"], figures["ttft_ms"]
        return (
            f"| {label} | {figures['turns']} | {figures['outcomes']} | {token and token['p50']} "
            f"| {beat and beat['p50']} / {beat and beat['p90']} | {first} |"
        )

    for each in found["scenarios"]:
        first = each["season"]["first_delivery_ms"]
        label = f"{each['key']} (stress)" if each["stress"] else each["key"]
        lines.append(row(label, each["season"]["stream"], first and first["p50"]))
    for name, label in (("", "all"), ("_excluding_stress", "excluding stress")):
        pooled = found[f"pooled{name}"]
        lines.append(
            row(f"**pooled, {label}**", found[f"stream_pooled{name}"], pooled and pooled["p50"])
        )
    return lines


def _scenarios_document(
    *,
    benchmark: str,
    host: dict[str, Any],
    model: str,
    base_url: str,
    early: str,
    specs: Sequence[p12.Spec],
    seasons: dict[str, Season],
    rows: list[dict[str, Any]],
    tokens: dict[str, float],
    usd: float,
    skipped: list[str],
) -> dict[str, Any]:
    """The scenarios run's report (the paid run's, and #1177's dry run's): per scenario, and
    the first delivery (and under ``stream`` the first beat and first token) pooled over every
    measured turn and without the stress case, NFR-PERF-9's figure."""
    stress = {s.key for s in specs if s.stress}
    ordinary = [v for k, v in seasons.items() if k not in stress]
    pooled = _pooled(ordinary)
    verdict = None if pooled is None else ("meets" if pooled["p50"] <= BOUND_MS else "miss")
    return {
        "benchmark": benchmark,
        "host": host,
        "setup": {
            "model": model,
            "base_url": base_url,
            "profile": PROFILE,
            "delivery": "progressive",
            "early_delivery": early,
            "warmup_turns": 1,
            "embeddings": "stub",
            "scenarios": [s.key for s in specs],
            "stress": sorted(stress),
        },
        "scenarios": rows,
        "pooled": _pooled(seasons.values()),
        "pooled_excluding_stress": pooled,
        "stream_pooled": _stream_figures(seasons.values()),
        "stream_pooled_excluding_stress": _stream_figures(ordinary),
        "tokens": tokens,
        "usd": usd,
        "skipped": skipped,
        "bound": {"p50_ms": BOUND_MS, "judged_on": "pooled_excluding_stress", "verdict": verdict},
    }


def _scenario_row(spec: p12.Spec, season: Season, used: dict[str, float]) -> dict[str, Any]:
    return {
        "key": spec.key,
        "name": spec.name,
        "stress": spec.stress,
        "primaries": spec.primaries,
        "place": spec.place,
        "cast": {"player": spec.player.name, "others": [m.name for m in spec.cast]},
        "measured_turns": spec.turns,
        "tokens": used,
        "usd": round(_usd(used["input"], used["output"]), 4),
        "season": season.summary(),
    }


def _print_scenarios(found: dict[str, Any]) -> None:
    """The run's verdict line: the pooled first delivery and, under ``stream``, the first beat
    and first token (#1177), each excluding the stress case."""
    pooled = found["pooled_excluding_stress"]
    print(
        f"[p-12 scenarios] early_delivery {found['setup']['early_delivery']}: excluding stress, "
        f"first delivery p50 / p90 {pooled and pooled['p50']} / {pooled and pooled['p90']} ms "
        f"over {pooled and pooled['turns']} turns; "
        f"{_stream_line(found['stream_pooled_excluding_stress'])} "
        f"NFR-PERF-9 {found['bound']['verdict']}; USD {found['usd']}",
        flush=True,
    )


@pytest.mark.live_model
@pytest.mark.part("M12", "NFR-PERF-9")
async def test_p_12__haiku_scenarios(
    live_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring. Paid: run only by hand, under the owner's dollar cap."""

    target = live_target()
    specs = p12.selected()
    cap = _env_float(MAX_USD_VAR, MAX_USD)
    early = _early()
    before = _tokens()

    def spent() -> float:
        now = _tokens()
        return _usd(now["input"] - before["input"], now["output"] - before["output"])

    seasons: dict[str, Season] = {}
    rows: list[dict[str, Any]] = []
    skipped: list[str] = []
    async with respond_client(live_settings, engine) as (client, epistrel):
        await _use_live(engine, epistrel.models, target)
        log = CallLog()
        with log.install(epistrel.models):
            for spec in specs:
                if spent() >= cap:
                    skipped.append(spec.key)
                    continue
                start = _tokens()
                scenario = await _spec_scenario(client, engine, spec, "progressive", early)
                season = await _season(
                    client,
                    engine,
                    scenario,
                    "progressive",
                    spec.turns,
                    stub=None,
                    strict=False,
                    stop=lambda: spent() >= cap,
                    calls=log,
                    says=spec.lines,
                )
                end = _tokens()
                used = {k: end[k] - start[k] for k in end}
                seasons[spec.key] = season
                rows.append(_scenario_row(spec, season, used))
    after = _tokens()
    document = _scenarios_document(
        benchmark="P-12 time to first delivery over several scenarios, paid (#1137)",
        host=host_info(await server_info(engine)),
        model=target.model,
        base_url=target.base_url,
        early=early,
        specs=specs,
        seasons=seasons,
        rows=rows,
        tokens={k: after[k] - before[k] for k in after},
        usd=round(spent(), 4),
        skipped=skipped,
    )
    name = f"p_12_haiku_scenarios{_suffix(early)}"
    found = json.loads(record(name, document).read_text())
    (RESULT_DIR / f"{name}.md").write_text(_scenarios_page(found, seasons))
    _print_scenarios(found)
    assert any(s.first_ms for s in seasons.values()), {k: s.problems for k, s in seasons.items()}


# -- #1177: the scenarios run's dry run on the stub ------------------------------------------------


async def _dry_run(
    settings: Settings,
    engine: AsyncEngine,
    early: str,
    *,
    keys: Sequence[str] = DRY_RUN_SCENARIOS,
    overrides: dict[str, Any] | None = None,
    label: str = "",
) -> tuple[dict[str, Any], dict[str, Season]]:
    """The scenarios ``keys`` through the paid run's harness on the stub at 0 s under
    ``early`` (each story given ``overrides`` of its preset's dials, when any): its document (as
    recorded, ``p_12_scenarios_dry_run[_<early>][_<label>]``) and its seasons."""
    specs = tuple(s for s in p12.SCENARIOS if s.key in keys)
    seasons: dict[str, Season] = {}
    rows: list[dict[str, Any]] = []
    async with respond_client(settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        log = CallLog()
        with log.install(epistrel.models):
            for spec in specs:
                scenario = await _spec_scenario(client, engine, spec, "progressive", early)
                if overrides:
                    await override(client, scenario.story_id, overrides)
                season = await _season(
                    client,
                    engine,
                    scenario,
                    "progressive",
                    spec.turns,
                    stub=stub,
                    script=p12.script(spec),
                    calls=log,
                    says=spec.lines,
                )
                seasons[spec.key] = season
                rows.append(_scenario_row(spec, season, {"input": 0.0, "output": 0.0}))
    document = _scenarios_document(
        benchmark="P-12 scenarios, dry run on the stub (#1177)",
        host=host_info(await server_info(engine)),
        model="stub",
        base_url="stub",
        early=early,
        specs=specs,
        seasons=seasons,
        rows=rows,
        tokens={"input": 0.0, "output": 0.0},
        usd=0.0,
        skipped=[],
    )
    name = f"p_12_scenarios_dry_run{_suffix(early)}{f'_{label}' if label else ''}"
    found = json.loads(record(name, document).read_text())
    (RESULT_DIR / f"{name}.md").write_text(_scenarios_page(found, seasons))
    _print_scenarios(found)
    return found, seasons


UNDECLARED = {"commitment": {"salience": "rules_and_model"}}
"""#1177's dry run: the Interactive preset with salience not declared by the render, a story
override (its renders then have no render-level ``characters`` after the beats)."""


@pytest.mark.part("M12", "NFR-PERF-9")
async def test_p_12__scenarios_dry_run(
    estimate_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    # As the Interactive preset plays it: its renders declare salience (ADR-233), whose
    # render-level ``characters`` come after the beats, so the first render is not asked to
    # stream (#1174) and every turn is ``lead``'s: no stream outcome, no times.
    found, seasons = await _dry_run(estimate_settings, engine, progressive.STREAM)
    assert found["setup"]["early_delivery"] == progressive.STREAM
    for key, season in seasons.items():
        assert season.first_ms, (key, season.problems)
        assert season.streams == [None] * len(season.first_ms), (key, season.streams)
        for trace in season.traces:
            lead = trace.report["multi"]["lead"]
            assert (lead["mode"], lead["stream"]) == (progressive.LEAD, None), lead
            assert (lead["first_beat_ms"], lead["ttft_ms"]) == (None, None), lead
    pooled = found["stream_pooled_excluding_stress"]
    assert pooled["outcomes"] == {"none": pooled["turns"]}, pooled
    assert (pooled["first_beat_ms"], pooled["ttft_ms"]) == (None, None), pooled

    # With salience not declared, every first render streams.
    found, seasons = await _dry_run(
        estimate_settings,
        engine,
        progressive.STREAM,
        keys=STREAMING_SCENARIOS,
        overrides=UNDECLARED,
        label="undeclared",
    )
    for key, season in seasons.items():
        assert season.first_ms, (key, season.problems)
        assert set(season.streams) == {"used"}, (key, season.streams)
        assert len(season.streams) == len(season.first_ms), key
        for trace in season.traces:
            lead = trace.report["multi"]["lead"]
            assert (lead["mode"], lead["stream"]) == (progressive.STREAM, "used"), lead
            assert 0 <= lead["ttft_ms"] <= lead["first_beat_ms"] <= trace.first_ms, lead
        figures = season.stream_summary()
        assert figures is not None
        assert figures["first_beat_ms"]["turns"] == len(season.first_ms), figures
    ordinary = [k for k in STREAMING_SCENARIOS if k != p12.GALA.key]
    pooled = found["stream_pooled_excluding_stress"]
    assert pooled["turns"] == sum(len(seasons[k].first_ms) for k in ordinary), pooled
    assert found["stream_pooled"]["turns"] == pooled["turns"] + len(seasons["gala"].first_ms)
    assert pooled["outcomes"] == {"used": pooled["turns"]}
    page = (RESULT_DIR / "p_12_scenarios_dry_run_stream_undeclared.md").read_text()
    assert "The streamed first render (#1177)" in page
    assert "**pooled, excluding stress**" in page

    # The complement: under ``lead`` the harness records no stream figures.
    found, seasons = await _dry_run(estimate_settings, engine, progressive.LEAD)
    assert all(not s.streams for s in seasons.values())
    assert found["stream_pooled"] is None
    assert found["stream_pooled_excluding_stress"] is None
    assert all(r["season"]["stream"] is None for r in found["scenarios"])
