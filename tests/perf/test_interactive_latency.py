"""#1109: the stub-latency benchmark (#1105) compares the Interactive preset with Full: the
per-primary ``detection`` stage under Interactive (gated extraction, declared salience) is at
least 50 % below Full's (extraction ``always``, ``rules_and_model`` salience).

Both profiles play the same scenarios (``tests/perf/stub_latency_support.py``: one and three
addressed primaries, per-character renders, the stub sleeping on every call). The report goes to
``build/perf/stub_latency_interactive.{json,md}``. PR CI runs it in the ``scenario-perf`` shard
(``perf_smoke``) at ``DEFAULT_TURNS`` turns and ``STUB_LATENCY_S``; a local run asks for more:

    EPISTREL_TEST_LATENCY_TURNS=8 EPISTREL_TEST_LATENCY_STUB_S=1.5 \\
    EPISTREL_TEST_PERF_HOST=local-mac \\
        uv run pytest tests/perf/test_interactive_latency.py -s

The figures of record are quoted in ``docs/perf.md`` ("Stub-latency baseline").

The comparison is relative (one profile's stage against the other's on the same host and stub),
never a wall-clock bound. Complement asserted: Full's detection stage makes its two calls per
primary (one ``extraction_backstop``, one ``salience_detection``), so the saving is the two
modes' and not an empty stage; and both profiles render the same characters.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator.models.stub import StubAdapter
from tests.auth_support import auth_settings
from tests.perf import stub_latency_support as sl
from tests.perf.scale_support import RESULT_DIR, host_info, record, server_info
from tests.respond_support import respond_client

TURNS_VAR = "EPISTREL_TEST_LATENCY_TURNS"
STUB_VAR = "EPISTREL_TEST_LATENCY_STUB_S"
STUB_LATENCY_S = 0.3
"""PR CI's stub latency: enough that a call's sleep dwarfs the engine's own time per stage."""
PROFILES = ("full", "interactive")
STAGE = "detection"
PURPOSES = ("extraction_backstop", "salience_detection")
REDUCTION = 0.5
"""#1109's acceptance: Interactive's per-primary detection at most half of Full's."""


def _stub_latency_s() -> float:
    return float(os.environ.get(STUB_VAR, str(STUB_LATENCY_S)))


@pytest.fixture
def latency_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub", stub_latency_s=_stub_latency_s())


VARIANTS: dict[str, Callable[[StubAdapter], None] | None] = {
    "complete": sl.complete_renders,
    "stub": None,
}
"""``complete``: every character render declares its ``say`` and ``do`` propositions
(``sl.COMPLETE_RENDER``), as a render that follows the beat contract does; the acceptance
applies here. ``stub``: the stub's default render, which declares nothing, so ``gated``
extraction reads every ``say`` and ``do`` (an incomplete parse) and only the salience call is
saved; reported, and asserted only to be below Full."""


@pytest.mark.perf_smoke
async def test_interactive_detection_is_at_least_half_below_full(
    latency_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """With complete renders, Interactive's mean ``detection`` ms per primary is at most half of
    Full's in both scenarios, and Full's detection stage makes one extraction and one salience
    call per primary. With the stub's default renders it is still below Full's."""
    turns = int(os.environ.get(TURNS_VAR, str(sl.DEFAULT_TURNS)))
    stub_latency_s = _stub_latency_s()
    found: dict[str, dict[str, list[sl.Measured]]] = {}
    async with respond_client(latency_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        for variant, prepare in VARIANTS.items():
            found[variant] = {}
            for profile in PROFILES:
                found[variant][profile] = []
                for primaries in sl.SCENARIOS:
                    scenario = await sl.build(client, engine, primaries, profile)
                    measured = await sl.measure(
                        client, stub, scenario, turns=turns, prepare=prepare
                    )
                    found[variant][profile].append(measured)
                    print(
                        f"[stub-latency] {variant} {profile} {primaries} primaries: "
                        f"{measured.wall_ms}, {STAGE} per primary "
                        f"{sl.per_primary(measured, STAGE):.1f} ms",
                        flush=True,
                    )
            stub.reset()
    document = {
        "benchmark": "stub-latency profile comparison (#1109)",
        "host": host_info(await server_info(engine)),
        "setup": {"stub_latency_s": stub_latency_s, "measured_turns": turns, "stage": STAGE},
        "variants": {
            variant: {name: [m.as_dict() for m in ms] for name, ms in by_profile.items()}
            for variant, by_profile in found.items()
        },
        "per_primary_ms": {
            variant: {
                name: {str(m.primaries): round(sl.per_primary(m, STAGE), 1) for m in ms}
                for name, ms in by_profile.items()
            }
            for variant, by_profile in found.items()
        },
    }
    json.loads(record("stub_latency_interactive", document).read_text())
    (RESULT_DIR / "stub_latency_interactive.md").write_text(
        "\n".join(
            f"## Renders: {variant}\n\n"
            + sl.comparison_page(
                by_profile, stage=STAGE, purposes=PURPOSES, stub_latency_s=stub_latency_s
            )
            for variant, by_profile in found.items()
        )
    )

    for variant, by_profile in found.items():
        for full, interactive in zip(by_profile["full"], by_profile["interactive"], strict=True):
            figures = (variant, full.primaries)
            fast, slow = sl.per_primary(interactive, STAGE), sl.per_primary(full, STAGE)
            assert full.primaries == interactive.primaries
            assert full.renders_per_turn == interactive.renders_per_turn == full.primaries
            for purpose in PURPOSES:
                assert sl.calls_per_primary(full, purpose) >= 1, (purpose, *figures)
            assert slow >= stub_latency_s * 1000, (figures, full.latency_ms_by_stage)
            assert sl.calls_per_primary(interactive, "salience_detection") == 0, figures
            assert fast < slow, (figures, fast, slow)
            if variant == "complete":
                assert fast <= REDUCTION * slow, (figures, fast, slow)
