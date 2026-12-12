"""Eval reports (NFR-QUAL-8, NFR-QUAL-11; #134): the JSON a run writes, the Markdown table a
person reads, and the index of the committed ones.

**JSON** (``version: 1``, one file per run under ``build/evals/``, never committed): the run's
``sample_size`` (cases per seed, every suite's together), ``seed_count`` and seeds, ``model``
and ``model_version`` (the completion's own ``model`` field; ``null`` when it reported none),
``fingerprint`` (FR-PROF-16, #109), ``host`` (``ci``, ``local`` or ``hosted``, with #54's
hardware and server-version fields and the endpoint; never the machine's name), and per suite,
per metric:
``mean``, ``stdev``, ``floor``, ``rule``, ``direction``, ``sample_size``, ``seed_count``,
``verdict``, and for a zero-tolerance metric its ``violations`` and ``upper_bound_95``; per
suite, its ``notes`` (the suite's scoring notes, rendered under "How to read"; #437).
Values are fractions 0-1.

**The judge** (#475). ``judge`` names the run's second judge model (its model, the version it
reported and its endpoint), or is ``null`` when the run model judged. Each suite whose rows come
from a judge (``Suite.judge_purposes``: E-03's ``entailment``, E-12/E-13's ``quality_judge``)
records the judge that ran in ``judge``, with ``self_judged`` true when that was the run model.
A report written before #475 has neither field. It still parses, and its judged suites were
self-judged.

**Markdown** (``docs/evals/<preset>-<fingerprint[:12]>-<YYYY-MM-DD>.md`` for a real model,
since #227; ``<fingerprint[:12]>-<YYYY-MM-DD>.md`` before; committed
whatever its verdict as the honest record; ``build/evals/stub-report-<preset>.md`` for a stub run):
columns metric / floor / rule / mean ± sd / n / seeds / verdict / bound, percentages to two
decimals. A clean zero-tolerance row reads "0 observed in n cases, one-sided 95 % upper bound
≈ x %" — never a claim that the rate is zero. Each report embeds its summary as one HTML
comment (``<!-- epistrel-eval-report {...} -->``), which ``render_index`` reads to regenerate
``docs/evals/INDEX.md``: date (UTC), model, preset (#227; ``structured`` before it),
fingerprint, host, and the verdict per NFR-QUAL requirement the run measured, newest first.

**Early delivery** (#1230). A run played under ``run --early-delivery lead|stream`` names its mode
in ``early_delivery``: a header line in the Markdown, the summary's ``early_delivery`` key, and
the INDEX's preset cell (``full (stream)``). An ``off`` run, and every report before #1230, has
none of them (``None``), so its JSON, Markdown and INDEX row are what they were. A report of one
mode is never merged into, or pooled with, a report of another (``cli``'s ``--suite`` rerun,
``suites.e13_signals``' pooled judge means).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from epistrel.evals.gate import (
    RELATIVE_MIN_PAIRS,
    ZERO_MIN_CASES,
    Direction,
    Judgement,
    Metric,
    Rule,
    TargetStatus,
    Verdict,
    gate,
    target_status,
)

if TYPE_CHECKING:
    from epistrel.evals.suites import Suite

REPORT_VERSION: Literal[1] = 1
SUMMARY_PREFIX = "<!-- epistrel-eval-report "
SUMMARY_RE = re.compile(r"^<!-- epistrel-eval-report (?P<json>\{.*\}) -->$", re.MULTILINE)
INDEX_NAME = "INDEX.md"
README_NAME = "README.md"
DIGEST_NAME = "sets-digest.md"
RUNBOOK_NAMES = frozenset({"E11-RUNBOOK.md"})
"""Owner runbooks kept beside the reports (#271), not reports."""
NOT_REPORTS = frozenset({INDEX_NAME, README_NAME, DIGEST_NAME, *RUNBOOK_NAMES})
EM_DASH = "—"
VERDICT_TEXT: Mapping[Verdict, str] = {
    Verdict.passed: "pass",
    Verdict.failed: "**fail**",
    Verdict.insufficient_evidence: "insufficient evidence",
    Verdict.report_only: "report only",
    Verdict.error: "**error**",
    Verdict.not_applicable: "not applicable",
}


class Host(BaseModel):
    """Where a run ran: its kind and #54's hardware and server-version description, and the
    endpoint. No machine name: reports are committed to a public repository (#134)."""

    kind: Literal["ci", "local", "hosted"]
    """``hosted``: a provider's endpoint, not a machine of the owner's (#757)."""
    deterministic: bool = True
    """Whether the endpoint honours temperature 0 (#939, ADR-202): E-06's repeatability counts
    toward its conformance only when it does."""
    hardware: str = ""
    server_version: str = ""
    endpoint: str | None = None


class MetricResult(BaseModel):
    id: str
    description: str = ""
    rule: Rule
    direction: Direction
    floor: float | None
    mean: float | None
    stdev: float | None
    sample_size: int
    seed_count: int
    per_seed: list[float]
    violations: int | None = None
    upper_bound_95: float | None = None
    verdict: Verdict
    ci95: list[float] | None = None
    """A 95 % confidence interval of the value over every seed's observations pooled (#158:
    Wilson for a judge's preference rate, normal for a mean score); ``None`` when not given."""
    judge_based: bool = False
    """The value comes from the quality judge: an uncalibrated judge makes it ``report_only``."""
    fingerprint: str | None = None
    """The configuration fingerprint a per-configuration row measured (E-13's rows, #463);
    ``None`` for a row of the run's own fingerprint or of no single configuration."""
    note: str | None = None
    """A short note on the row (#937: an identity row's "identity (n cases)"; #938: a polished
    row's words-kept count)."""
    target: float | None = None
    """An informational row's owner target (#528; ``gate.Metric.target``); ``None``: none."""
    target_status: TargetStatus | None = None
    """The mean across seeds against ``target`` (``gate.target_status``); never a verdict."""

    @classmethod
    def of(cls, metric: Metric, judgement: Judgement) -> MetricResult:
        return cls(
            note=None
            if metric.rule is not Rule.identity
            else f"identity ({identity_cases(judgement)} cases)",
            id=metric.id,
            description=metric.description,
            rule=metric.rule,
            direction=metric.direction,
            floor=metric.floor,
            mean=judgement.mean,
            stdev=judgement.stdev,
            sample_size=judgement.sample_size,
            seed_count=judgement.seed_count,
            per_seed=list(judgement.per_seed),
            violations=judgement.violations,
            upper_bound_95=judgement.upper_bound_95,
            verdict=judgement.verdict,
            target=metric.target,
            target_status=None
            if metric.target is None
            else target_status(metric.direction, metric.target, judgement.mean),
        )

    @property
    def requirement(self) -> str | None:
        return Metric(self.id, self.rule).requirement


class JudgeCalibrationRef(BaseModel):
    """The judge calibration a suite's judge-based rows ran under (#158): ``calibrated``
    (agreement with the human labels at least the floor, on enough pairs), ``uncalibrated``
    (below it: those rows are ``report_only``) or ``not_run``; the judge model and when."""

    status: Literal["calibrated", "uncalibrated", "not_run"]
    judge_model: str
    date: str | None = None
    pairs: int = 0
    agreement: float | None = None
    ci95: list[float] | None = None
    floor: float = 0.75


class JudgeModel(BaseModel):
    """A run's second judge model (#475): the model, the version its endpoint reported and the
    endpoint (``None`` on the stub)."""

    model: str
    model_version: str | None = None
    endpoint: str | None = None


class Resumed(BaseModel):
    """How a run built up over several sessions from its results journal (#730,
    ``evals.journal``): the cases taken from the journal, the cases this session played, and
    every engine commit the results came from."""

    cases_reused: int
    cases_played: int
    engine_shas: list[str] = Field(default_factory=list)


class RunConditions(BaseModel):
    """How the run's structured calls went to the model (#818): each story purpose's structured
    mode, from the registry and the endpoint (``evals.run_conditions``); this preset's
    structured requests the trace saw, by schema and mode (``observed``; #988: not an earlier
    preset's on the same certify trace); and of those, the
    parse-validate-retry requests by schema (retries included, judge calls excluded).
    ``observed`` and ``parse_validate_retry`` are ``None`` when nothing was traced
    (``--no-trace``); ``note`` says what the counts leave out."""

    structured_modes: dict[str, str] = Field(default_factory=dict)
    observed: dict[str, dict[str, int]] | None = None
    parse_validate_retry: dict[str, int] | None = None
    note: str | None = None


class SuiteJudge(BaseModel):
    """The judge a judged suite's calls went to (#475): its model and reported version, the
    purposes it judged with, and whether it was the run model judging its own output."""

    model: str
    model_version: str | None = None
    purposes: list[str] = Field(default_factory=list)
    self_judged: bool


class SuiteResult(BaseModel):
    name: str
    title: str
    ci_gate: bool
    guarantees: list[str] = Field(default_factory=list)
    cases: int
    seeds: list[int]
    metrics: list[MetricResult] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    verdict: Verdict
    duration_s: float | None = None
    mean_case_ms: int | None = None
    notes: list[str] = Field(default_factory=list)
    calibration: JudgeCalibrationRef | None = None
    """For a suite with judge-based rows (#158): the calibration they were judged under."""
    judge: SuiteJudge | None = None
    """For a judged suite (#475): the judge its calls went to; ``None`` for any other suite, and
    in a report written before #475."""
    profile: str | None = None
    """The configuration the suite's stories ran under, when it is not the run's (#179)."""
    fingerprint: str | None = None
    """That configuration's fingerprint (#179); ``None``: the run's."""
    needs: list[str] = Field(default_factory=list)
    """For a ``not_applicable`` suite (#227): what the run's preset lacks."""
    refusal: str | None = None
    """For a suite whose setup the model's guardrail refused (#738): the refusal. The suite
    fails with no cases; it is not a harness error, so the run goes on."""

    @classmethod
    def errored(cls, suite: Suite, errors: list[str], seeds: list[int]) -> SuiteResult:
        return cls(
            name=suite.name,
            title=suite.title,
            ci_gate=suite.ci_gate,
            guarantees=list(suite.guarantees),
            cases=0,
            seeds=seeds,
            errors=errors,
            verdict=Verdict.error,
            notes=list(suite.reading_notes),
        )

    @classmethod
    def refused(cls, suite: Suite, refusal: str, seeds: list[int]) -> SuiteResult:
        """Each floored metric of ``suite`` is a failed row with no observations (#756), so a
        certification records the floor failed rather than leaving it out."""
        return cls(
            name=suite.name,
            title=suite.title,
            ci_gate=suite.ci_gate,
            guarantees=list(suite.guarantees),
            cases=0,
            seeds=seeds,
            metrics=[
                MetricResult(
                    id=metric.id,
                    description=metric.description,
                    rule=metric.rule,
                    direction=metric.direction,
                    floor=metric.floor,
                    mean=None,
                    stdev=None,
                    sample_size=0,
                    seed_count=0,
                    per_seed=[],
                    verdict=Verdict.failed,
                    judge_based=metric.id in suite.judge_metrics,
                )
                for metric in suite.metrics
                if metric.rule is not Rule.informational and metric.floor is not None
            ],
            verdict=Verdict.failed,
            notes=list(suite.reading_notes),
            refusal=refusal,
        )


class Report(BaseModel):
    version: Literal[1] = REPORT_VERSION
    run_id: str
    started_at: str
    finished_at: str | None = None
    model: str
    model_version: str | None = None
    fingerprint: str
    fingerprint_profile: str
    preset: str | None = None
    """The preset the run's stories played under (#227); ``None`` in a report written before it,
    which ran the seeded ``Structured`` profile (``preset_of``)."""
    adapter: str
    engine_sha: str
    host: Host
    judge: JudgeModel | None = None
    """``quality_judge``'s second judge model (#475); ``None``: the run model judged it."""
    judges: dict[str, JudgeModel] = Field(default_factory=dict)
    """Per judge purpose, the judge that was not the run model (#747: ``--judge-model-for``,
    or #475's ``--judge-model`` for every purpose); a purpose it does not name was
    self-judged. Empty in a report written before #747."""
    real_purposes: list[str] | None = None
    """The purposes a real-model run sent to its endpoint (#179); ``None``: every purpose."""
    resumed: Resumed | None = None
    """Set when some of the run's cases came from its results journal (#730); ``None``: every
    case was played in this run."""
    run_conditions: RunConditions | None = None
    """#818: the run's structured modes and fallback count (``RunConditions``); ``None``: a stub
    run, or a report written before #818."""
    dials: dict[str, Any] | None = None
    """The run's own settings merge patch over its preset (#913: ``run --dial``), which its
    fingerprint names; ``None``: the preset as it is (every report before #913)."""
    early_delivery: str | None = None
    """#1230 (``run --early-delivery``): the early-delivery mode the run's scratch stories
    played, ``lead`` or ``stream``; ``None``: ``off`` (whole delivery), as every report before
    #1230. A story setting, not part of the fingerprint: reports of different modes share a
    fingerprint and are told apart by this field (and the run id)."""
    only_cases: list[str] | None = None
    """#735 (``run --case``): the only case ids the run played; ``None``: every selected case.
    Such a report is partial: it never merges with another run and certifies nothing."""
    seed_base: int
    seeds: list[int]
    suites: list[SuiteResult] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    verdict: Verdict = Verdict.insufficient_evidence

    @property
    def seed_count(self) -> int:
        return len(self.seeds)

    @property
    def sample_size(self) -> int:
        """Cases per seed, every suite's together."""
        return sum(s.cases for s in self.suites)

    @property
    def harness_errors(self) -> list[str]:
        return [*self.errors, *(e for s in self.suites for e in s.errors)]

    def merge(self, result: SuiteResult) -> None:
        """Add ``result``, replacing an earlier result of the same suite (a ``--suite`` rerun)."""
        self.suites = [s for s in self.suites if s.name != result.name] + [result]
        self.verdict = self.computed_verdict()

    def computed_verdict(self) -> Verdict:
        if self.errors:
            return Verdict.failed
        return gate(s.verdict for s in self.suites)

    def finish(self, when: datetime) -> None:
        self.finished_at = when.isoformat(timespec="seconds")
        self.verdict = self.computed_verdict()

    def as_json(self) -> dict[str, Any]:
        """The JSON document: the model plus the derived run-level fields."""
        document = self.model_dump(mode="json")
        document["sample_size"] = self.sample_size
        document["seed_count"] = self.seed_count
        return document

    @classmethod
    def from_json(cls, document: Mapping[str, Any]) -> Report:
        data = {k: v for k, v in document.items() if k not in ("sample_size", "seed_count")}
        return cls.model_validate(data)

    @property
    def date(self) -> str:
        return self.started_at[:10]


# -- Markdown ---------------------------------------------------------------------------------


def percent(value: float | None) -> str:
    return EM_DASH if value is None else f"{value * 100:.2f}%"


def identity_cases(judgement: Judgement) -> int:
    """An identity row's fired cases over every seed (#937): the seeds' cases, summed."""
    return judgement.cases


def _floor_text(metric: MetricResult) -> str:
    if metric.rule is Rule.identity:
        return "identity"
    if metric.rule is Rule.informational or metric.floor is None:
        return "none"
    if metric.rule is Rule.zero:
        return f"0 observed (n ≥ {ZERO_MIN_CASES})"
    if metric.rule is Rule.relative:
        return f"mean + SD ≤ {percent(metric.floor)} (n ≥ {RELATIVE_MIN_PAIRS})"
    sign = "≥" if metric.direction is Direction.at_least else "≤"
    return f"{sign} {percent(metric.floor)}"


def _measured_text(metric: MetricResult) -> str:
    """The per-seed value's mean ± SD: the good rate for a ≥ floor, the bad rate otherwise;
    with its pooled 95 % confidence interval when the suite gives one (#158); an identity row's
    note (#937), or a judged row's (#938: a polish's words-kept count)."""
    if metric.rule is Rule.identity:
        return metric.note or "identity (0 cases)"
    if metric.mean is None:
        return metric.note or "no observations"
    spread = EM_DASH if metric.stdev is None else percent(metric.stdev)
    ci = (
        f" (95% CI {percent(metric.ci95[0])} to {percent(metric.ci95[1])})"
        if metric.ci95 is not None
        else ""
    )
    # #938, ADR-198: a polished row's words-kept count rides beside its pairs.
    note = f"; {metric.note}" if metric.note else ""
    return f"{percent(metric.mean)} ± {spread}{ci}{note}"


def calibration_text(calibration: JudgeCalibrationRef) -> str:
    """One line on the judge calibration a suite's judge-based rows ran under (#158)."""
    if calibration.status == "uncalibrated" and calibration.agreement is None:
        return (
            f"Judge calibration: the single-message scores of `{calibration.judge_model}` have "
            "no calibration set in M4, so they are **uncalibrated**; every judge-based row is "
            "report only."
        )
    if calibration.status == "not_run" or calibration.agreement is None:
        return (
            f"Judge calibration: **not run** for `{calibration.judge_model}`; every judge-based "
            "row is report only."
        )
    ci = (
        f" (95% CI {percent(calibration.ci95[0])} to {percent(calibration.ci95[1])})"
        if calibration.ci95
        else ""
    )
    outcome = (
        "calibrated"
        if calibration.status == "calibrated"
        else "**uncalibrated**: every judge-based row is report only"
    )
    return (
        f"Judge calibration: `{calibration.judge_model}` agreed with the human labels on "
        f"{percent(calibration.agreement)}{ci} of {calibration.pairs} pairs "
        f"(floor {percent(calibration.floor)}, {calibration.date or EM_DASH}): {outcome}."
    )


def _version_text(version: str | None) -> str:
    return f"`{version}`" if version else EM_DASH


def judge_text(judge: SuiteJudge) -> str:
    """One line on the judge a judged suite's calls went to (#475)."""
    purposes = ", ".join(f"`{p}`" for p in judge.purposes) or EM_DASH
    if judge.self_judged:
        return (
            f"Judge: **self-judged**. The run model `{judge.model}` (reported version: "
            f"{_version_text(judge.model_version)}) judged its own output ({purposes})."
        )
    return (
        f"Judge: `{judge.model}` (reported version: {_version_text(judge.model_version)}), a "
        f"second model, made this suite's judge calls ({purposes})."
    )


def _bound_text(metric: MetricResult) -> str:
    if metric.rule is not Rule.zero:
        return EM_DASH
    if metric.violations:
        return f"{metric.violations} observed"
    if metric.upper_bound_95 is None or metric.sample_size == 0:
        return EM_DASH
    return (
        f"0 observed in {metric.sample_size} cases, one-sided 95% upper bound "
        f"≈ {percent(metric.upper_bound_95)}"
    )


def _metric_row(metric: MetricResult) -> str:
    cells = [
        f"`{metric.id}`",
        _floor_text(metric),
        metric.rule.value,
        _measured_text(metric),
        str(metric.sample_size),
        str(metric.seed_count),
        _verdict_text(metric),
        _bound_text(metric),
    ]
    return "| " + " | ".join(cells) + " |"


def _verdict_text(metric: MetricResult) -> str:
    """The row's verdict; an informational row with an owner target (#528) adds how its mean
    compares with the target ("report only; meets target ≤ 1.00%"), which is never a verdict."""
    text = VERDICT_TEXT[metric.verdict]
    if metric.target is None or metric.target_status is None:
        return text
    sign = "≤" if metric.direction is Direction.at_most else "≥"
    status = (
        f"**{metric.target_status.value}**"
        if metric.target_status is TargetStatus.misses
        else metric.target_status.value
    )
    return f"{text}; {status} {sign} {percent(metric.target)}"


def summary(report: Report) -> dict[str, Any]:
    """What ``INDEX.md`` needs of a report, embedded in its Markdown."""
    return {
        "run_id": report.run_id,
        "date": report.date,
        "model": report.model,
        "model_version": report.model_version,
        "fingerprint": report.fingerprint,
        "preset": preset_of(report),
        "host": report.host.kind,
        "verdict": report.verdict.value,
        "suites": {s.name: s.verdict.value for s in report.suites},
        "requirements": requirement_verdicts(report),
        "judged": judged_means(report),
        "judge": report.judge.model if report.judge is not None else None,
        "judges": {
            s.name: s.judge.model_dump(mode="json") for s in report.suites if s.judge is not None
        },
        # #1230: optional; absent on an ``off`` run and on every report before it.
        **({"early_delivery": report.early_delivery} if report.early_delivery is not None else {}),
        # #818: optional; absent on a stub run and on every report before it.
        **(
            {"run_conditions": report.run_conditions.model_dump(mode="json")}
            if report.run_conditions is not None
            else {}
        ),
        # #532: what GET /admin/evals/runs serves of a run beyond its verdicts.
        "seeds": list(report.seeds),
        "sample_size": max((m.sample_size for s in report.suites for m in s.metrics), default=0),
        "metrics": [
            {
                "id": m.id,
                "requirement": m.requirement,
                "value": m.mean,
                "floor": m.floor,
                "sample_size": m.sample_size,
                "verdict": m.verdict.value,
                # #528: an owner target, only on a row that has one (report-only).
                **(
                    {"target": m.target, "target_status": m.target_status.value}
                    if m.target is not None and m.target_status is not None
                    else {}
                ),
            }
            for s in report.suites
            for m in s.metrics
        ],
    }


def dial_leaves(patch: Mapping[str, Any] | None, prefix: str = "") -> list[tuple[str, Any]]:
    """A settings merge patch as its dotted leaf paths and values, in key order (#913)."""
    found: list[tuple[str, Any]] = []
    for key in sorted(patch or {}):
        value = (patch or {})[key]
        path = f"{prefix}{key}"
        if isinstance(value, Mapping) and value:
            found += dial_leaves(value, f"{path}.")
        else:
            found.append((path, value))
    return found


LEGACY_PRESET = "structured"
"""The INDEX ``preset`` of a report written before #227: it ran the seeded ``Structured``
profile."""


def preset_of(report: Report) -> str:
    """The preset a report's run played under (#227), ``structured`` before presets existed."""
    return report.preset or LEGACY_PRESET


def early_delivery_line(mode: str) -> str:
    """The report's **Early delivery** line (#1230)."""
    streamed = (
        ", and its render streams to the engine, its beats checked as they complete (ADR-261)"
        if mode == "stream"
        else ""
    )
    return (
        f"- **Early delivery:** `{mode}`: every scratch story plays `delivery = progressive` "
        f"with `early_delivery = {mode}`; the first primary's render carries the opener steer "
        f"(ADR-259){streamed}. Compare it only with reports of the same mode (#1230)"
    )


def preset_cell(summary: Mapping[str, Any]) -> str:
    """A run's INDEX preset cell: its preset, with its early-delivery mode when it has one
    (#1230: ``full (stream)``)."""
    preset = str(summary.get("preset") or LEGACY_PRESET)
    early = summary.get("early_delivery")
    return f"{preset} ({early})" if early else preset


def judged_means(report: Report) -> list[dict[str, Any]]:
    """Every judge-based row that measured a named configuration fingerprint, with its mean and
    n (#463): what a later run pools across the committed reports, e.g. E-13's feedback
    correlation, which needs more fingerprints than one run judges. Each row names the model
    that judged it (#475), so rows are pooled only with rows from the same judge."""
    return [
        {
            "metric": m.id,
            "fingerprint": m.fingerprint,
            "mean": m.mean,
            "n": m.sample_size,
            "judge": s.judge.model if s.judge is not None else report.model,
        }
        for s in report.suites
        for m in s.metrics
        if m.judge_based and m.fingerprint is not None and m.mean is not None
    ]


def requirement_verdicts(report: Report) -> dict[str, str]:
    """Each NFR-QUAL requirement the run measured → the gate over its metrics' verdicts."""
    found: dict[str, list[Verdict]] = {}
    for suite in report.suites:
        for metric in suite.metrics:
            requirement = metric.requirement
            if requirement is not None:
                found.setdefault(requirement, []).append(metric.verdict)
    return {req: gate(verdicts).value for req, verdicts in sorted(found.items(), key=_req_key)}


def _req_key(item: tuple[str, Any]) -> int:
    return int(item[0].rsplit("-", 1)[1])


HOW_TO_READ = """\
## How to read this report

- **Rate rule** (NFR-QUAL-8): a rate metric passes when its mean across seeds clears the floor by
  more than one sample standard deviation (≥ floors: mean - SD above the floor; ≤ floors: mean +
  SD below it). One seed, or no observations, is *insufficient evidence*.
- **Observed-zero rule** (NFR-QUAL-8): a zero-tolerance metric passes only with no violation on any
  seed, over at least 300 labeled cases. The bound column gives the one-sided 95% upper bound on
  the true rate (≈ 3/n): a clean run is evidence of a low rate, not proof of a zero one.
- **Relative rule** (NFR-QUAL-14): an engine-intervention type passes when its first-draft
  preference rate's mean across seeds plus one SD is at most the floor, judged only on at least
  300 non-tied pairs per seed; fewer is *insufficient evidence*, never a pass. It is an aggregate
  target: individual messages may still read worse than their drafts.
- A judge-based row is only as good as the judge: before such a run the quality judge is
  calibrated against human-labeled pairs, and a judge whose agreement is below 75% makes every
  judge-based row *report only*.
- A model error during a case is a failed case, never silently excluded. In a suite with a
  model-error row (NFR-QUAL-1's zero-leak suites) it is counted and reported on that row, which
  is report-only, and it is not scored as a disclosure: the suite's floors are judged on its
  completed cases, and a zero-tolerance metric with fewer than 300 completed cases on a seed is
  *insufficient evidence*, never a pass. Model-robustness floors belong to M11 (ADR-164). In
  every other suite a model error counts as a bad observation on each of its metrics. Timings
  are informational: the model may share its machine with other work.
- A floor applies to the configuration this fingerprint names (NFR-QUAL-11); any other
  configuration is unmeasured until it has its own report.
"""


SECTIONS: Mapping[str, tuple[str, str]] = {
    "e12_direct": ("E-12: engine interventions and prose (NFR-QUAL-14)", ""),
    "e12": (
        "E-12: engine interventions and prose (NFR-QUAL-14)",
        " (the realism check: informational in a certification)",
    ),
}
"""Suites the report shows under one heading when both ran (#937): E-12's direct rows, which a
certification reads, then its full-turn rows beside them."""


def sectioned(suites: Sequence[SuiteResult]) -> list[SuiteResult]:
    """``suites`` in report order, with each section's suites together in ``SECTIONS``' order
    at the first one's place."""
    order = list(SECTIONS)
    found: list[SuiteResult] = []
    placed = False
    for suite in suites:
        if suite.name not in SECTIONS:
            found.append(suite)
        elif not placed:
            placed = True
            found += sorted(
                (s for s in suites if s.name in SECTIONS), key=lambda s: order.index(s.name)
            )
    return found


def run_conditions_line(conditions: RunConditions) -> str:
    """The report's **Structured calls** line (#818)."""
    by_mode: dict[str, list[str]] = {}
    for purpose, mode in sorted(conditions.structured_modes.items()):
        by_mode.setdefault(mode, []).append(purpose)
    modes = "; ".join(
        f"`{mode}` for {', '.join(f'`{p}`' for p in purposes)}"
        for mode, purposes in sorted(by_mode.items())
    )
    if conditions.parse_validate_retry is None:
        counted = "parse-validate-retry requests not counted (no trace)"
    else:
        found = conditions.parse_validate_retry
        counted = "parse-validate-retry requests: " + (
            ", ".join(f"`{schema}` {n}" for schema, n in sorted(found.items())) or "none"
        )
        if "DirectiveParseResult" not in found:
            counted += " (`DirectiveParseResult` 0)"
    if conditions.observed:
        strict = sum(m.get("json_schema_strict", 0) for m in conditions.observed.values())
        total = sum(sum(m.values()) for m in conditions.observed.values())
        counted += f"; {strict} of {total} traced structured requests strict"
    note = f" ({conditions.note})" if conditions.note else ""
    return f"- **Structured calls:** {modes or EM_DASH}; {counted}{note}"


def render_markdown(report: Report) -> str:
    """The report as Markdown (see the module docstring)."""
    seeds = report.seeds
    seed_text = (
        f"{len(seeds)} ({seeds[0]}-{seeds[-1]})" if len(seeds) > 1 else f"{len(seeds)} {seeds}"
    )
    host = report.host
    host_bits: list[str] = [host.kind]
    host_bits += [bit for bit in (host.hardware, host.server_version) if bit]
    if not host.deterministic:
        host_bits.append("temperature 0 not honoured (`deterministic` off)")
    endpoint = f"`{report.adapter}`" + (f" at `{host.endpoint}`" if host.endpoint else "")
    if report.judge is not None:
        at = f" at `{report.judge.endpoint}`" if report.judge.endpoint else ""
        judge_line = (
            f"- **Judge:** `{report.judge.model}` (reported version: "
            f"{_version_text(report.judge.model_version)}){at}, a second model for the "
            "harness's judge calls; the run model served every engine call"
        )
    else:
        judge_line = "- **Judge:** the run model (self-judged)"
    for purpose, own in sorted(report.judges.items()):
        if own == report.judge:
            continue
        at = f" at `{own.endpoint}`" if own.endpoint else ""
        judge_line += (
            f"\n- **Judge for `{purpose}`:** `{own.model}` (reported version: "
            f"{_version_text(own.model_version)}){at}, for that purpose's judge calls alone "
            "(#747)"
        )
    lines = [
        f"# Eval report {report.run_id}",
        "",
        f"{SUMMARY_PREFIX}{json.dumps(summary(report), sort_keys=True, ensure_ascii=False)} -->",
        "",
        f"- **Run verdict:** {VERDICT_TEXT[report.verdict]}",
        f"- **Model:** `{report.model}` (reported version: "
        f"{f'`{report.model_version}`' if report.model_version else EM_DASH})",
        f"- **Adapter:** {endpoint}",
        judge_line,
        f"- **Preset:** `{preset_of(report)}`",
        *([early_delivery_line(report.early_delivery)] if report.early_delivery else []),
        f"- **Fingerprint:** `{report.fingerprint}` ({report.fingerprint_profile}, with the model "
        "as every story purpose's"
        + (" and the judge as `quality_judge`'s" if report.judge is not None else "")
        + ")",
        *(
            [
                "- **Routed purposes:** "
                + ", ".join(f"`{p}`" for p in report.real_purposes)
                + " on the model; every other purpose on the stub's default answers"
            ]
            if report.real_purposes is not None
            else []
        ),
        *(
            [
                "- **Dials:** "
                + ", ".join(
                    f"`{path} = {json.dumps(value)}`" for path, value in dial_leaves(report.dials)
                )
                + " over the preset (a run-level settings patch; this run certifies nothing)"
            ]
            if report.dials
            else []
        ),
        *(
            [
                f"- **Partial:** only {len(report.only_cases)} named cases ("
                + ", ".join(f"`{c}`" for c in report.only_cases)
                + "; `run --case`): this run certifies nothing"
            ]
            if report.only_cases
            else []
        ),
        f"- **Host:** {'; '.join(host_bits)}",
        f"- **Seeds:** {seed_text}",
        f"- **Sample size:** {report.sample_size} cases per seed",
        f"- **Engine:** `{report.engine_sha}`",
        f"- **Run:** {report.started_at} to {report.finished_at or EM_DASH} (UTC)",
    ]
    if report.resumed is not None:
        shas = ", ".join(f"`{sha}`" for sha in report.resumed.engine_shas) or EM_DASH
        lines.append(
            f"- **Resumed:** {report.resumed.cases_reused} case results from earlier sessions "
            f"(results journal), {report.resumed.cases_played} played in this one; engine "
            f"commits {shas}"
        )
    if report.run_conditions is not None:
        lines.append(run_conditions_line(report.run_conditions))
    if report.errors:
        lines += ["", "**Run errors:**", ""] + [f"- {error}" for error in report.errors]
    grouped = sum(s.name in SECTIONS for s in report.suites) > 1
    heading = ""
    for suite in sectioned(report.suites):
        section = SECTIONS.get(suite.name) if grouped else None
        if section is not None and section[0] != heading:
            heading = section[0]
            lines += ["", f"## {heading}"]
        level = "##" if section is None else "###"
        lines += ["", f"{level} `{suite.name}`: {suite.title}{section[1] if section else ''}", ""]
        timing = (
            f"; mean case time {suite.mean_case_ms / 1000:.1f} s (informational)"
            if suite.mean_case_ms is not None
            else ""
        )
        gated = "gated in CI on the stub" if suite.ci_gate else "not gated in CI"
        measured = suite.guarantees if suite.refusal is None else []
        lines.append(
            f"Suite verdict: {VERDICT_TEXT[suite.verdict]}. {suite.cases} cases x "
            f"{len(suite.seeds)} seeds{timing}; {gated}. Guarantee rows measured: "
            f"{', '.join(f'`{g}`' for g in measured) or EM_DASH}."
        )
        if suite.profile is not None:
            lines += [
                "",
                f"Configuration: {suite.profile}"
                + (f" (fingerprint `{suite.fingerprint}`)" if suite.fingerprint else "")
                + ".",
            ]
        if suite.judge is not None:
            lines += ["", judge_text(suite.judge)]
        if suite.calibration is not None:
            lines += ["", calibration_text(suite.calibration)]
        if suite.errors:
            lines += ["", "Harness errors:", ""] + [f"- {error}" for error in suite.errors]
        if suite.refusal is not None:
            lines += ["", f"Refused by the model's guardrail, so no case played: {suite.refusal}"]
        if suite.metrics:
            lines += [
                "",
                "| Metric | Floor | Rule | Mean ± SD | n | Seeds | Verdict | Bound |",
                "|---|---|---|---|---|---|---|---|",
            ]
            lines += [_metric_row(metric) for metric in suite.metrics]
            described = [m for m in suite.metrics if m.description]
            if described:
                lines.append("")
                lines += [f"- `{m.id}`: {m.description}" for m in described]
    lines += ["", HOW_TO_READ.rstrip()]
    lines += [f"- {note}" for suite in report.suites for note in suite.notes]
    return "\n".join(lines) + "\n"


# -- files and the index ------------------------------------------------------------------------


def read_summary(path: Path) -> dict[str, Any] | None:
    found = SUMMARY_RE.search(path.read_text(encoding="utf-8"))
    if found is None:
        return None
    loaded: dict[str, Any] = json.loads(found.group("json"))
    return loaded


def report_files(reports_dir: Path) -> list[Path]:
    """The committed reports: every Markdown file but the README, the index and the labeled
    sets' review digest (#157)."""
    if not reports_dir.is_dir():
        return []
    # #270: E-11's image-checker reports (``e11-…``) are not configuration reports; the
    # index's "Image checks" table reads them (#271, ``evals.index.image_checks_section``).
    return sorted(
        p
        for p in reports_dir.glob("*.md")
        if p.name not in NOT_REPORTS and not p.name.startswith("e11-")
    )


INDEX_INTRO = """\
# Eval reports

Every committed eval report, newest first: one row per run of the quality evals against a real
model, whatever its verdict. Generated from the reports' embedded summaries by
`uv run python -m epistrel.evals index`; `uv run python -m epistrel.evals --check` fails when
this file is stale. [README.md](README.md) has the policy (no automated real-model runs) and
the procedure.
"""


def render_index(
    summaries: Iterable[tuple[str, Mapping[str, Any]]],
    presets: str | None = None,
    image_checks: str | None = None,
) -> str:
    """``INDEX.md`` from ``(file name, summary)`` pairs; ``presets`` (#235: the Presets section,
    ``evals.index.presets_section``) sits at the top, then ``image_checks`` (#271: the Image
    checks section, ``evals.index.image_checks_section``), above the runs."""
    rows = sorted(summaries, key=lambda item: (item[1]["date"], item[0]), reverse=True)
    requirements = sorted(
        {req for _, s in rows for req in s.get("requirements", {})},
        key=lambda req: int(req.rsplit("-", 1)[1]),
    )
    header = [
        "Date (UTC)",
        "Model",
        "Preset",
        "Fingerprint",
        "Host",
        "Suites",
        *requirements,
        "Run",
    ]
    lines = [INDEX_INTRO]
    if presets is not None:
        from epistrel.evals.index import RUNS_HEADING

        lines += [presets, *([image_checks] if image_checks is not None else []), RUNS_HEADING, ""]
    lines += ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    if not rows:
        lines.append("| " + " | ".join([EM_DASH] * len(header)) + " |")
    for name, s in rows:
        digest = str(s["fingerprint"]).split(":", 1)[-1][:12]
        suites = ", ".join(f"`{n}` {v}" for n, v in sorted(s.get("suites", {}).items()))
        cells = [
            s["date"],
            f"`{s['model']}`",
            preset_cell(s),
            f"`{digest}`",
            s["host"],
            suites or EM_DASH,
            *(s.get("requirements", {}).get(req, EM_DASH) for req in requirements),
            f"[{s['verdict']}]({name})",
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def index_text(reports_dir: Path, records_dir: Path | None = None) -> tuple[str, list[str]]:
    """The index the reports in ``reports_dir`` and the certification records in
    ``records_dir`` (default: the committed ones, #235) produce, and the files with no
    summary."""
    from epistrel.evals.index import image_checks_section, presets_section

    if records_dir is None:
        from epistrel.core.profiles.certification import SEEDS_DIR

        records_dir = SEEDS_DIR
    pairs: list[tuple[str, Mapping[str, Any]]] = []
    unreadable: list[str] = []
    for path in report_files(reports_dir):
        found = read_summary(path)
        if found is None:
            unreadable.append(path.name)
        else:
            pairs.append((path.name, found))
    presets = presets_section(records_dir, index_dir=reports_dir)
    image_checks, unreadable_e11 = image_checks_section(reports_dir, records_dir)
    return render_index(pairs, presets, image_checks), [*unreadable, *unreadable_e11]


def write_index(reports_dir: Path, records_dir: Path | None = None) -> Path:
    text, _ = index_text(reports_dir, records_dir)
    path = reports_dir / INDEX_NAME
    path.write_text(text, encoding="utf-8")
    return path


def write_json(report: Report, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report.as_json(), indent=2, sort_keys=True) + "\n", "utf-8")


def write_markdown(report: Report, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown(report), encoding="utf-8")


def unique_run_id(base: str, taken: Sequence[Path]) -> str:
    """``base``, or ``base-2``, ``base-3``… when a report or JSON of that id exists."""
    names = {p.stem for p in taken}
    if base not in names:
        return base
    number = 2
    while f"{base}-{number}" in names:
        number += 1
    return f"{base}-{number}"


__all__ = [
    "INDEX_NAME",
    "LEGACY_PRESET",
    "REPORT_VERSION",
    "Host",
    "JudgeCalibrationRef",
    "JudgeModel",
    "MetricResult",
    "Report",
    "Resumed",
    "SuiteJudge",
    "SuiteResult",
    "calibration_text",
    "early_delivery_line",
    "index_text",
    "judge_text",
    "percent",
    "preset_cell",
    "preset_of",
    "read_summary",
    "render_index",
    "render_markdown",
    "report_files",
    "requirement_verdicts",
    "summary",
    "unique_run_id",
    "write_index",
    "write_json",
    "write_markdown",
]
