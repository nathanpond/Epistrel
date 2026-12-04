"""The stub-latency benchmark (#1105): turn wall time, calls by purpose and ms by stage for a
one-primary and a three-primary SocialGambit-like turn, with the stub sleeping on every call
(``tests/perf/stub_latency_support.py`` has the scenario and the report).

It runs in PR CI's ``scenario-perf`` shard (``perf_smoke``: the stub adapter, no network, no
wall-clock bound asserted) at ``DEFAULT_TURNS`` turns per scenario. The report goes to
``build/perf/stub_latency.{json,md}``. A local baseline run asks for more turns, and a latency
story compares profiles:

    EPISTREL_TEST_LATENCY_TURNS=8 EPISTREL_TEST_LATENCY_PROFILE=full \\
    EPISTREL_TEST_LATENCY_STUB_S=1.5 EPISTREL_TEST_PERF_HOST=local-mac \\
        uv run pytest tests/perf/test_stub_latency.py -s

The baseline is quoted in ``docs/perf.md`` ("Stub-latency baseline").
"""

from __future__ import annotations

import json
import os

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator.structured.eval_hooks import STAGES
from tests.auth_support import auth_settings
from tests.perf import stub_latency_support as sl
from tests.perf.scale_support import RESULT_DIR, host_info, record, server_info
from tests.respond_support import respond_client

TURNS_VAR = "EPISTREL_TEST_LATENCY_TURNS"
PROFILE_VAR = "EPISTREL_TEST_LATENCY_PROFILE"
STUB_VAR = "EPISTREL_TEST_LATENCY_STUB_S"


def _stub_latency_s() -> float:
    return float(os.environ.get(STUB_VAR, str(sl.DEFAULT_STUB_LATENCY_S)))


@pytest.fixture
def latency_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub", stub_latency_s=_stub_latency_s())


@pytest.mark.perf_smoke
async def test_stub_latency_benchmark(
    latency_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """Both scenarios play their turns under the profile asked for and the report has every
    field: wall p50/p95, calls by purpose, ms by stage, and the time to each delivery (``None``
    until progressive delivery exists).

    Sanity asserted: a three-primary turn makes more generation calls, and renders more
    characters, than a one-primary turn. Complement asserted: the one-primary turn renders
    exactly one character, so the addressed list bounds the renders."""
    turns = int(os.environ.get(TURNS_VAR, str(sl.DEFAULT_TURNS)))
    profile = os.environ.get(PROFILE_VAR, sl.DEFAULT_PROFILE)
    stub_latency_s = _stub_latency_s()
    measured: list[sl.Measured] = []
    async with respond_client(latency_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        assert stub.latency_s == stub_latency_s
        for primaries in sl.SCENARIOS:
            scenario = await sl.build(client, engine, primaries, profile)
            measured.append(await sl.measure(client, stub, scenario, turns=turns))
            print(f"[stub-latency] {primaries} primaries: {measured[-1].wall_ms}", flush=True)
    found = sl.document(
        measured,
        profile=profile,
        stub_latency_s=stub_latency_s,
        host=host_info(await server_info(engine)),
    )
    found = json.loads(record("stub_latency", found).read_text())
    (RESULT_DIR / "stub_latency.md").write_text(sl.page(found))

    one, three = measured
    assert [m.primaries for m in measured] == list(sl.SCENARIOS)
    for m in measured:
        assert m.turns == turns == len(m.samples_ms) == len(m.calls_per_turn)
        assert m.wall_ms["p50"] <= m.wall_ms["p95"]
        assert set(m.latency_ms_by_stage) == set(STAGES)
        assert m.time_to_delivery_ms is None
        assert m.model_calls_by_purpose.get("generation", 0) >= 1
    for scenario in found["scenarios"]:
        assert {"wall_ms", "model_calls_by_purpose", "latency_ms_by_stage"} <= set(scenario)
        assert "time_to_delivery_ms" in scenario
    assert one.renders_per_turn == 1
    assert three.renders_per_turn == 3
    assert three.generation_calls() > one.generation_calls()
