"""Render the weekly performance run's results into ``docs/perf.md`` and ``docs/capacity.md``
(NFR-PERF-1,2, NFR-SCALE-1; docs/04 P-01, P-02, P-06; #153).

    uv run python -m epistrel.tools.perf_docs [--results build/perf] [--docs docs]
    uv run python -m epistrel.tools.perf_docs --misses [--results build/perf]

The weekly suite (``tests/perf/test_p_01.py``, ``test_p_02.py`` and ``test_p_06.py``, marker
``perf_weekly``) writes one JSON file per measurement under ``build/perf/``: ``p_01``,
``p_02``, ``p_06`` and ``p_06_retirement``. This tool turns them into the two pages.
``perf.yml`` runs it after the suite, red or green, and opens a pull request with the result,
so the pages are never edited by hand.

- ``docs/perf.md`` has the budgets with each measured p95 and its verdict (under P-01's, a
  note row with the owner's 200 ms target for the GitHub-hosted runner when the result
  carries it, #868), P-01's per-stage
  percentiles, P-02's verdict mix, and #147's forced-retirement spike next to the turn-commit
  budget. Its **history** keeps one row per run (date, commit, host, runner image, Postgres and
  pgvector versions, vCPU/RAM and the three headline figures). The tool keeps the rows already
  in the file and appends the new one.
- ``docs/perf.md`` also summarises P-04's structured variant (NFR-PERF-4 M4) when the run
  has its sidecar as ``p_04_structured.json`` (``python -m perf.lite_smoke --scenario
  structured``; ``perf.yml``'s ``weekly-structured`` job): the verdict with its host class, the
  aggregate criteria (turn commit, retrieval and verify p95 budgets, failures, lost or
  duplicated turns), every story's verdict, and the commit, retrieve and verify stages; and
  P-04's multi-character variant (NFR-PERF-4 M5, #182) the same way from ``p_04_multi.json``
  (``--scenario multi``; ``weekly-multi``), with its per-character ``context`` and ``compose``
  stages, its degradation counts and the profile and perception level it ran under.
- ``docs/perf.md`` has P-02's ``could_have_known`` span (#165, measured by #182;
  ``p_02_could_have_known``) beside the verify budget, with its p95 by path.
- ``docs/capacity.md`` has P-06's curve: memories, HNSW build time, index size and retrieval
  percentiles at each step, which steps are gated, and the server settings the curve was
  measured under. It also states that capacity is claimed only for the measured range. A step
  reads as gated only when the run's host class is ``reference`` (ADR-190, #793); a result
  without a host class predates #793 and reads as ``other``.
- ``docs/perf.md`` keeps its **stub-latency baseline** (#1105) as it finds it: the block
  between ``BASELINE_START`` and ``BASELINE_END`` is recorded by hand from a local run of
  ``tests/perf/test_stub_latency.py`` (the weekly run does not measure it), so each render
  carries it over unchanged, before the history.
- ``--misses`` prints nothing to the pages. It prints one ``MISS <result> <metric> p95=<x>
  budget=<y>`` line per budget the run recorded as missed (``within_budget: false`` in
  ``p_01``, ``p_02``, ``p_02_could_have_known`` and each of ``p_06``'s points) and a
  ``NOT MEASURED <result>`` line per missing result file, for ``perf.yml``'s weekly summary.
  Off the reference host a miss does not fail the run, so this is where it shows.

**Host label.** Every table names the host it was measured on. The owner's round-one decision
on #153 is that the GitHub-hosted runner hosts the performance suites, so the weekly numbers
read ``github-runner (not the reference host)``. A run elsewhere carries its own label
(``EPISTREL_TEST_PERF_HOST``), and no figure is ever presented as the reference host's. A
measurement missing from ``--results`` is shown as *not measured in this run*, and the tool
never invents a figure.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

RESULTS = ("p_01", "p_02", "p_02_could_have_known", "p_06", "p_06_retirement")
STRUCTURED = "p_04_structured"
"""P-04's structured variant: the run's JSON sidecar (perf.lite_smoke.report.sidecar)."""
MULTI = "p_04_multi"
"""P-04's multi-character variant (#182): the run's JSON sidecar."""
HISTORY_START = "<!-- history:start -->"
HISTORY_END = "<!-- history:end -->"
BASELINE_START = "<!-- stub-latency-baseline:start -->"
BASELINE_END = "<!-- stub-latency-baseline:end -->"
HISTORY_HEADER = (
    "| Date | Commit | Host | Runner image | Postgres | pgvector | vCPU / RAM | P-01 p95 (ms) "
    "| P-02 p95 (ms) | Retirement spike (ms) |\n"
    "|---|---|---|---|---|---|---|---|---|---|"
)
NOT_MEASURED = "*not measured in this run*"
CHARACTER_KEY = "character"
"""P-01's summary key for its character pass (#906; ``tests/perf/test_p_01.py``)."""
RUNNER_TARGET_KEY = "runner_target_p95_ms"
"""P-01's summary key for #868's runner target (``tests/perf/test_p_01.py``'s
``P01_RUNNER_TARGET_MS``), shown as a note row under the budgets table."""
GENERATED = (
    "> Generated by `python -m epistrel.tools.perf_docs` from the weekly performance run "
    "(`perf.yml`, #153). Do not edit by hand: the weekly pull request rewrites this page."
)


def host_label(host: Mapping[str, Any] | None) -> str:
    """The host a figure was measured on, never the reference host unless it is one."""
    name = str((host or {}).get("host") or "unknown")
    if name == "reference":
        return "reference host"
    return f"{name} (not the reference host)"


def _host_note(host: Mapping[str, Any]) -> str:
    """Whose numbers these are: the owner's round-one decision on #153 makes the GitHub-hosted
    runner the host of the weekly suite; any other host is named as such."""
    tail = (
        "They are not the reference host's (NFR-PERF-4's 4 vCPU / 16 GB / NVMe machine). Model "
        "time is excluded throughout (the stub adapter answers every call), and percentiles are "
        "nearest-rank."
    )
    if host.get("host") == "github-runner":
        return (
            "The owner's round-one decision on #153 makes the GitHub-hosted runner the host of "
            "the performance suites, so these are the runner's numbers. " + tail
        )
    return (
        "These numbers were measured on that host, not on the GitHub-hosted runner the weekly "
        "run uses; the first weekly pull request replaces them. " + tail
    )


def load(results: Path) -> dict[str, dict[str, Any]]:
    """The run's result files that exist, by name."""
    found: dict[str, dict[str, Any]] = {}
    for name in (*RESULTS, STRUCTURED, MULTI):
        path = results / f"{name}.json"
        if path.exists():
            found[name] = json.loads(path.read_text())
    return found


def _bucket(value: Any) -> str:
    """A stage percentile read from the histogram: the upper edge of its bucket."""
    if value is None:
        return "-"
    if value == float("inf"):
        return "> 60 s"
    return f"≤ {float(value) * 1000:g} ms"


def structured_lines(run: Mapping[str, Any] | None) -> list[str]:
    """P-04's structured variant, summarised from its sidecar (``NOT_MEASURED`` without one)."""
    return _workload_lines(
        run,
        "## P-04: the structured reference workload (NFR-PERF-4, M4)",
        "structured stories",
        "single-character turn",
        ("commit", "retrieve", "verify", "front_to_first_call", "queue_wait"),
    )


def multi_lines(run: Mapping[str, Any] | None) -> list[str]:
    """P-04's multi-character variant (#182), summarised from its sidecar (``NOT_MEASURED``
    without one): as the structured one, plus its per-character stages, its degradation counts
    and the profile and perception level its turns ran under."""
    lines = _workload_lines(
        run,
        "## P-04: the multi-character reference workload (NFR-PERF-4, M5)",
        "structured stories with per-character knowledge",
        "two-character sequential turn",
        ("commit", "retrieve", "verify", "context", "compose", "front_to_first_call"),
    )
    if not run:
        return lines
    info = dict(run.get("info") or {})
    multi = dict(dict(run.get("figures") or {}).get("multi") or {})
    steps = dict(multi.get("degradation") or {})
    return [
        *lines,
        "",
        f"Profile `{info.get('profile') or 'unknown'}`, perception "
        f"`{info.get('perception') or 'unknown'}`. Degradation steps: "
        + (", ".join(f"`{k}` {v}" for k, v in steps.items()) or "none")
        + ".",
    ]


def _workload_lines(
    run: Mapping[str, Any] | None,
    heading: str,
    stories_are: str,
    turn_is: str,
    stage_names: Sequence[str],
) -> list[str]:
    lines = ["", heading, ""]
    if not run:
        return [*lines, NOT_MEASURED]
    info = dict(run.get("info") or {})
    verdict = "PASS" if run.get("passed") else "FAIL"
    enforced = info.get("host_class") == "reference"
    lines += [
        f"**{verdict}** on host class `{info.get('host_class')}` "
        f"({'gated' if enforced else 'reported, not gated'}): {info.get('host')}, engine "
        f"`{info.get('engine_sha')}`, started {info.get('started')}. "
        f"{info.get('stories')} {stories_are} of {int(info.get('memories') or 0):,} "
        f"memories and {int(info.get('events') or 0):,} events, one {turn_is} every "
        f"{float(info.get('interval_s') or 0):g} s each for {float(info.get('minutes') or 0):g} "
        f"minutes, open loop, `turn_concurrency = queue`, the stub at "
        f"{float(info.get('stub_latency_s') or 0):g} s per call with 10% contradicted and 10% "
        "novel claims. The full report is committed under `perf/results/`.",
        "",
        "| Criterion | Measured | Bound | Result |",
        "|---|---|---|---|",
    ]
    for c in run.get("aggregate", []):
        result = "PASS" if c.get("passed") else "**FAIL**"
        lines.append(f"| {c.get('name')} | {c.get('measured')} | {c.get('bound')} | {result} |")
    stories = list(run.get("stories", []))
    passed = sum(1 for st in stories if all(c.get("passed") for c in st.get("criteria", [])))
    lines += [
        "",
        f"Per story (queue keeps up, waits within one interval, front to first call p95 "
        f"≤ 1 s): {passed} of {len(stories)} stories pass.",
        "",
        "| Stage | Observations | p50 | p95 | p99 |",
        "|---|---|---|---|---|",
    ]
    stages = dict(run.get("stages") or {})
    for stage in stage_names:
        q = stages.get(stage)
        if q:
            lines.append(
                f"| {stage} | {int(q.get('count') or 0)} | {_bucket(q.get('p50'))} | "
                f"{_bucket(q.get('p95'))} | {_bucket(q.get('p99'))} |"
            )
    return lines


def _ms(value: Any) -> str:
    return "-" if value is None else f"{float(value):.1f}"


def _verdict(measured: float | None, budget: float) -> str:
    if measured is None:
        return NOT_MEASURED
    return "within budget" if measured <= budget else "**over budget**"


def _runner_target_row(p01: Mapping[str, Any], label: str) -> str:
    """#868's note row under P-01's budget: the owner's target for the GitHub-hosted runner,
    against the run's last attempt (``attempt_p95_ms[-1]``). A note, not a requirement:
    NFR-PERF-1's budget stays 150 ms, and the target is reported, not gated (ADR-190)."""
    target = float(p01[RUNNER_TARGET_KEY])
    attempts = p01.get("attempt_p95_ms") or []
    measured = attempts[-1] if attempts else p01.get("total_ms", {}).get("p95")
    if measured is None:
        verdict = NOT_MEASURED
    else:
        verdict = "within target" if float(measured) <= target else "**over target**"
    return (
        f"| P-01 retrieval, runner target (note, #868) | not a requirement | "
        f"p95 ≤ {target:.0f} ms on github-runner | {_ms(measured)} ms | {verdict} | {label} |"
    )


def _host_of(found: Mapping[str, Mapping[str, Any]]) -> Mapping[str, Any]:
    for name in RESULTS:
        if name in found:
            return dict(found[name].get("host") or {})
    return {}


def history_rows(existing: str) -> list[str]:
    """The history rows already in ``existing`` (the page's text)."""
    if HISTORY_START not in existing or HISTORY_END not in existing:
        return []
    block = existing.split(HISTORY_START, 1)[1].split(HISTORY_END, 1)[0]
    return [
        line
        for line in block.strip().splitlines()
        if line.startswith("|") and not line.startswith(("| Date", "|---"))
    ]


def baseline_block(existing: str) -> list[str]:
    """#1105: the stub-latency baseline block in ``existing``, markers included, as lines (none
    when the page has no such block)."""
    if BASELINE_START not in existing or BASELINE_END not in existing:
        return []
    block = existing.split(BASELINE_START, 1)[1].split(BASELINE_END, 1)[0]
    return [BASELINE_START, *block.strip("\n").splitlines(), BASELINE_END]


def history_row(found: Mapping[str, Mapping[str, Any]]) -> str:
    host = _host_of(found)
    p01 = found.get("p_01", {}).get("total_ms", {}).get("p95")
    p02 = found.get("p_02", {}).get("check_ms", {}).get("p95")
    spike = found.get("p_06_retirement", {}).get("forced_run_ms")
    dates = [str(r.get("measured_at", ""))[:10] for r in found.values() if r.get("measured_at")]
    sha = str(host.get("sha") or "")[:12] or "-"
    cells = [
        max(dates) if dates else "-",
        sha,
        host_label(host),
        str(host.get("runner_image") or host.get("platform") or "-"),
        str(host.get("postgres") or "-").split(" ")[0],
        str(host.get("pgvector") or "-"),
        f"{host.get('vcpus', '-')} / {host.get('ram_gb', '-')} GB",
        _ms(p01),
        _ms(p02),
        _ms(spike),
    ]
    return "| " + " | ".join(cells) + " |"


def _character_row(run: Mapping[str, Any], label: str) -> str:
    """#906's row under P-01's budget: the same queries as a character's message, reported
    and never gated (NFR-PERF-1's gate is the omniscient pass's)."""
    measured = run.get("total_ms", {}).get("p95")
    return (
        f"| P-01 retrieval, as {run.get('speaker')}'s message (#906) | NFR-PERF-1 | "
        f"reported, not gated | {_ms(measured)} ms | reported | {label} |"
    )


def _character_lines(run: Mapping[str, Any], label: str) -> list[str]:
    """#906: the character pass's stage table, under the omniscient one."""
    lines = [
        "",
        "### As a character's message (#906)",
        "",
        f"The same {run.get('queries')} queries as {run.get('speaker')}'s message "
        f"(`{run.get('viewpoint')}`, {run.get('speaker')} the speaker), as a render retrieves "
        f"for the character. Reported, not gated. Host: {label}.",
        "",
        "| Stage | p50 (ms) | p95 (ms) | p99 (ms) | max (ms) |",
        "|---|---|---|---|---|",
    ]
    for stage, q in dict(run.get("stages_ms") or {}).items():
        lines.append(
            f"| {stage} | {_ms(q.get('p50'))} | {_ms(q.get('p95'))} | {_ms(q.get('p99'))} "
            f"| {_ms(q.get('max'))} |"
        )
    if run.get("degraded"):
        lines += ["", f"Degraded queries: {json.dumps(run['degraded'], sort_keys=True)}."]
    return lines


def perf_page(found: Mapping[str, Mapping[str, Any]], existing: str = "") -> str:
    """``docs/perf.md`` for the run's results, keeping ``existing``'s history rows."""
    host = _host_of(found)
    label = host_label(host)
    p01, p02, spike = found.get("p_01"), found.get("p_02"), found.get("p_06_retirement")
    known = found.get("p_02_could_have_known")
    lines = [
        "# Performance measurements",
        "",
        GENERATED,
        "",
        f"**Host: {label}.** " + _host_note(host),
        "",
        "## Budgets",
        "",
        "| Test | Requirement | Budget | Measured p95 | Result | Host |",
        "|---|---|---|---|---|---|",
    ]
    for test, req, budget, measured in (
        ("P-01 retrieval", "NFR-PERF-1", 150.0, (p01 or {}).get("total_ms", {}).get("p95")),
        (
            "P-02 deterministic verify",
            "NFR-PERF-2",
            50.0,
            (p02 or {}).get("check_ms", {}).get("p95"),
        ),
        (
            "P-02 could_have_known",
            "NFR-PERF-2",
            50.0,
            (known or {}).get("check_ms", {}).get("p95"),
        ),
    ):
        lines.append(
            f"| {test} | {req} | p95 ≤ {budget:.0f} ms | {_ms(measured)} ms | "
            f"{_verdict(measured, budget)} | {label} |"
        )
        if test == "P-01 retrieval" and p01 and p01.get(RUNNER_TARGET_KEY) is not None:
            lines.append(_runner_target_row(p01, label))
        if test == "P-01 retrieval" and p01 and p01.get(CHARACTER_KEY):
            lines.append(_character_row(p01[CHARACTER_KEY], label))
    lines += ["", "## P-01: retrieval latency by stage (NFR-PERF-1)", ""]
    if p01:
        lines += [
            f"{p01.get('queries')} queries over {p01.get('memories'):,} memories and "
            f"{p01.get('events'):,} events, omniscient at the head, the query embedding taken "
            f"out. Host: {label}.",
            "",
            "| Stage | p50 (ms) | p95 (ms) | p99 (ms) | max (ms) |",
            "|---|---|---|---|---|",
        ]
        for stage, q in dict(p01.get("stages_ms") or {}).items():
            lines.append(
                f"| {stage} | {_ms(q.get('p50'))} | {_ms(q.get('p95'))} | {_ms(q.get('p99'))} "
                f"| {_ms(q.get('max'))} |"
            )
        if p01.get("degraded"):
            lines += ["", f"Degraded queries: {json.dumps(p01['degraded'], sort_keys=True)}."]
        if p01.get(CHARACTER_KEY):
            lines += _character_lines(p01[CHARACTER_KEY], label)
    else:
        lines.append(NOT_MEASURED)
    lines += ["", "## P-02: deterministic verify latency (NFR-PERF-2)", ""]
    if p02:
        q = p02.get("check_ms", {})
        lines += [
            f"{p02.get('claims')} claims over {p02.get('facts'):,} facts of canon. Host: {label}.",
            "",
            "| p50 (ms) | p95 (ms) | p99 (ms) | max (ms) |",
            "|---|---|---|---|",
            f"| {_ms(q.get('p50'))} | {_ms(q.get('p95'))} | {_ms(q.get('p99'))} | "
            f"{_ms(q.get('max'))} |",
            "",
            "Verdicts (built → found): "
            + ", ".join(f"{k} {v}" for k, v in dict(p02.get("verdicts") or {}).items())
            + ".",
        ]
    else:
        lines.append(NOT_MEASURED)
    lines += ["", "## P-02: the could-have-known replay (NFR-PERF-2; #165, #182)", ""]
    if known:
        q = known.get("check_ms", {})
        held = dict(known.get("knowledge") or {})
        lines += [
            f"{known.get('checks')} checks of FR-EPI-4's replay over {known.get('facts'):,} facts "
            f"of canon, with {held.get('beliefs')} beliefs and {held.get('exposures')} unresolved "
            "exposures per character, a quarter of the checks on each path. Its budget is part "
            f"of P-02's verify span. Host: {label}.",
            "",
            "| Path | p50 (ms) | p95 (ms) | p99 (ms) | max (ms) |",
            "|---|---|---|---|---|",
            f"| all | {_ms(q.get('p50'))} | {_ms(q.get('p95'))} | {_ms(q.get('p99'))} | "
            f"{_ms(q.get('max'))} |",
        ]
        for kind, k in dict(known.get("by_kind_ms") or {}).items():
            lines.append(
                f"| {kind} | {_ms(k.get('p50'))} | {_ms(k.get('p95'))} | {_ms(k.get('p99'))} | "
                f"{_ms(k.get('max'))} |"
            )
    else:
        lines.append(NOT_MEASURED)
    lines += ["", "## The forced-retirement spike (#147, FR-MEM-8)", ""]
    if spike:
        lines += [
            "This is the commit in which an overflow episode reaches its deadline. It ranks "
            "every counted vector of the story in one statement that keeps only one batch "
            "(#444) and retires that batch inside the turn's transaction. No requirement "
            "budgets a single commit, so the spike is "
            "reported next to NFR-PERF-3's turn-commit p95 and P-03's 2 s single-commit bound. "
            f"Host: {label}.",
            "",
            "| Vectors ranked | Ranking (ms) | Forced run (ms) | Retired | vs 250 ms | vs 2 s |",
            "|---|---|---|---|---|---|",
            f"| {spike.get('vectors_ranked'):,} | {_ms(spike.get('ranking_ms'))} | "
            f"{_ms(spike.get('forced_run_ms'))} | "
            f"{json.dumps(spike.get('retired', {}), sort_keys=True)} | "
            f"{'over' if spike.get('over_commit_budget') else 'under'} | "
            f"{'over' if spike.get('over_single_commit_bound') else 'under'} |",
        ]
    else:
        lines.append(NOT_MEASURED)
    lines += structured_lines(found.get(STRUCTURED))
    lines += multi_lines(found.get(MULTI))
    baseline = baseline_block(existing)
    if baseline:
        lines += ["", *baseline]
    measured = any(name in found for name in RESULTS)
    rows = [*history_rows(existing), history_row(found)] if measured else history_rows(existing)
    lines += [
        "",
        "## History",
        "",
        "One row per run, oldest first.",
        "",
        HISTORY_START,
        HISTORY_HEADER,
        *rows,
        HISTORY_END,
        "",
    ]
    return "\n".join(lines)


BUDGETED = (("p_01", "total_ms"), ("p_02", "check_ms"), ("p_02_could_have_known", "check_ms"))
"""The single-figure budgets ``misses`` reads: each result and the percentiles it gates."""


def misses(found: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The budgets the run recorded as missed, and the budgeted results it lacks (see the
    module docstring's ``--misses``)."""
    lines: list[str] = []
    for name, metric in BUDGETED:
        result = found.get(name)
        if result is None:
            lines.append(f"NOT MEASURED {name}")
        elif result.get("within_budget") is False:
            p95 = dict(result.get(metric) or {}).get("p95")
            lines.append(f"MISS {name} {metric} p95={p95} budget={result.get('budget_p95_ms')}")
    p06 = found.get("p_06")
    if p06 is None:
        lines.append("NOT MEASURED p_06")
    else:
        for point in p06.get("points", []):
            if point.get("within_budget") is False:
                p95 = dict(point.get("retrieval_ms") or {}).get("p95")
                lines.append(
                    f"MISS p_06 retrieval_ms@{point.get('memories')} p95={p95} "
                    f"budget={p06.get('budget_p95_ms')}"
                )
    return lines


def capacity_page(found: Mapping[str, Mapping[str, Any]]) -> str:
    """``docs/capacity.md`` for the run's P-06 curve."""
    p06 = found.get("p_06")
    host = dict((p06 or {}).get("host") or {})
    label = host_label(host)
    reference = host.get("host_class") == "reference"
    lines = [
        "# Measured capacity",
        "",
        GENERATED,
        "",
        "P-06's vector-scale curve (NFR-SCALE-1). Capacity is claimed **only for the measured "
        "range**: up to ~50k memories in one story, where NFR-PERF-1's p95 ≤ 150 ms applies. "
        "That budget is gated only on the reference host (ADR-190): on any other host, the "
        "GitHub-hosted runner included, the figures are reported, not gated, and the Gated "
        "column says so. The 100k point is measured and reported but never gated. Any larger "
        "figure is an unvalidated estimate until a benchmark measures it. P-10 "
        "(`python -m epistrel.tools.capacity --up-to N`, "
        "informational and run by hand) extends the curve and writes "
        "`docs/capacity-exploration.md`. The dev/hobby concurrency target (NFR-PERF-4: 10 "
        "stories in active play on the reference host) is a separate statement, not a "
        "capacity figure.",
        "",
    ]
    if not p06:
        return "\n".join([*lines, NOT_MEASURED, ""])
    lines += [
        f"**Host: {label}.** Postgres {str(host.get('postgres') or '-').split(' ')[0]}, "
        f"pgvector {host.get('pgvector', '-')}, `shared_buffers` "
        f"{host.get('shared_buffers', '-')}, `maintenance_work_mem` "
        f"{p06.get('maintenance_work_mem', '-')} and no parallel workers for each index build "
        f"({host.get('vcpus', '-')} vCPU, {host.get('ram_gb', '-')} GB RAM). One story, "
        f"{p06.get('events', 0):,} events, {p06.get('queries_per_step')} queries a step; "
        "the index is rebuilt at each step the way a pin builds it.",
        "",
        "| Memories | HNSW build (s) | Index size (MiB) | p50 (ms) | p95 (ms) | p99 (ms) "
        "| Gated | Within 150 ms |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for point in p06.get("points", []):
        q = point.get("retrieval_ms", {})
        lines.append(
            f"| {point.get('memories'):,} | {float(point.get('hnsw_build_s', 0)):.1f} | "
            f"{int(point.get('index_bytes', 0)) / 2**20:.1f} | {_ms(q.get('p50'))} | "
            f"{_ms(q.get('p95'))} | {_ms(q.get('p99'))} | "
            f"{'yes' if point.get('gated') and reference else 'no (reported)'} | "
            f"{'yes' if point.get('within_budget') else '**no**'} |"
        )
    return "\n".join([*lines, ""])


def render(results: Path, docs: Path) -> list[Path]:
    """Write both pages from ``results``; answers the files written."""
    found = load(results)
    perf_md = docs / "perf.md"
    existing = perf_md.read_text() if perf_md.exists() else ""
    perf_md.write_text(perf_page(found, existing))
    capacity_md = docs / "capacity.md"
    capacity_md.write_text(capacity_page(found))
    return [perf_md, capacity_md]


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m epistrel.tools.perf_docs", description=__doc__)
    p.add_argument("--results", type=Path, default=Path("build/perf"))
    p.add_argument("--docs", type=Path, default=Path("docs"))
    p.add_argument(
        "--misses",
        action="store_true",
        help="print the run's budget misses and missing results; write no page",
    )
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.misses:
        for line in misses(load(args.results)):
            print(line)
        return 0
    for path in render(args.results, args.docs):
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
