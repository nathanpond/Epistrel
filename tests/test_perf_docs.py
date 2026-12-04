"""The weekly perf run's page renderer (``epistrel.tools.perf_docs``) and P-10's report
(``epistrel.tools.capacity``), without a database (#153)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from epistrel.tools import capacity, perf_docs

HOST = {
    "host": "github-runner",
    "platform": "Linux-6.8-x86_64",
    "vcpus": 4,
    "ram_gb": 15.6,
    "runner_image": "ubuntu24 20261012.1",
    "sha": "0123456789abcdef",
    "postgres": "16.15 (Debian)",
    "pgvector": "0.8.7",
    "shared_buffers": "128MB",
    "maintenance_work_mem": "64MB",
}


def _q(p95: float) -> dict[str, float]:
    return {"p50": p95 / 2, "p95": p95, "p99": p95 * 1.2, "max": p95 * 1.5}


def _results(tmp: Path, *, p01: float = 90.0, p02: float = 12.0) -> Path:
    results = tmp / "perf"
    results.mkdir()
    files: dict[str, dict[str, Any]] = {
        "p_01": {
            "measured_at": "2026-10-18T03:40:00Z",
            "queries": 500,
            "memories": 50_000,
            "events": 100_000,
            "total_ms": _q(p01),
            "stages_ms": {"resolve": _q(10.0), "vector": _q(20.0), "total": _q(p01)},
            "degraded": {},
            "host": HOST,
        },
        "p_02": {
            "measured_at": "2026-10-18T03:50:00Z",
            "claims": 2_000,
            "facts": 50_000,
            "check_ms": _q(p02),
            "verdicts": {"supported->supported": 800},
            "host": HOST,
        },
        "p_06": {
            "measured_at": "2026-10-18T04:30:00Z",
            "events": 2_000,
            "queries_per_step": 200,
            "maintenance_work_mem": "1GB",
            "points": [
                {
                    "memories": m,
                    "hnsw_build_s": m / 10_000,
                    "index_bytes": m * 4_000,
                    "vectors": m,
                    "retrieval_ms": _q(40.0 + m / 1_000),
                    "gated": m <= 50_000,
                    "within_budget": 40.0 + m / 1_000 <= 150.0,
                }
                for m in (1_000, 10_000, 50_000, 100_000)
            ],
            "host": HOST,
        },
        "p_06_retirement": {
            "measured_at": "2026-10-18T03:55:00Z",
            "vectors_ranked": 49_760,
            "ranking_ms": 300.0,
            "forced_run_ms": 420.0,
            "retired": {"covered": 500},
            "over_commit_budget": True,
            "over_single_commit_bound": False,
            "host": HOST,
        },
    }
    for name, body in files.items():
        (results / f"{name}.json").write_text(json.dumps(body))
    return results


def test_the_pages_carry_the_host_and_the_verdicts(tmp_path: Path) -> None:
    """Every table names its host as ``github-runner (not the reference host)``; the budgets
    table gives each p95 its verdict; capacity is claimed only for the measured range, with
    the 100k point reported but not gated.

    Complement asserted: a p95 over its budget reads "over budget", and the page never calls
    the runner the reference host."""
    docs = tmp_path / "docs"
    docs.mkdir()
    perf_docs.render(_results(tmp_path, p01=180.0), docs)
    perf = (docs / "perf.md").read_text()
    assert "**Host: github-runner (not the reference host).**" in perf
    assert perf.count("github-runner (not the reference host)") >= 6
    assert "| P-01 retrieval | NFR-PERF-1 | p95 ≤ 150 ms | 180.0 ms | **over budget** |" in perf
    assert (
        "| P-02 deterministic verify | NFR-PERF-2 | p95 ≤ 50 ms | 12.0 ms | within budget |" in perf
    )
    assert "| 49,760 | 300.0 | 420.0 |" in perf
    assert "Host: reference" not in perf
    capacity_md = (docs / "capacity.md").read_text()
    assert "claimed **only for the measured range**" in capacity_md
    assert "| 100,000 |" in capacity_md
    assert "no (reported)" in capacity_md
    assert "`maintenance_work_mem` 1GB" in capacity_md


def test_p_01_runner_target_is_a_note_row_under_the_budget(tmp_path: Path) -> None:
    """#868: P-01's result carries the owner's runner target (``runner_target_p95_ms``), and the
    budgets table shows it as a note row right under NFR-PERF-1's 150 ms row, measured by the
    run's last attempt (``attempt_p95_ms[-1]``), not its first.

    Complement asserted: a last attempt over the target reads **over target**, the 150 ms
    budget row is unchanged beside it, and a result without the key (from before #868) has no
    note row."""
    results = _results(tmp_path, p01=180.0)
    p01 = json.loads((results / "p_01.json").read_text())
    for attempts, verdict in (([260.0, 180.0], "within target"), ([180.0, 230.5], None)):
        docs = tmp_path / f"docs-{attempts[-1]}"
        docs.mkdir()
        (results / "p_01.json").write_text(
            json.dumps({**p01, "runner_target_p95_ms": 200.0, "attempt_p95_ms": attempts})
        )
        perf_docs.render(results, docs)
        lines = (docs / "perf.md").read_text().splitlines()
        budget = lines.index(
            "| P-01 retrieval | NFR-PERF-1 | p95 ≤ 150 ms | 180.0 ms | **over budget** "
            "| github-runner (not the reference host) |"
        )
        shown = verdict or "**over target**"
        assert lines[budget + 1] == (
            "| P-01 retrieval, runner target (note, #868) | not a requirement | "
            f"p95 ≤ 200 ms on github-runner | {attempts[-1]:.1f} ms | {shown} "
            "| github-runner (not the reference host) |"
        )
    (results / "p_01.json").write_text(json.dumps(p01))
    docs = tmp_path / "docs-before"
    docs.mkdir()
    perf_docs.render(results, docs)
    assert "runner target" not in (docs / "perf.md").read_text()


def test_p_01_character_pass_is_reported_beside_the_budget(tmp_path: Path) -> None:
    """#906: P-01's character pass (``character``) shows as a reported row under NFR-PERF-1's
    budget row and as its own stage table under the omniscient one, labelled with the speaker
    and its viewpoint.

    Complement asserted: the budget row still reads the omniscient pass's p95, and a result
    without the key (from before #906) has neither the row nor the table."""
    results = _results(tmp_path, p01=180.0)
    p01 = json.loads((results / "p_01.json").read_text())
    character = {
        "viewpoint": "character:01J0000000000000000000000B",
        "speaker": "Bea",
        "queries": 500,
        "total_ms": _q(120.0),
        "stages_ms": {"resolve": _q(9.0), "profiles": _q(7.5), "total": _q(120.0)},
        "degraded": {},
        "empty_results": 0,
    }
    (results / "p_01.json").write_text(json.dumps({**p01, "character": character}))
    docs = tmp_path / "docs"
    docs.mkdir()
    perf_docs.render(results, docs)
    page = (docs / "perf.md").read_text()
    lines = page.splitlines()
    budget = lines.index(
        "| P-01 retrieval | NFR-PERF-1 | p95 ≤ 150 ms | 180.0 ms | **over budget** "
        "| github-runner (not the reference host) |"
    )
    assert lines[budget + 1] == (
        "| P-01 retrieval, as Bea's message (#906) | NFR-PERF-1 | reported, not gated | "
        "120.0 ms | reported | github-runner (not the reference host) |"
    )
    section = lines.index("### As a character's message (#906)")
    assert lines.index("## P-01: retrieval latency by stage (NFR-PERF-1)") < section
    assert "`character:01J0000000000000000000000B`" in lines[section + 2]
    assert "| profiles | 3.8 | 7.5 | 9.0 | 11.2 |" in lines[section:]
    (results / "p_01.json").write_text(json.dumps(p01))
    before = tmp_path / "docs-before"
    before.mkdir()
    perf_docs.render(results, before)
    assert "#906" not in (before / "perf.md").read_text()


def _rows(page: str) -> dict[str, str]:
    """capacity.md's rows by their memories cell, as ``Gated | Within`` cells."""
    rows = [
        line.split(" | ") for line in page.splitlines() if line[:1] == "|" and line[2:3].isdigit()
    ]
    return {r[0].lstrip("| "): " | ".join(r[-2:]).rstrip(" |") for r in rows}


def test_capacity_gated_column_follows_the_host_class(tmp_path: Path) -> None:
    """#793 (ADR-190): capacity.md reads a step as gated only when the run's host class is
    ``reference``. On another host, or in a result from before #793 with no host class, every
    step reads "no (reported)", and the page says the runner's figures are reported, not gated.

    Complement asserted: on the reference host the steps up to 50k read "yes" and the 100k step
    "no (reported)", and a miss still reads **no** in the "Within 150 ms" column on either."""
    results = _results(tmp_path)
    body = json.loads((results / "p_06.json").read_text())
    body["points"][0]["within_budget"] = False
    pages: dict[str, str] = {}
    for cls in ("reference", "other", None):
        body["host"] = {**HOST, "host_class": cls} if cls else HOST
        (results / "p_06.json").write_text(json.dumps(body))
        pages[str(cls)] = perf_docs.capacity_page(perf_docs.load(results))
    assert _rows(pages["reference"]) == {
        "1,000": "yes | **no**",
        "10,000": "yes | yes",
        "50,000": "yes | yes",
        "100,000": "no (reported) | yes",
    }
    reported = {
        "1,000": "no (reported) | **no**",
        "10,000": "no (reported) | yes",
        "50,000": "no (reported) | yes",
        "100,000": "no (reported) | yes",
    }
    assert _rows(pages["other"]) == reported
    assert _rows(pages["None"]) == reported
    intro = pages["other"].split("**Host:")[0]
    assert "gated only on the reference host (ADR-190)" in intro
    assert "reported, not gated" in intro
    assert "gated up to ~50k" not in intro


def test_misses_lists_each_budget_the_run_missed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """#793: ``--misses`` prints one ``MISS <result> <metric> p95=<x> budget=<y>`` line per
    budget a result records as missed, P-06's points each on their own, for perf.yml's weekly
    summary, and writes no page.

    Complement asserted: results within their budgets print nothing, and a missing result
    prints ``NOT MEASURED`` rather than nothing."""
    results = _results(tmp_path, p01=290.3)
    p01 = json.loads((results / "p_01.json").read_text())
    (results / "p_01.json").write_text(
        json.dumps({**p01, "budget_p95_ms": 150.0, "within_budget": False})
    )
    p02 = json.loads((results / "p_02.json").read_text())
    (results / "p_02.json").write_text(
        json.dumps({**p02, "budget_p95_ms": 50.0, "within_budget": True})
    )
    p06 = json.loads((results / "p_06.json").read_text())
    p06["points"][-1]["within_budget"] = False
    (results / "p_06.json").write_text(json.dumps({**p06, "budget_p95_ms": 150.0}))
    known = {"budget_p95_ms": 50.0, "within_budget": True, "check_ms": _q(20.0)}
    (results / "p_02_could_have_known.json").write_text(json.dumps(known))

    assert perf_docs.main(["--misses", "--results", str(results)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "MISS p_01 total_ms p95=290.3 budget=150.0",
        "MISS p_06 retrieval_ms@100000 p95=140.0 budget=150.0",
    ]
    assert not (tmp_path / "docs").exists()

    (results / "p_01.json").write_text(json.dumps({**p01, "within_budget": True}))
    p06["points"][-1]["within_budget"] = True
    (results / "p_06.json").write_text(json.dumps(p06))
    assert perf_docs.misses(perf_docs.load(results)) == []
    (results / "p_02.json").unlink()
    assert perf_docs.misses(perf_docs.load(results)) == ["NOT MEASURED p_02"]


def test_history_keeps_every_run(tmp_path: Path) -> None:
    """Each render appends one history row and keeps the earlier ones, oldest first.

    Complement asserted: with no results at all the page says *not measured in this run* and
    adds no row."""
    docs = tmp_path / "docs"
    docs.mkdir()
    results = _results(tmp_path)
    perf_docs.render(results, docs)
    perf_docs.render(results, docs)
    rows = perf_docs.history_rows((docs / "perf.md").read_text())
    assert len(rows) == 2
    assert rows[0].startswith(
        "| 2026-10-18 | 0123456789ab | github-runner (not the reference host) |"
    )
    empty = tmp_path / "none"
    empty.mkdir()
    perf_docs.render(empty, docs)
    page = (docs / "perf.md").read_text()
    assert len(perf_docs.history_rows(page)) == 2
    assert perf_docs.NOT_MEASURED in page


def test_the_stub_latency_baseline_survives_a_render(tmp_path: Path) -> None:
    """#1105: the hand-recorded stub-latency baseline block is carried over unchanged by every
    render, before the history.

    Complement asserted: a page without the block gains none."""
    docs = tmp_path / "docs"
    docs.mkdir()
    results = _results(tmp_path)
    perf_docs.render(results, docs)
    assert perf_docs.BASELINE_START not in (docs / "perf.md").read_text()
    block = "\n".join(
        [
            perf_docs.BASELINE_START,
            "## Stub-latency baseline (#1105)",
            "",
            "| Primaries | Wall p50 (ms) |",
            "|---|---|",
            "| 3 | 20000 |",
            perf_docs.BASELINE_END,
        ]
    )
    page = (docs / "perf.md").read_text().replace("## History", block + "\n\n## History")
    (docs / "perf.md").write_text(page)
    perf_docs.render(results, docs)
    perf_docs.render(results, docs)
    page = (docs / "perf.md").read_text()
    assert page.count(block) == 1
    assert page.index(block) < page.index("## History")
    assert len(perf_docs.history_rows(page)) == 3


def test_the_structured_workload_is_summarised(tmp_path: Path) -> None:
    """#153: P-04's structured run (its sidecar as ``p_04_structured.json``) is summarised in
    docs/perf.md: the verdict with its host class, the aggregate criteria with the retrieval
    and verify budgets, the stories that pass, and the commit, retrieve and verify stages.

    Complement asserted: a failed budget reads **FAIL**, a run without the sidecar says *not
    measured in this run* for P-04, and the structured run alone adds no history row."""
    sidecar = {
        "info": {
            "host_class": "ci",
            "host": "Linux x86_64, 4 CPUs",
            "engine_sha": "abc123",
            "started": "2026-10-18 03:00 UTC",
            "stories": 10,
            "memories": 10_000,
            "events": 20_000,
            "interval_s": 60.0,
            "minutes": 30,
            "stub_latency_s": 2.0,
        },
        "passed": False,
        "aggregate": [
            {
                "name": "retrieval p95 (server retrieve stage)",
                "measured": "99.0% of 900",
                "bound": "≥ 95% ≤ 150 ms",
                "passed": True,
            },
            {
                "name": "deterministic verify p95 (server verify stage)",
                "measured": "80.0% of 300",
                "bound": "≥ 95% ≤ 50 ms",
                "passed": False,
            },
        ],
        "stories": [{"criteria": [{"passed": True}]}, {"criteria": [{"passed": False}]}],
        "stages": {
            "commit": {"count": 300, "p50": 0.05, "p95": 0.1, "p99": 0.2},
            "retrieve": {"count": 900, "p50": 0.02, "p95": 0.15, "p99": 0.2},
            "verify": {"count": 300, "p50": 0.01, "p95": 0.1, "p99": 0.2},
        },
    }
    docs = tmp_path / "docs"
    docs.mkdir()
    only = tmp_path / "only"
    only.mkdir()
    (only / "p_04_structured.json").write_text(json.dumps(sidecar))
    perf_docs.render(only, docs)
    page = (docs / "perf.md").read_text()
    assert "## P-04: the structured reference workload (NFR-PERF-4, M4)" in page
    assert "**FAIL** on host class `ci` (reported, not gated)" in page
    assert (
        "| retrieval p95 (server retrieve stage) | 99.0% of 900 | ≥ 95% ≤ 150 ms | PASS |" in page
    )
    assert (
        "| deterministic verify p95 (server verify stage) | 80.0% of 300 | ≥ 95% ≤ 50 ms "
        "| **FAIL** |" in page
    )
    assert "1 of 2 stories pass" in page
    assert "| retrieve | 900 | ≤ 20 ms | ≤ 150 ms | ≤ 200 ms |" in page
    assert perf_docs.history_rows(page) == []
    perf_docs.render(_results(tmp_path), docs)
    assert perf_docs.NOT_MEASURED in (docs / "perf.md").read_text().split("## P-04")[1]


def test_the_multi_workload_and_could_have_known_are_summarised(tmp_path: Path) -> None:
    """#182: P-04's multi-character run (its sidecar as ``p_04_multi.json``) is summarised in
    docs/perf.md with its criteria, its per-character stages, its degradation counts and the
    profile and perception level it ran under; P-02's ``could_have_known`` span has its budget
    row and its p95 by path.

    Complement asserted: an over-budget span reads **over budget**, and a run without either
    file says *not measured in this run* for both."""
    sidecar = {
        "info": {
            "host_class": "mac",
            "host": "Darwin arm64, 16 CPUs",
            "engine_sha": "abc123",
            "started": "2026-10-24 06:00 UTC",
            "stories": 10,
            "memories": 10_000,
            "events": 20_000,
            "interval_s": 60.0,
            "minutes": 30,
            "stub_latency_s": 2.0,
            "profile": "Structured v2",
            "perception": "full",
        },
        "passed": True,
        "aggregate": [
            {
                "name": "both primaries' beats in every committed turn",
                "measured": "280/280 in the results, 0 incomplete in history",
                "bound": "all",
                "passed": True,
            }
        ],
        "stories": [{"criteria": [{"passed": True}]}],
        "stages": {
            "context": {"count": 560, "p50": 0.2, "p95": 0.5, "p99": 1.0},
            "compose": {"count": 280, "p50": 0.02, "p95": 0.05, "p99": 0.1},
        },
        "figures": {"multi": {"degradation": {"composition_fallback": 280}}},
    }
    known = {
        "checks": 400,
        "facts": 50_000,
        "knowledge": {"beliefs": 200, "exposures": 50},
        "check_ms": _q(77.0),
        "by_kind_ms": {"believed": _q(19.0), "exposed": _q(119.0)},
        "host": HOST,
    }
    results = _results(tmp_path)
    (results / "p_04_multi.json").write_text(json.dumps(sidecar))
    (results / "p_02_could_have_known.json").write_text(json.dumps(known))
    docs = tmp_path / "docs"
    docs.mkdir()
    perf_docs.render(results, docs)
    page = (docs / "perf.md").read_text()
    assert "## P-04: the multi-character reference workload (NFR-PERF-4, M5)" in page
    assert "**PASS** on host class `mac` (reported, not gated)" in page
    assert "| context | 560 | ≤ 200 ms | ≤ 500 ms | ≤ 1000 ms |" in page
    assert "| compose | 280 | ≤ 20 ms | ≤ 50 ms | ≤ 100 ms |" in page
    assert "Profile `Structured v2`, perception `full`." in page
    assert "`composition_fallback` 280" in page
    assert (
        "| P-02 could_have_known | NFR-PERF-2 | p95 ≤ 50 ms | 77.0 ms | **over budget** |" in page
    )
    assert "| exposed | 59.5 | 119.0 | 142.8 | 178.5 |" in page

    empty = tmp_path / "empty"
    empty.mkdir()
    (empty / "p_02.json").write_text((results / "p_02.json").read_text())
    perf_docs.render(empty, docs)
    page = (docs / "perf.md").read_text()
    assert perf_docs.NOT_MEASURED in page.split("## P-04: the multi-character")[1]
    assert perf_docs.NOT_MEASURED in page.split("## P-02: the could-have-known")[1].split("##")[0]


def test_capacity_reports_the_first_failing_budget(tmp_path: Path) -> None:
    """P-10's steps stay above the fixture's start and at most ``--up-to``; the report names
    the first step whose retrieval or commit budget failed, each step's build memory, and the
    requested steps left unmeasured; pgvector's "no longer fits" NOTICE gives the spill point.

    Complement asserted: with every step within budget and every requested step measured, the
    report says none failed and lists nothing as unmeasured."""
    assert capacity.steps_up_to(1_000_000) == [250_000, 1_000_000]
    assert capacity.steps_up_to(50_000) == []
    assert capacity.steps_up_to(250_000, start=1_000) == [250_000]

    def step(
        memories: int, p95: float, commit: float = 20.0, spilled: int | None = None
    ) -> capacity.Step:
        return capacity.Step(
            memories=memories,
            hnsw_build_s=10.0,
            index_bytes=2**20,
            vectors=memories,
            maintenance_work_mem="1GB",
            build_spilled_after=spilled,
            bulk_memory_rows_per_s=5_000.0,
            live_memory_rows_per_s=1_000.0,
            event_rows_per_s=900.0,
            commit_ms={"p50": commit / 2, "p95": commit, "p99": commit, "max": commit},
            retrieval_ms={"p50": 1.0, "p95": p95, "p99": p95, "max": p95},
        )

    measured = [step(250_000, 120.0, spilled=180_000), step(1_000_000, 190.0)]
    assert capacity.first_failure(measured) == (1_000_000, "retrieval p95 190.0 ms > 150 ms")
    commit_only = [step(250_000, 100.0, commit=300.0)]
    assert capacity.first_failure(commit_only) == (250_000, "commit p95 300.0 ms > 250 ms")
    host = {"host": "local", "platform": "x", "vcpus": 4, "ram_gb": 16}
    page = capacity.page(measured, host, requested=capacity.DEFAULT_STEPS)
    assert (
        "First budget that fails: at 1,000,000 memories, retrieval p95 190.0 ms > 150 ms." in page
    )
    assert "(not the reference host)" in page
    assert "| 1GB, spilled after 180,000 tuples |" in page
    assert "| 1GB, fit in memory |" in page
    assert "Unmeasured: 5,000,000 memories." in page
    found = capacity.document(
        measured, host, requested=capacity.DEFAULT_STEPS, start={"memories": 1_000}
    )
    assert found["unmeasured_steps"] == [5_000_000]
    assert found["first_failure"] == {
        "memories": 1_000_000,
        "budget": "retrieval p95 190.0 ms > 150 ms",
    }
    assert found["informational"] is True
    notice = "hnsw graph no longer fits into maintenance_work_mem after 180000 tuples"
    assert capacity.spilled_after(["building index", notice]) == 180_000
    assert capacity.spilled_after(["building index"]) is None
    fine = capacity.page([step(250_000, 100.0)], {"host": "local"}, requested=(250_000,))
    assert "none in the measured steps" in fine
    assert "Unmeasured" not in fine
