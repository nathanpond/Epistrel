"""#1117 (ADR-240): the stub-latency benchmark (#1105) of next-speaker speculation: the gap
between speakers in the three-primary scenario, ``speculate = off`` against ``on``.

Both runs play ``tests/perf/stub_latency_support.py``'s three-addressed scenario under the
Interactive preset with ``delivery = progressive`` (each primary settles, and could be
delivered, in turn; ``progressive.observe_settles``), each character's render scripted with a
line of its own so no primary's beats are repaired and every speculation can be adopted. The
stub sleeps on every call. The **gap** is the time from one primary's settle to the next one's,
averaged over the measured turns; under ``off`` it is the earlier primary's check and repair
plus the next one's render, under ``on`` the next one's render already ran during that check.
The earlier primaries' lines name another present character no claim covers, so their checks
make an extraction call (ADR-248, ADR-250; asserted): a line whose check is engine work alone
leaves speculation nothing to overlap (round 27's finding, #1137).
The report goes to ``build/perf/stub_latency_speculation.{json,md}``. PR CI runs it in the
``scenario-perf`` shard (``perf_smoke``) at ``DEFAULT_TURNS`` turns and ``STUB_LATENCY_S``; a
local run asks for more:

    EPISTREL_TEST_LATENCY_TURNS=8 EPISTREL_TEST_LATENCY_STUB_S=1.5 \\
        uv run pytest tests/perf/test_speculation_latency.py -s

The gaps are reported, not asserted (#1190): on the stub speculation narrows the mean gap by
about 5-10 % (``docs/perf.md``), inside a shared runner's run-to-run noise (one CI run measured
one speaker's gap 900 ms wider under ``on``), so a strict ``on < off``, a median over a few
turns or a margin either flakes or admits a regression. What is asserted is the mechanism,
which load does not change: under ``on`` each turn starts a speculation for every later primary
and adopts every one, the earlier checks make the model call it overlaps, and the turns make
the same render calls (complement: ``off`` starts no speculation). NFR-PERF-9 is judged by P-12
on the reference model, not here.
"""

from __future__ import annotations

import json
import os
import time
from itertools import pairwise
from statistics import mean
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator.models.stub import StubAdapter
from epistrel.orchestrator.structured import progressive
from tests import multi_support as ms
from tests.auth_support import auth_settings
from tests.perf import stub_latency_support as sl
from tests.perf.scale_support import RESULT_DIR, host_info, record, server_info
from tests.respond_support import respond_client
from tests.story_support import WRITE
from tests.structured_turn_support import beat, turn_report

TURNS_VAR = "EPISTREL_TEST_LATENCY_TURNS"
STUB_VAR = "EPISTREL_TEST_LATENCY_STUB_S"
STUB_LATENCY_S = 1.0
PRIMARIES = 3
PROFILE = "interactive"
LINES = {
    # The earlier primaries name another present character that no claim covers, so each check
    # makes an extraction call (ADR-248, ADR-250) for the next render to overlap; the stub's
    # extraction finds nothing, so nothing is repaired and the speculation is adopted.
    "Ada": "Ask Corin, he was by the fountain all evening.",
    "Brann": "Ask Ada, not me.",
    "Corin": "Someone moved the portrait before midnight.",
}


def _stub_latency_s() -> float:
    return float(os.environ.get(STUB_VAR, str(STUB_LATENCY_S)))


@pytest.fixture
def latency_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub", stub_latency_s=_stub_latency_s())


def _lines(stub: StubAdapter) -> None:
    for name, line in LINES.items():
        ms.renders_for(stub, name, ms.render(beat("say", line, intent="sincere")))


async def _measure(
    client: Any, engine: AsyncEngine, stub: StubAdapter, speculate: str, turns: int
) -> dict[str, Any]:
    scenario = await sl.build(client, engine, PRIMARIES, PROFILE)
    answer = await client.patch(
        f"/stories/{scenario.story_id}/settings",
        json={"delivery": "progressive", "speculate": speculate},
        headers=WRITE,
    )
    assert answer.status_code == 200, answer.text
    settles: dict[str, list[float]] = {}

    def observe(operation_id: str, part: progressive.Part) -> None:
        del part
        settles.setdefault(operation_id, []).append(time.perf_counter())

    gaps: list[list[float]] = []
    walls: list[float] = []
    reports: list[dict[str, Any]] = []
    renders: list[int] = []
    extractions: list[int] = []
    _lines(stub)
    await sl.play(client, scenario)  # warm-up
    with progressive.observe_settles(observe):
        for _ in range(turns):
            stub.reset()
            _lines(stub)
            settles.clear()
            started = time.perf_counter()
            await sl.play(client, scenario)
            walls.append((time.perf_counter() - started) * 1000)
            (times,) = settles.values()
            gaps.append([(b - a) * 1000 for a, b in pairwise(times)])
            renders.append(sl.renders(stub))
            extractions.append(sum(1 for c in stub.calls if c.purpose == "extraction_backstop"))
            reports.append((await turn_report(engine, scenario.story_id))["multi"])
    return {
        "speculate": speculate,
        "turns": turns,
        "gap_ms": {
            "mean": round(mean(g for turn in gaps for g in turn), 1),
            "by_speaker": [round(mean(turn[i] for turn in gaps), 1) for i in range(PRIMARIES - 1)],
        },
        "wall_ms": {"mean": round(mean(walls), 1)},
        "renders_per_turn": round(mean(renders), 2),
        "extractions": extractions,
        "speculation": [r.get("speculation") for r in reports],
    }


@pytest.mark.perf_smoke
async def test_speculation_narrows_the_gap_between_speakers(
    latency_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring."""
    turns = int(os.environ.get(TURNS_VAR, str(sl.DEFAULT_TURNS)))
    stub_latency_s = _stub_latency_s()
    async with respond_client(latency_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        found = {s: await _measure(client, engine, stub, s, turns) for s in ("off", "on")}
    off, on = found["off"], found["on"]
    print(f"[stub-latency speculation] {json.dumps(found)}", flush=True)
    document = {
        "benchmark": "stub-latency next-speaker speculation (#1117)",
        "host": host_info(await server_info(engine)),
        "setup": {
            "stub_latency_s": stub_latency_s,
            "measured_turns": turns,
            "primaries": PRIMARIES,
            "profile": PROFILE,
            "delivery": "progressive",
        },
        "runs": found,
    }
    json.loads(record("stub_latency_speculation", document).read_text())
    (RESULT_DIR / "stub_latency_speculation.md").write_text(
        "| speculate | mean gap ms | gap by speaker ms | wall ms | renders/turn |\n"
        "|---|---|---|---|---|\n"
        + "".join(
            f"| {r['speculate']} | {r['gap_ms']['mean']} | {r['gap_ms']['by_speaker']} | "
            f"{r['wall_ms']['mean']} | {r['renders_per_turn']} |\n"
            for r in (off, on)
        )
    )
    assert all(s is None for s in off["speculation"])
    for report in on["speculation"]:
        assert report["started"] == PRIMARIES - 1, report
        assert report["adopted"] == report["started"], report
    assert on["renders_per_turn"] == off["renders_per_turn"] == PRIMARIES
    # The premise: every earlier primary's check makes a model call the next render can overlap.
    assert min(off["extractions"] + on["extractions"]) >= PRIMARIES - 1, (off, on)
    # #1190: the gaps are in the report only (see the module docstring).
