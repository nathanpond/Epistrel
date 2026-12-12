"""Eval suites and their registry (#134).

A suite names its metrics (``gate.Metric``: id, rule, floor, direction), the ``GUARANTEES``
rows (#132) it measures, whether CI gates on its stub run (``ci_gate``: its stub floors are
deterministic), and its labeled set: ``evals/sets/<name>/cases.jsonl`` under ``--sets-dir``,
one JSON object per line, each validated by the suite's ``case_model`` (a malformed line fails
the suite with ``MalformedCase``, naming the line). ``evaluate`` plays one case through the
real code paths (``runner.CaseContext``: the in-process ``Engine``, scratch stories) and
returns an ``Outcome``: per metric, good, bad or not observed. ``stub_answers`` scripts the
stub adapter per case (``StubAdapter.case``), so a stub run exercises the harness end to end.

A suite may prepare deployment state its cases share (``setup``) and undo it (``teardown``,
always run). Suites register with ``@register``; the CLI names them by ``name`` (``smoke``;
#155's, #157's and #158's suites by their docs/04 ids: ``e02``, ``e01``, ``q01``, ``e12``, …).
After every seed, ``summarize`` may add a pooled confidence interval per metric and report notes
(#158). A suite whose rows come from the quality judge names them in ``judge_metrics``: the run
makes them ``report_only`` unless the judge is calibrated (``judge_calibration``).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from epistrel.evals.gate import Metric

if TYPE_CHECKING:
    from epistrel.core.context import RequestContext
    from epistrel.engine import Engine
    from epistrel.evals.runner import CaseContext
    from epistrel.orchestrator.models.stub import StubAdapter

CASES_FILE = "cases.jsonl"
CASE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$"


class MalformedCase(Exception):
    """A labeled set's line is not a valid case of its suite (or the set is missing)."""


class CaseModel(BaseModel):
    """The base of every suite's case schema: a stable id, unknown keys refused."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=CASE_ID_PATTERN)


@dataclass(frozen=True, slots=True)
class Counts:
    """A per-seed aggregate as good and bad observations (``Suite.aggregate``)."""

    good: int
    bad: int


@dataclass(frozen=True, slots=True)
class Value:
    """A per-seed aggregate that is a value over ``n`` cases (``Suite.aggregate``); ``None``
    when it is undefined on that seed (a constant side of a correlation)."""

    value: float | None
    n: int


type Aggregate = Counts | Value


@dataclass(frozen=True, slots=True)
class Summary:
    """What a suite adds after every seed (``Suite.summarize``, #158): per metric id, fields of
    its ``MetricResult`` (``ci95``: a pooled 95 % interval), and notes for the report."""

    metrics: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    notes: Sequence[str] = ()


@dataclass(frozen=True, slots=True)
class Outcome:
    """One case's observations: metric id → good (``True``), bad (``False``) or not observed
    (``None``, or absent), the output to keep for a failure's record, and its latency."""

    observations: Mapping[str, bool | None]
    output: str = ""
    detail: Mapping[str, Any] = field(default_factory=dict)


class Suite:
    """A labeled eval suite (see the module docstring); subclasses set the class attributes."""

    name: ClassVar[str]
    title: ClassVar[str]
    metrics: ClassVar[tuple[Metric, ...]]
    guarantees: ClassVar[tuple[str, ...]] = ()
    ci_gate: ClassVar[bool] = False
    reading_notes: ClassVar[tuple[str, ...]] = ()
    """Suite-specific scoring notes for the report's "How to read" section (#437)."""
    case_model: ClassVar[type[CaseModel]] = CaseModel
    set_path: ClassVar[str | None] = None
    """The labeled set's file under ``--sets-dir`` (default ``<name>/cases.jsonl``; #157's sets
    are named by what they label: ``entailment/cases.jsonl``, ``retrieval/recall.jsonl``)."""
    min_cases: ClassVar[int] = 1
    """The fewest cases the committed set may hold (#157's sizes; ``--check-sets``)."""
    judge_metrics: ClassVar[frozenset[str]] = frozenset()
    """The metrics whose values come from the quality judge (#158): an uncalibrated judge makes
    them ``report_only``."""
    judge_calibration: ClassVar[Literal["pairwise", "none"]] = "none"
    """``pairwise``: the suite's judge rows are pairwise judgements, which the stored pairwise
    calibration covers (a run fails fast without one for its judge model); ``none``: its judge
    rows (single-message scores, E-13) have no calibration set in M4 and are ``uncalibrated``."""
    dials: ClassVar[Mapping[str, Any] | None] = None
    """The settings merge patch the suite's stories run over the seeded profile (#179's M5
    modules), named by ``profile_label``; its result reports that configuration's fingerprint.
    ``None``: the seeded profile as it is."""
    profile_label: ClassVar[str | None] = None
    structured: ClassVar[bool] = True
    """Whether the suite plays structured turns (every suite but the Lite smoke, which creates
    Lite stories of its own and so applies under any configuration; #233)."""
    calls_per_case: ClassVar[int] = 1
    """The model calls one case makes, for a certification run's estimate (#233)."""
    plays_early_delivery: ClassVar[bool] = False
    """Whether the suite runs under an early-delivery mode other than ``off`` (#1230, ``run
    --early-delivery``): its cases play structured multi-character turns through
    ``scenes.structured``, whose stories then take progressive delivery and the mode, and its
    rows mean the same under every mode (E-06, the think-leak suite). Under ``lead`` or
    ``stream`` every other suite is ``not_applicable``."""
    requires: ClassVar[tuple[str, ...]] = ()
    """Modules (``schema.MODULES`` names) the suite needs on, beyond the structured pipeline
    and what its ``guarantees`` rows need (#227): a preset without one reports the suite
    ``not_applicable`` (``presets.needs``)."""
    model_error_metric: ClassVar[str | None] = None
    """The suite's model-error row (#179; an informational metric of ``metrics``): a case a
    ``ModelError`` ended observes it as bad and nothing else, so an error is never scored as a
    disclosure, and every completed case observes it as good (the runner fills it in). ``None``
    (M4's suites): a model error is bad on every metric (#134). Its denominator is the cases
    ``model_error_counted`` admits (#528); a guardrail refusal is never counted there."""
    standalone: ClassVar[bool] = False
    """A suite that certifies something other than an engine configuration (#270's E-11: an
    image checker) runs only on its own (``run --suite <name>``, its own runner): ``run --all``,
    preset certification and certification runs leave it out (``runnable``)."""
    set_optional: ClassVar[bool] = False
    """Whether ``--check-sets`` accepts the suite's set being absent (#270's E-11: its set is
    generated and approved on the owner's machine and committed with the run's evidence, #271);
    a set that exists is held to every rule."""
    judge_purposes: ClassVar[tuple[str, ...]] = ()
    """The purposes the suite's harness-side judge calls use (#475): E-03's ``entailment``,
    E-12/E-13's ``quality_judge``. A suite that names any is a **judged suite**. Its judge calls
    go through ``CaseContext.judge_models_for`` (that purpose's judge when one is set, #747),
    and its result records which model judged."""
    trusted_by: ClassVar[tuple[str, float] | None] = None
    """``(metric, threshold)`` (#747, ADR-204): the suite's floored rows count only when that
    report-only metric's mean across seeds (the judge's agreement with labelled pairs) is at
    least ``threshold``. Below it, or unmeasured, each floored row is ``report_only``, with a
    note quoting the agreement (``runner.trusted``). ``None``: no such gate."""

    @property
    def set_file(self) -> str:
        """``set_path``, else ``<name>/cases.jsonl``."""
        return self.set_path or f"{self.name}/{CASES_FILE}"

    def load(self, sets_dir: Path) -> list[CaseModel]:
        """The suite's cases from ``<sets_dir>/<set_file>``."""
        cases = self.load_file(sets_dir, self.set_file)
        ids = [case.id for case in cases]
        duplicates = sorted({i for i in ids if ids.count(i) > 1})
        if duplicates:
            raise MalformedCase(f"{self.name}: duplicate case ids {duplicates}")
        return cases

    def load_for(self, sets_dir: Path, *, live: bool) -> list[CaseModel]:
        """The cases a run plays: ``load`` by default. A suite whose stub run and real-model run
        play different sets overrides it (#938's E-12 direct mode: the scripted CI examples on
        the stub, the per-type live sets otherwise)."""
        return self.load(sets_dir)

    def load_file(self, sets_dir: Path, set_file: str) -> list[CaseModel]:
        """``set_file``'s cases, validated as ``load`` validates the suite's own set."""
        path = sets_dir / set_file
        if not path.is_file():
            raise MalformedCase(f"{self.name}: no labeled set at {path}")
        cases: list[CaseModel] = []
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                cases.append(self.case_model.model_validate(json.loads(line)))
            except (ValueError, ValidationError) as exc:
                reason = exc.errors()[0]["msg"] if isinstance(exc, ValidationError) else str(exc)
                raise MalformedCase(f"{self.name}: {path.name} line {number}: {reason}") from None
        if not cases:
            raise MalformedCase(f"{self.name}: {path} holds no cases")
        return cases

    def companions(self, sets_dir: Path, sample: int | None) -> list[CaseModel]:
        """Cases the suite plays besides its labeled set's, after ``--sample`` drew from the
        set (#201's E-09 plays a seeded sample of the approved ``scenarios`` cases for its
        pacing-health signal, bounded by ``sample``); none by default. A run given its cases
        in memory (``SuiteRun.cases``) plays only those."""
        return []

    async def evaluate(self, ctx: CaseContext, case: CaseModel) -> Outcome:
        raise NotImplementedError

    def stub_answers(self, case: CaseModel) -> Mapping[str, str]:
        """Purpose → the stub's answer for ``case`` (empty: the stub's default answers)."""
        return {}

    def script_stub(self, case: CaseModel, stub: StubAdapter) -> None:
        """Script the stub for ``case`` before a stub run: by default ``stub_answers`` through
        ``StubAdapter.case``. A suite whose case makes several calls of one purpose with
        different answers overrides it (``StubAdapter.when`` keyed on the case's
        ``X-Eval-Case`` line and a needle of the request; #157)."""
        for purpose, answer in self.stub_answers(case).items():
            stub.case(case.id, answer, purpose=purpose)

    def error_metrics(self, case: CaseModel) -> frozenset[str] | None:
        """The metrics a model error on ``case`` counts against (#530, ADR-194): the rates
        whose denominator the case's label puts it in, plus the report-only rows that count
        every case. The runner observes those as bad and leaves the rest unobserved, so an
        error never inflates a rate it could not have affected. ``None`` (the default) keeps
        #134's rule: the error is bad on every metric, so an undeclared suite is conservative."""
        return None

    def model_error_counted(self, case: CaseModel) -> bool:
        """Whether ``case`` is in the model-error row's denominator (#528): every case by
        default; a zero-leak suite counts its withheld cases only."""
        return True

    def error_detail(self, case: CaseModel) -> Mapping[str, Any]:
        """What an errored case adds to its outcome's ``detail`` for ``aggregate`` (#530): a
        suite whose aggregate sums labelled items from ``detail`` counts the case's labelled
        items as missed; nothing by default."""
        return {}

    def aggregate(self, outcomes: Sequence[Outcome]) -> Mapping[str, Aggregate]:
        """Per-seed values of metrics that are not one boolean per case, from one seed's
        outcomes: ``(good, bad)`` counts (micro recall over several relevant items a case) or
        a value with the cases it covers (``(value, n)``: a rank correlation). A metric named
        here takes this instead of the per-case tally; nothing by default."""
        return {}

    def summarize(self, outcomes: Sequence[Outcome], model: str) -> Summary:
        """After every seed, from all their outcomes: per-metric additions (a pooled
        confidence interval) and report notes for the run's ``model``; nothing by default."""
        return Summary()

    async def setup(self, engine: Engine, ctx: RequestContext) -> None:
        """Before the suite's first case (deployment state its cases share; #155's E-02
        proposes a dedicated test shape's threshold); nothing by default."""

    async def teardown(self, engine: Engine, ctx: RequestContext) -> None:
        """After its last case, even when one failed: undo ``setup``; nothing by default."""


SUITES: dict[str, Suite] = {}
"""Every registered suite by name, in registration order."""


def register[S: type[Suite]](cls: S) -> S:
    """Register one instance of the suite class ``cls`` under its ``name``."""
    if cls.name in SUITES:
        raise ValueError(f"suite {cls.name!r} is registered twice")
    SUITES[cls.name] = cls()
    return cls


def get_suites(names: Sequence[str] | None = None) -> list[Suite]:
    """The named suites (for ``None``: every registered one but the standalone suites, which
    run only when named); ``KeyError`` for an unknown name."""
    if names is None:
        return runnable()
    return [SUITES[name] for name in names]


def runnable() -> list[Suite]:
    """Every registered suite a configuration's run plays: all but the ``standalone`` ones."""
    return [suite for suite in SUITES.values() if not suite.standalone]


# The suites shipped with the engine register on import.
from epistrel.evals.suites import e01_entailment as _e01  # noqa: E402, F401
from epistrel.evals.suites import e01_viewpoint as _e01v  # noqa: E402, F401
from epistrel.evals.suites import e02_escalation as _e02  # noqa: E402, F401
from epistrel.evals.suites import e03_consolidation as _e03  # noqa: E402, F401
from epistrel.evals.suites import e04_importance as _e04  # noqa: E402, F401
from epistrel.evals.suites import e05_salience as _e05  # noqa: E402, F401
from epistrel.evals.suites import e06_conformance as _e06  # noqa: E402, F401
from epistrel.evals.suites import e07_structured_output as _e07  # noqa: E402, F401
from epistrel.evals.suites import e09_time_estimation as _e09  # noqa: E402, F401
from epistrel.evals.suites import e10_claim_detection as _e10  # noqa: E402, F401
from epistrel.evals.suites import e11_image_policies as _e11  # noqa: E402, F401
from epistrel.evals.suites import e12_direct as _e12d  # noqa: E402, F401
from epistrel.evals.suites import e12_interventions as _e12  # noqa: E402, F401
from epistrel.evals.suites import e13_signals as _e13  # noqa: E402, F401
from epistrel.evals.suites import priv_think_leak as _think  # noqa: E402, F401
from epistrel.evals.suites import q01_recall as _q01  # noqa: E402, F401
from epistrel.evals.suites import q02_resolution as _q02  # noqa: E402, F401
from epistrel.evals.suites import q03_abstract as _q03  # noqa: E402, F401
from epistrel.evals.suites import q04_asymmetry as _q04  # noqa: E402, F401
from epistrel.evals.suites import q06_relationships as _q06  # noqa: E402, F401
from epistrel.evals.suites import smoke as _smoke  # noqa: E402, F401

__all__ = [
    "CASES_FILE",
    "SUITES",
    "Aggregate",
    "CaseModel",
    "Counts",
    "MalformedCase",
    "Outcome",
    "Suite",
    "Summary",
    "Value",
    "get_suites",
    "register",
    "runnable",
]
