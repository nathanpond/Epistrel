"""The eval runner (#134): one run of labeled suites against one model, through the real code
paths, with nothing written to any story it did not create.

**The engine.** A run uses an in-process ``Engine`` (the library surface; no credential) on the
adapter ``AdapterConfig.adapter`` names. Without an ``engine`` passed in it builds one over
``AdapterConfig.database_url``, or over a throwaway PostgreSQL started through testcontainers
when none is given (``tools.model_matrix.database``, which also migrates it); the run writes
the endpoint into that database's ``model_config`` (``default`` row: base URL, model, key and
a ``CALL_TIMEOUT_S`` per-call timeout, 210 s; no adapter retries), so the URL should name a
scratch database.
Before any case, a **preflight** probe (``ModelAccessLayer.probe``) checks the endpoint speaks
the protocol; an unreachable one raises ``EndpointUnavailable`` and nothing is reported. The
completing model's ``model`` field is the report's ``model_version``.

**Seeds.** Seed ``i`` of ``--seeds N`` is ``seed_base + i``. Each seed plays every case once, in
an order shuffled by the seed, inside ``eval_scope(case_id, seed)``: every model call carries
the seed (OpenAI ``seed``) and the case's ``X-Eval-Case`` line, so a stub run answers per case
(``Suite.stub_answers`` through ``StubAdapter.case``). ``sample`` keeps a subset drawn by
``seed_base``, the same on every seed. ``concurrency`` bounds the cases played at once.

**Scratch stories.** A case creates its stories through ``CaseContext.story``: owned by
``system:evals``, named ``scratch-eval-<run>-<case>-<seed>``, with the turn deadline raised to
300 s by a profile override (budgets unchanged). They are deleted through
``Engine.delete_story`` when the case ends, and a **sweep** deletes any story with that owner
and prefix before and after the run, so an interrupted run leaves nothing behind. The quality
judge (``CaseContext.judge``) refuses any story that is not one of the case's own. Creating and
deleting a story attaches and detaches its partitions, which takes table-level locks that a
concurrent case's commit would wait behind (#953, from #929's repro), so the run creates and
deletes scratch stories one at a time (``scratch_ddl_lock``); turns and commits stay concurrent.
A case's deletion refused ``StoryBusy`` (#947: a lock wait past the timeout) is retried under the
case's ``BusyRetry`` outside that lock (``Scratch._delete``), so it is no ``cleanup failed``.

**Isolation.** Before and after the run the runner counts, in every table with a ``story_id``
column, the rows of every story, and the stories themselves; once its scratch stories are gone
the counts must match. A mismatch is a run error (``Report.errors``): the run wrote to a story
it did not create. The harness never runs inside a turn: nothing in ``epistrel.core``, the
Orchestrator, the API or the ``Engine`` imports it (``[tool.importlinter]``).

**The quality judge** (#158; ``evals.judging``). ``CaseContext.judge``/``judge_score`` run the
``quality_judge`` purpose on a case's own scratch stories only (``NotScratch`` otherwise), each
call with its own budget, outside every turn. Before a suite with pairwise judge rows (E-12)
the run reads the stored judge calibration of its judge model (``calibration_path``), or
calibrates first (``calibrate``: ``run --all``); with none stored it raises
``CalibrationMissing`` before any case. A suite's judge rows (``Suite.judge_metrics``) are
``report_only`` unless that calibration is ``calibrated``, and each suite result names it.

**The judge model** (#475; ``evals.judge_model``). With ``AdapterConfig.judge_model`` set, the
harness's judge calls go to that model (``CaseContext.judge_models``): E-03's entailment
judgement, E-12/E-13's ``quality_judge`` and the judge calibration, which is stored and looked up
under the judge model. Every engine call (turns, the verifier, consolidation, jobs) keeps the
run model. The judge's endpoint is probed in the preflight too, and its ``model`` field is its
reported version. The run's fingerprint then also names the judge as ``quality_judge``'s model
(``run_fingerprint``). Each judged suite's result records its judge, or that the run model
judged itself (``SuiteResult.judge``). On the stub the judge is a stub of its own, scripted like
the run's.

**Per-purpose routing** (#179). ``AdapterConfig.real_purposes`` names the purposes a real-model
run sends to the endpoint (``--real-purpose``, repeatable; ``None``: every purpose): every other
purpose is answered by a stub of the run's own, with its default answers, so a run can put
only ``generation`` on the local model. A suite's **scripted** calls (``CaseContext.scripted``:
a prelude a case plays before what it measures, #179's planted thought) go to that stub on
every run, scripted by the suite (``CaseContext.scripted_stub``). The fingerprint names the
stub as the model of every purpose the endpoint does not serve, and the report lists the routed
purposes (``Report.real_purposes``).

**Per-suite configuration** (#179). A suite whose stories run a configuration other than the
seeded profile's (``Suite.dials``, a settings merge patch over it; ``Suite.profile_label`` names
it) reports its own fingerprint of that configuration in its result (``SuiteResult.fingerprint``
and ``profile``).

**Early delivery** (#1230; ``presets.RUN_EARLY_DELIVERY``). ``AdapterConfig.early_delivery``
(``run --early-delivery``) other than ``off`` plays every structured scratch story with
``delivery = progressive`` and that ``early_delivery`` (``scenes.structured``), the API's own
early-delivery path: the opener steer and, under ``stream``, the streamed first render. A
real-model run's ``RoutedAdapter`` streams (``complete_stream``) to whichever adapter the call
routes to, so its streamed first render reaches the endpoint as the API's would; a stub run's
``StubAdapter`` streams itself. Only a suite that plays it (``Suite.plays_early_delivery``:
E-06 and the think-leak suite) runs under ``lead`` or ``stream``; every other suite is
``not_applicable`` with the reason. The mode is a run condition, never part of the
configuration fingerprint (it is a story setting, not a profile's): the report names it
(``Report.early_delivery``), the run id carries it (``default_run_id``), a resumed case's journal
scope carries it (``journal_scope``), and a certification run refuses it.

**Failures.** A ``ModelError`` during a case is a failed case, never a silent exclusion. A
suite with a model-error row (``Suite.model_error_metric``: NFR-QUAL-1's zero-leak suites, #179;
#528's ``*.render_error_rate``, over the withheld cases, a guardrail refusal left out) reports it
there, and the case observes nothing else: an error is not a disclosure, a missed
control or a repair, and the suite's floors are judged on its completed cases (the observed-zero
rule's 300 cases are completed ones: a seed short of them because of model errors is
``insufficient_evidence``, ``gate.judge``'s ``lost``). The row is report-only (the owner's
decision of 2026-10-24: model-robustness floors belong to M11, ADR-164). Every other suite (M4's)
observes the error as bad on the metrics its case's label puts it in (``Suite.error_metrics``,
#530, ADR-194: an error on an E-01 case labelled ``supported`` is a missed ``supported``, a
false contradiction, and never a false support) and leaves the rest unobserved; a suite that
declares nothing observes it as bad on every metric (#134). Either way the failure record's
``detail`` carries the error's code and its content-free details (``ERROR_DETAILS``: the
purpose, the reason, the attempts and the structural error codes). A ``GuardrailViolation``
is the model's verdict too (a model-assisted policy check refused the content,
FR-GUARD-10,11; #738): during a case it fails the case like a ``ModelError`` (``model_error``
``guardrail_violation``), and
during a suite's setup it fails the suite with no cases (``SuiteResult.refused``), the run going
on. Any other exception, or a malformed labeled set, is a **harness error**: the suite's verdict
is ``error``. Each failed case's inputs
and output go to ``failures`` (JSON lines, never committed) when a path is given.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import ipaddress
import json
import os
import random
import secrets
import time
import weakref
from collections import defaultdict
from collections.abc import (
    AsyncGenerator,
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

import epistrel.evals.judging as judges
from epistrel.config import Settings
from epistrel.core.context import RequestContext
from epistrel.core.db import make_engine
from epistrel.core.errors import GuardrailViolation, StoryNotFound
from epistrel.core.memory.story_partitions import count_rows, not_a_partition
from epistrel.core.profiles.fingerprint import ModelIdentity, RuntimeFacts, fingerprint
from epistrel.core.profiles.story import ProfileOverridesPatch
from epistrel.core.seeds import profiles as seeded_profiles
from epistrel.core.settings_schema import EARLY_DELIVERY_OFF, EarlyDelivery, merge_patch
from epistrel.core.stories import STORY_NAME_MAX, CreatedStory, StorySpec
from epistrel.engine import Engine
from epistrel.evals.busy import CURRENT as BUSY
from epistrel.evals.busy import BusyEngine, BusyRetry, Stopped, busy_engine, retrying
from epistrel.evals.gate import Rule, SeedTally, Verdict, gate, judge
from epistrel.evals.journal import Journal, case_digest
from epistrel.evals.judge_model import JudgeEndpoint, JudgeModels
from epistrel.evals.presets import (
    DEFAULT_PRESET,
    PRESETS,
    RUN_EARLY_DELIVERY,
    RUN_PRESET,
    Preset,
    PresetName,
    early_delivery_refusal,
    needs,
)
from epistrel.evals.report import (
    Host,
    JudgeCalibrationRef,
    JudgeModel,
    MetricResult,
    Report,
    Resumed,
    SuiteJudge,
    SuiteResult,
)
from epistrel.evals.run_conditions import run_conditions
from epistrel.evals.scenes import drop_partition, pin_embedding, sweep_partitions
from epistrel.evals.suites import CaseModel, Counts, MalformedCase, Outcome, Suite, Summary
from epistrel.evals.trace import CallTrace, CaseKey
from epistrel.orchestrator.embeddings.adapter import EMBEDDING
from epistrel.orchestrator.models import config as model_config
from epistrel.orchestrator.models.access import EVAL_SCOPE, ModelAccessLayer, eval_scope
from epistrel.orchestrator.models.adapter import (
    Message,
    ModelAdapter,
    ModelParams,
    ModelResult,
    ProbeResult,
    StreamingAdapter,
    StreamItem,
)
from epistrel.orchestrator.models.call_trace import STRUCTURED_MODEL
from epistrel.orchestrator.models.errors import ModelError
from epistrel.orchestrator.models.facts import TEMPLATE_HASHES
from epistrel.orchestrator.models.registry import (
    DEFAULT_MODEL_KEY,
    ENTAILMENT,
    GENERATION,
    QUALITY_JUDGE,
    STORY_PURPOSES,
    JudgeCriteria,
)
from epistrel.orchestrator.models.stub import STUB_MODEL, StubAdapter
from epistrel.tools import model_matrix
from epistrel.tools.generated import REPO_ROOT

JUDGE_PURPOSES: tuple[str, ...] = (ENTAILMENT.name, QUALITY_JUDGE.name)
"""The purposes the harness's own judge calls use (#747): E-03's ``entailment`` and E-12/E-13's
``quality_judge``. Each may have a judge of its own (``AdapterConfig.judge_for``)."""
PRINCIPAL = "system:evals"
"""The in-process principal every eval operation runs as (no credential: the library path)."""
SCRATCH_PREFIX = "scratch-eval-"
SCRATCH_DEADLINE_MS = 300_000
CALL_TIMEOUT_S = 210.0
"""The harness's per-call timeout (``model_config`` ``default``): 1.5 x the slowest cold strict
schema compile measured on api.anthropic.com (#785: ``RewriteParseResult``, 138.8 s), so a
first use of a schema is measured, not cut off. A call's own deadline still clamps it."""
DEFAULT_SEED_BASE = 20261008
DEFAULT_SEEDS = 2
DEFAULT_SETS_DIR = REPO_ROOT / "evals" / "sets"
BUILD_DIR = REPO_ROOT / "build" / "evals"
FINGERPRINT_PROFILE = seeded_profiles.FULL_NAME
FINGERPRINT_VERSION = seeded_profiles.FULL_VERSION
"""The fingerprint is the run's preset's (#227; by default Full, the seeded structured row at
its current version: the owner's decision of 2026-10-23 that every eval follows it; the
committed M4 baselines keep their ``Structured (M4) v1`` label), with the run's model as every
story purpose's (#109's ``fingerprint()``; the stub run's model is ``stub``), and, for a run
with a second judge model (#475), the judge as ``quality_judge``'s."""

type AdapterName = Literal["stub", "openai"]


class EndpointUnavailable(Exception):
    """The preflight probe failed: the endpoint is unreachable or does not speak the protocol."""


class NotScratch(Exception):
    """The quality judge was asked about a story that is not one of the eval's scratch stories."""


class CalibrationMissing(Exception):
    """A suite whose judge rows need the pairwise judge calibration was run with none stored for
    the run's judge model (#158): ``calibrate-judge`` (or ``run --all``) first."""


def calibration_path(config: AdapterConfig) -> Path:
    """Where the run's judge calibration is stored: ``docs/evals/judge-calibration.json`` for a
    real model (committed beside its reports), ``build/evals/`` for the stub."""
    if config.adapter == "stub":
        return BUILD_DIR / judges.CALIBRATION_FILE
    return REPO_ROOT / "docs" / "evals" / judges.CALIBRATION_FILE


@dataclass(frozen=True, slots=True)
class AdapterConfig:
    """Where a run's model calls go. ``stub``: the deterministic stub adapter; ``openai``: the
    OpenAI-compatible endpoint at ``base_url`` serving ``model``."""

    adapter: AdapterName = "stub"
    base_url: str | None = None
    model: str | None = None
    api_key: str = "lm-studio"
    embedding_model: str | None = None
    """An embedding model (``model_config:embedding``) at ``embedding_base_url``, else at
    ``base_url``: the retrieval suites embed their stories with it; ``None``: their vector arm
    does not run."""
    embedding_base_url: str | None = None
    """The embedding model's endpoint when it is not ``base_url`` (a hosted chat model has no
    embeddings API: the embeddings stay on a local server); ``None``: ``base_url``."""
    embedding_api_key: str | None = None
    """The embedding endpoint's key; ``None``: ``api_key``, or ``lm-studio`` with its own
    ``embedding_base_url``."""
    database_url: str | None = None
    hardware: str = ""
    server_version: str = ""
    host: Literal["ci", "local", "hosted"] | None = None
    """``ci``, ``local`` or ``hosted``; ``None``: ``hosted`` for an endpoint off this network
    (``is_hosted``, #757), else ``ci`` under CI, else ``local``. Never the machine's
    name: reports are committed to a public repository, so a host is described only by its
    kind and #54's hardware and server-version fields."""
    deterministic: bool | None = None
    """Whether the endpoint honours temperature 0 (#939, ADR-202): a ``repeat`` case's
    repeatability counts toward E-06's conformance only on such a host. ``None``: not for a
    hosted endpoint (api.anthropic.com is not), else yes (LM Studio and the stub are)."""
    judge_model: str | None = None
    """A second model for the harness's judge calls (#475); ``None``: the run model judges."""
    judge_base_url: str | None = None
    """The judge model's endpoint; ``None``: ``base_url``."""
    judge_api_key: str | None = None
    """The judge endpoint's key; ``None``: ``api_key``."""
    judge_for: tuple[tuple[str, JudgeEndpoint], ...] = ()
    """Per-purpose judges (#747, ``--judge-model-for P=M``): purpose → its judge, over
    ``judge_model`` for that purpose alone. Purposes are ``JUDGE_PURPOSES``."""
    real_purposes: tuple[str, ...] | None = None
    """The purposes a real-model run sends to the endpoint (#179); ``None``: every purpose.
    Every other purpose is answered by the run's stub (module docstring)."""
    preset: PresetName = DEFAULT_PRESET
    """The preset the run's scratch stories play under and its fingerprint names (#227)."""
    early_delivery: EarlyDelivery = EARLY_DELIVERY_OFF
    """The early-delivery mode the run's structured scratch stories play (#1230; the module
    docstring): ``off`` (whole delivery, as before), ``lead`` or ``stream``."""

    @property
    def model_name(self) -> str:
        return STUB_MODEL if self.adapter == "stub" else (self.model or "")

    def judge_endpoint_for(self, purpose: str) -> JudgeEndpoint | None:
        """``purpose``'s judge (#747): its own (``judge_for``), else the run's second judge
        model (#475); ``None``: the run model judges it."""
        own = dict(self.judge_for).get(purpose)
        if own is not None:
            return own
        if self.judge_model is None:
            return None
        return JudgeEndpoint(self.judge_model, self.judge_base_url, self.judge_api_key)

    def judge_name_for(self, purpose: str) -> str:
        """The model that judges ``purpose``: its judge, else the run's own model."""
        endpoint = self.judge_endpoint_for(purpose)
        return endpoint.model if endpoint is not None else self.model_name

    def self_judged_for(self, purpose: str) -> bool:
        return self.judge_endpoint_for(purpose) is None

    @property
    def judge_name(self) -> str:
        """The model that judges ``quality_judge`` (the calibration's and the fingerprint's
        judge): the judge model, else the run's own (#475, #747)."""
        return self.judge_name_for(QUALITY_JUDGE.name)

    @property
    def self_judged(self) -> bool:
        return self.self_judged_for(QUALITY_JUDGE.name)

    @property
    def quality_judge_model(self) -> str | None:
        """``quality_judge``'s second judge model, the one the fingerprint names (#475); ``None``
        when the run model judges it. A judge for ``entailment`` alone never enters the
        fingerprint (#747, ADR-204)."""
        endpoint = self.judge_endpoint
        return endpoint.model if endpoint is not None else None

    @property
    def judges(self) -> dict[str, JudgeEndpoint]:
        """Every judge purpose that has a judge of its own or the run's second judge model."""
        found = {p: self.judge_endpoint_for(p) for p in JUDGE_PURPOSES}
        return {p: e for p, e in found.items() if e is not None}

    @property
    def embedding_key(self) -> str:
        if self.embedding_api_key is not None:
            return self.embedding_api_key
        return "lm-studio" if self.embedding_base_url else self.api_key

    @property
    def judge_endpoint(self) -> JudgeEndpoint | None:
        """``quality_judge``'s judge (``judge_endpoint_for``)."""
        return self.judge_endpoint_for(QUALITY_JUDGE.name)


def run_fingerprint(
    model: str,
    dials: Mapping[str, Any] | None = None,
    *,
    judge: str | None = None,
    real_purposes: Collection[str] | None = None,
    preset: PresetName = DEFAULT_PRESET,
) -> str:
    """The fingerprint the run reports (``FINGERPRINT_VERSION``'s docstring): the seeded
    profile over the deployment's seeded defaults, as a fresh deployment runs it; with
    ``dials`` (a settings merge patch) the variant they make (#158's ``gated`` configuration).
    With ``judge`` (#475: a second judge model) it also names the judge as ``quality_judge``'s
    model. FR-PROF-16 lists every model purpose's identifier, and ``quality_judge`` is one.
    Without a judge, the fingerprint is unchanged. With ``real_purposes`` (#179) every other
    story purpose's model is the stub. ``preset`` (#227) names the profile (default Full, the
    seeded structured row's latest version): an ``"@strongest"`` route resolves to the run's
    model for that purpose, as every purpose's is."""
    chosen = PRESETS[preset]
    settings = chosen.effective(dials)
    models = {
        purpose: ModelIdentity(
            id=model if real_purposes is None or purpose in real_purposes else STUB_MODEL
        )
        for purpose in STORY_PURPOSES
    }
    if judge is not None:
        models[QUALITY_JUDGE.name] = ModelIdentity(id=judge)
    facts = RuntimeFacts(models=models, templates=TEMPLATE_HASHES)
    return fingerprint(
        profile_id=chosen.profile_id,
        version=chosen.version,
        settings=settings,
        facts=facts,
    )


def default_run_id(
    fingerprint_value: str,
    when: datetime,
    preset: PresetName | None = None,
    *,
    early_delivery: str = EARLY_DELIVERY_OFF,
) -> str:
    """``<preset>-<fingerprint[:12]>-<YYYY-MM-DD>`` (UTC; #227), or without the preset as
    before M7; the report writer adds ``-2``… on a clash. #1230: an early-delivery mode other
    than ``off`` follows the preset (``full-stream-…``), so a run of one mode never takes the id,
    or a ``--suite`` rerun's merge, of a run of another; ``off`` keeps the id as it was."""
    digest = fingerprint_value.split(":", 1)[-1]
    base = f"{digest[:12]}-{when.astimezone(UTC).strftime('%Y-%m-%d')}"
    if early_delivery != EARLY_DELIVERY_OFF:
        base = f"{early_delivery}-{base}"
    return base if preset is None else f"{preset}-{base}"


# -- per-purpose routing (#179) ---------------------------------------------------------------

SCRIPTED: contextvars.ContextVar[bool] = contextvars.ContextVar("evals_scripted", default=False)
"""Set inside ``CaseContext.scripted``: the block's model calls go to the run's stub."""
PINNED: contextvars.ContextVar[tuple[type[Any], ...]] = contextvars.ContextVar(
    "evals_pinned", default=()
)
"""Set inside ``CaseContext.pinned``: the block's calls whose response schema is one of these
(or a subclass) go to the run's stub (#936: E-12's direct mode pins the render, ``RenderedBeats``,
to the case's prepared draft; every other call of the turn stays on the run's model)."""


def pinned_call(response_schema: type[Any] | None) -> bool:
    """Whether a call with ``response_schema`` is pinned to the stub (``PINNED``). A structured
    call that sends no ``response_format`` (an endpoint not in JSON-schema mode, the schema in
    the prompt) passes ``None``; its schema is then the one ``STRUCTURED_MODEL`` names (#938:
    without it, a live run's render was never pinned)."""
    pins = PINNED.get()
    if not pins:
        return False
    schema = response_schema if response_schema is not None else STRUCTURED_MODEL.get()
    return isinstance(schema, type) and issubclass(schema, pins)


class RoutedAdapter:
    """A real-model run's adapter (module docstring): the purposes in ``real_purposes`` (every
    purpose for ``None``) go to ``real`` unless a scripted block is open; everything else to
    ``stub``, which answers with its defaults or what a suite scripted."""

    name = "routed"

    def __init__(
        self,
        real: ModelAdapter,
        stub: StubAdapter,
        real_purposes: Collection[str] | None = None,
    ) -> None:
        self.real = real
        self.stub = stub
        self.real_purposes = None if real_purposes is None else frozenset(real_purposes)

    def routes_real(self, purpose: str, response_schema: type[Any] | None = None) -> bool:
        if SCRIPTED.get() or pinned_call(response_schema):
            return False
        return self.real_purposes is None or purpose in self.real_purposes

    async def complete(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[Any] | None = None,
    ) -> ModelResult:
        real = self.routes_real(purpose, response_schema)
        target: ModelAdapter = self.real if real else self.stub
        return await target.complete(purpose, messages, params, response_schema)

    def complete_stream(
        self,
        purpose: str,
        messages: Sequence[Message],
        params: ModelParams,
        response_schema: type[Any] | None = None,
    ) -> AsyncGenerator[StreamItem]:
        """#1230: ``complete`` as a stream (``StreamingAdapter``), routed as ``complete`` routes
        (decided now, in the caller's context, so a scripted or pinned block holds): the
        target's own stream, or its whole answer as one item when it cannot stream (which the
        Model Access Layer joins as it joins a stream's end). Only the streamed first render of
        an early-delivery run (``stream``) calls it."""
        real = self.routes_real(purpose, response_schema)
        target: ModelAdapter = self.real if real else self.stub
        if isinstance(target, StreamingAdapter):
            return target.complete_stream(purpose, messages, params, response_schema)
        return _whole_stream(target, purpose, messages, params, response_schema)

    async def probe(self, purpose: str) -> ProbeResult:
        return await self.real.probe(purpose)

    async def aclose(self) -> None:
        await self.real.aclose()


async def _whole_stream(
    target: ModelAdapter,
    purpose: str,
    messages: Sequence[Message],
    params: ModelParams,
    response_schema: type[Any] | None,
) -> AsyncGenerator[StreamItem]:
    """A non-streaming adapter's answer as a stream (#1230): its text as one chunk, then the
    result."""
    result = await target.complete(purpose, messages, params, response_schema)
    if result.text:
        yield result.text
    yield result


@contextlib.contextmanager
def routed(engine: Engine, config: AdapterConfig) -> Iterator[None]:
    """A real-model run's engine on a ``RoutedAdapter`` for the run (restored afterwards); a
    stub run's untouched."""
    if config.adapter == "stub":
        yield
        return
    layer = engine.models
    before = layer.adapter
    layer.adapter = RoutedAdapter(before, StubAdapter(), config.real_purposes)
    try:
        yield
    finally:
        layer.adapter = before


def scripted_stub(engine: Engine) -> StubAdapter:
    """The stub a scripted block's calls reach: the engine's own on a stub run, the routed
    adapter's on a real one."""
    adapter = engine.models.adapter
    if isinstance(adapter, RoutedAdapter):
        return adapter.stub
    return engine.models.stub


# -- scratch stories --------------------------------------------------------------------------


def _ctx() -> RequestContext:
    return RequestContext(principal=PRINCIPAL)


async def scratch_story_ids(db: AsyncEngine) -> list[str]:
    """Every story a sweep deletes: owned by ``system:evals`` and named ``scratch-eval-…``."""
    async with db.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT id FROM stories WHERE owner_principal = :owner "
                "AND name LIKE :prefix ORDER BY id"
            ),
            {"owner": PRINCIPAL, "prefix": f"{SCRATCH_PREFIX}%"},
        )
        return [str(row[0]) for row in rows]


_DDL_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


def scratch_ddl_lock() -> asyncio.Lock:
    """The lock every scratch-story creation and deletion holds (#953): one per event loop, so
    one per eval run, and never a lock bound to another loop (a test's loop is its own)."""
    loop = asyncio.get_running_loop()
    lock = _DDL_LOCKS.get(loop)
    if lock is None:
        lock = _DDL_LOCKS[loop] = asyncio.Lock()
    return lock


async def sweep(engine: Engine) -> int:
    """Delete every scratch story (an interrupted run's included); the number deleted."""
    found = await scratch_story_ids(engine.db)
    for story_id in found:
        async with scratch_ddl_lock():
            await engine.delete_story(_ctx(), story_id)
            await drop_partition(engine, story_id)  # #970: no worker drops it
    async with scratch_ddl_lock():
        await sweep_partitions(engine)  # #970: and whatever an earlier drop left
    return len(found)


class Scratch:
    """The scratch stories of one case: created, checked and deleted through the ``Engine``."""

    def __init__(self, engine: Engine, label: str) -> None:
        self.engine = engine
        self.label = label
        self.ids: list[str] = []

    async def create(self, spec: StorySpec) -> CreatedStory:
        name = f"{SCRATCH_PREFIX}{self.label}-{len(self.ids) + 1}"[:STORY_NAME_MAX]
        async with scratch_ddl_lock():
            created = await self.engine.create_story(_ctx(), spec.model_copy(update={"name": name}))
        self.ids.append(created.story_id)
        override = ProfileOverridesPatch.model_validate(
            {"settings": {"budgets": {"deadline_ms": SCRATCH_DEADLINE_MS}}, "ignore_warnings": True}
        )
        await self.engine.set_profile_overrides(_ctx(), created.story_id, override)
        return created

    def require(self, story_id: str) -> None:
        if story_id not in self.ids:
            raise NotScratch(f"story {story_id} is not one of this eval case's scratch stories")

    async def delete_all(self) -> None:
        while self.ids:
            story_id = self.ids.pop()
            try:
                await self._delete(story_id)
            except BaseException:
                self.ids.append(story_id)  # #947: kept for the run's closing sweep
                raise

    async def _delete(self, story_id: str) -> None:
        """#947: one scratch deletion, retried on ``StoryBusy`` under the case's ``BusyRetry``
        (#929) outside ``scratch_ddl_lock``: each attempt holds the lock for its own call only,
        through the unwrapped engine (a retry inside the lock would hold it through the
        backoff). A retry that finds the story gone counts as deleted (the refused attempt's
        deletion landed after all)."""
        engine = self.engine
        direct = engine.unwrapped if isinstance(engine, BusyEngine) else engine
        attempts = 0

        async def once() -> None:
            nonlocal attempts
            attempts += 1
            async with scratch_ddl_lock():
                try:
                    await direct.delete_story(_ctx(), story_id)
                except StoryNotFound:
                    if attempts == 1:
                        raise
                await drop_partition(engine, story_id)  # #970: no worker drops it

        await retrying(once)


@dataclass
class CaseContext:
    """What a suite's ``evaluate`` plays a case with: the engine, its scratch stories, and the
    seed and run it belongs to."""

    engine: Engine
    scratch: Scratch
    seed: int
    run_id: str
    model: str = ""
    """The run's model (``AdapterConfig.model_name``): what a suite's fingerprints name."""
    judge_layers: Mapping[str, ModelAccessLayer] = field(default_factory=dict)
    """Per judge purpose, its judge's Model Access Layer (#475, #747); a purpose it does not
    name is judged by the run's own."""
    judge_model: str = ""
    """The model that judges ``quality_judge`` (``AdapterConfig.judge_name``); empty: ``model``."""
    deterministic: bool = True
    """Whether the endpoint honours temperature 0 (``deterministic_of``, #939)."""

    @property
    def models(self) -> ModelAccessLayer:
        return self.engine.models

    @property
    def judge_models(self) -> ModelAccessLayer:
        """Where the harness's ``quality_judge`` calls go (#475): the judge model's layer, else
        the run's. Engine calls never use it."""
        return self.judge_models_for(QUALITY_JUDGE.name)

    def judge_models_for(self, purpose: str) -> ModelAccessLayer:
        """Where the harness's ``purpose`` judge calls go (#747): that purpose's judge's layer,
        else the run's own."""
        return self.judge_layers.get(purpose) or self.engine.models

    @property
    def principal(self) -> RequestContext:
        return _ctx()

    async def story(self, spec: StorySpec) -> CreatedStory:
        """A new scratch story (see the module docstring)."""
        return await self.scratch.create(spec)

    async def judge(
        self,
        story_id: str,
        a: str,
        b: str,
        criteria: JudgeCriteria = "voice_readability",
        *,
        key: str = "pair",
    ) -> judges.PairJudgement:
        """One ``quality_judge`` pairwise judgement, in both orders, of two passages from
        scratch story ``story_id`` (``judging.compare``; ``key`` names the pair within the case:
        its eval scope is ``<case>.<key>``); ``NotScratch`` for any other story (the judge never
        reads a live story)."""
        self.scratch.require(story_id)
        return await judges.compare(self.judge_models, a, b, criteria, case_id=self.scope_id(key))

    async def judge_score(
        self,
        story_id: str,
        message: str,
        reference: str,
        criteria: JudgeCriteria,
        *,
        key: str = "score",
    ) -> int | None:
        """One ``quality_judge`` score (1-5) of a message from scratch story ``story_id``
        against ``reference`` (``judging.score``); ``NotScratch`` for any other story."""
        self.scratch.require(story_id)
        return await judges.score(
            self.judge_models, message, reference, criteria, case_id=self.scope_id(key)
        )

    @contextlib.contextmanager
    def scripted(self) -> Iterator[None]:
        """A block whose model calls go to the run's stub on every run (module docstring):
        a case's scripted prelude."""
        token = SCRIPTED.set(True)
        try:
            yield
        finally:
            SCRIPTED.reset(token)

    @contextlib.contextmanager
    def pinned(self, schemas: Collection[type[Any]]) -> Iterator[None]:
        """A block whose calls answering one of ``schemas`` go to the run's stub on every run,
        while every other call stays on the run's model (#936)."""
        token = PINNED.set((*PINNED.get(), *schemas))
        try:
            yield
        finally:
            PINNED.reset(token)

    @property
    def scripted_stub(self) -> StubAdapter:
        """The stub ``scripted`` and ``pinned`` blocks reach (``runner.scripted_stub``)."""
        return scripted_stub(self.engine)

    def scope_id(self, key: str) -> str:
        """``<case>.<key>``: the eval scope of one judge call of this case (a stub run scripts
        it by this id: ``judging.script_pair``/``script_score``)."""
        scope = EVAL_SCOPE.get()
        case = scope.case_id if scope is not None else self.run_id
        return f"{case}.{key}"


# -- isolation --------------------------------------------------------------------------------


async def story_rows(db: AsyncEngine) -> dict[str, int]:
    """Per table with a ``story_id`` column, its rows that belong to a story; and the stories."""
    async with db.connect() as conn:
        tables = [
            str(row[0])
            for row in await conn.execute(
                text(
                    "SELECT table_name FROM information_schema.columns "  # noqa: S608 - a fixed catalog predicate
                    "WHERE table_schema = 'public' AND column_name = 'story_id' "
                    f"AND {not_a_partition()} ORDER BY table_name"
                )
            )
        ]
    # #784: ``memories`` is counted partition by partition (``count_rows``).
    counts = {table: await count_rows(db, table, "story_id IS NOT NULL") for table in tables}
    async with db.connect() as conn:
        counts["stories"] = int(
            (await conn.execute(text("SELECT count(*) FROM stories"))).scalar_one()
        )
        return counts


def isolation_problems(before: Mapping[str, int], after: Mapping[str, int]) -> list[str]:
    """The tables whose story rows changed across the run (empty when none did)."""
    return [
        f"{table}: {before.get(table, 0)} story rows before the run, {after.get(table, 0)} after"
        for table in sorted(set(before) | set(after))
        if before.get(table, 0) != after.get(table, 0)
    ]


# -- the run ----------------------------------------------------------------------------------


def is_hosted(base_url: str | None) -> bool:
    """Whether ``base_url`` is a provider's endpoint (#757): a host name that is not
    ``localhost`` or ``*.local``, or an address that is not loopback, private or link-local."""
    if not base_url:
        return False
    name = (urlsplit(base_url).hostname or "").lower()
    if not name or name == "localhost" or name.endswith((".localhost", ".local")):
        return False
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return True
    return not (address.is_loopback or address.is_private or address.is_link_local)


def deterministic_of(config: AdapterConfig) -> bool:
    """Whether the run's endpoint honours temperature 0 (``AdapterConfig.deterministic``)."""
    if config.deterministic is not None:
        return config.deterministic
    return not (config.adapter == "openai" and is_hosted(config.base_url))


def host_of(config: AdapterConfig) -> Host:
    hosted = config.adapter == "openai" and is_hosted(config.base_url)
    kind = config.host or ("hosted" if hosted else "ci" if os.environ.get("CI") else "local")
    return Host(
        kind=kind,
        deterministic=deterministic_of(config),
        hardware=config.hardware,
        server_version=config.server_version,
        endpoint=config.base_url if config.adapter == "openai" else None,
    )


def make_settings(dsn: str, adapter: AdapterName, ledger_dir: Path) -> Settings:
    return Settings.model_validate(
        {
            "database_url": dsn,
            "model_adapter": adapter,
            "config_key": Fernet.generate_key().decode(),
            # The harness calls the library in process; no REST call needs this credential.
            "service_credentials": [secrets.token_urlsafe(32)],
            # A scratch database has its own erasure ledger, never the deployment's.
            "erasure_ledger_dir": str(ledger_dir),
        }
    )


@contextlib.asynccontextmanager
async def engine_for(config: AdapterConfig, engine: Engine | None) -> AsyncIterator[Engine]:
    """``engine``, or an in-process ``Engine`` over the run's database (module docstring)."""
    if engine is not None:
        yield engine
        return
    import tempfile

    async with model_matrix.database(config.database_url) as dsn:
        with tempfile.TemporaryDirectory(prefix="epistrel-evals-ledger-") as ledger:
            settings = make_settings(dsn, config.adapter, Path(ledger))
            db = make_engine(settings)
            built = Engine(settings, db)
            try:
                yield built
            finally:
                await built.models.aclose()
                await db.dispose()


async def preflight(engine: Engine, config: AdapterConfig) -> str | None:
    """Point the engine at the endpoint and probe it; the completing model's reported name."""
    if config.adapter == "openai":
        if not config.base_url or not config.model:
            raise EndpointUnavailable("an openai run needs --base-url and --model")
        await model_config.write_config(
            engine.db,
            DEFAULT_MODEL_KEY,
            keybox=engine.models.keybox,
            principal=PRINCIPAL,
            base_url=config.base_url,
            model=config.model,
            api_key=config.api_key,
            params=ModelParams(timeout=CALL_TIMEOUT_S),
        )
        if config.embedding_model:
            await model_config.write_config(
                engine.db,
                EMBEDDING,
                keybox=engine.models.keybox,
                principal=PRINCIPAL,
                base_url=config.embedding_base_url or config.base_url,
                model=config.embedding_model,
                api_key=config.embedding_key,
            )
    try:
        probe = await engine.models.probe(GENERATION.name)
    except ModelError as exc:
        reason = exc.details.get("reason") or exc.code
        raise EndpointUnavailable(f"the endpoint failed the protocol probe: {reason}") from None
    return probe.model or None


@contextlib.asynccontextmanager
async def judge_layer_for(config: AdapterConfig, engine: Engine) -> AsyncIterator[ModelAccessLayer]:
    """The Model Access Layer the harness's judge calls go to (#475): ``engine.models`` when
    the run model judges, else a ``JudgeModels`` over it (closed afterwards)."""
    endpoint = config.judge_endpoint
    if endpoint is None:
        yield engine.models
        return
    layer = JudgeModels(engine.models, endpoint)
    try:
        yield layer
    finally:
        await layer.aclose()


@contextlib.asynccontextmanager
async def judge_layers_for(
    config: AdapterConfig, engine: Engine
) -> AsyncIterator[dict[str, ModelAccessLayer]]:
    """Per judge purpose with a judge (``AdapterConfig.judges``, #747), its Model Access Layer;
    purposes with the same judge share one. All are closed afterwards."""
    built: dict[JudgeEndpoint, JudgeModels] = {}
    layers: dict[str, ModelAccessLayer] = {}
    try:
        for purpose, endpoint in config.judges.items():
            if endpoint not in built:
                built[endpoint] = JudgeModels(engine.models, endpoint)
            layers[purpose] = built[endpoint]
        yield layers
    finally:
        for layer in built.values():
            await layer.aclose()


async def judge_preflight(
    layer: ModelAccessLayer, config: AdapterConfig, purpose: str = QUALITY_JUDGE.name
) -> str | None:
    """Probe ``purpose``'s judge's endpoint (#475, #747); the model it reported. Only for a
    second judge: the run model's own probe is ``preflight``'s."""
    try:
        probe = await layer.probe(purpose)
    except ModelError as exc:
        reason = exc.details.get("reason") or exc.code
        raise EndpointUnavailable(
            f"the judge endpoint ({config.judge_name_for(purpose)}) failed the protocol probe: "
            f"{reason}"
        ) from None
    return probe.model or None


async def judge_preflights(
    layers: Mapping[str, ModelAccessLayer], config: AdapterConfig, model_version: str | None
) -> dict[str, str | None]:
    """Every judge purpose's reported version (#747): each distinct judge layer probed once, a
    purpose the run model judges taking ``model_version``."""
    versions: dict[str, str | None] = dict.fromkeys(JUDGE_PURPOSES, model_version)
    seen: dict[int, str | None] = {}
    for purpose, layer in layers.items():
        if id(layer) not in seen:
            seen[id(layer)] = await judge_preflight(layer, config, purpose)
        versions[purpose] = seen[id(layer)]
    return versions


@dataclass
class _Played:
    case: CaseModel
    seed: int
    outcome: Outcome | None
    error: str | None
    latency_ms: int
    reused: bool = False


class Progress:
    """What a run reports as it goes (``SuiteRun.progress``); the base class ignores it all."""

    def suite_started(self, suite: str, cases: int, seeds: int) -> None:
        """``suite`` starts: ``cases`` per seed, ``seeds`` seeds."""

    def case_done(
        self, suite: str, seed: int, latency_ms: int, *, reused: bool, error: bool
    ) -> None:
        """A case ended (``reused``: taken from the journal; ``error``: a model or harness
        error ended it)."""


@dataclass
class SuiteRun:
    """What ``run_suite`` needs besides the suite."""

    engine: Engine
    config: AdapterConfig
    seeds: Sequence[int]
    run_id: str
    sets_dir: Path = DEFAULT_SETS_DIR
    sample: int | None = None
    full: frozenset[str] = frozenset()
    """Suites that run their full set whatever ``sample`` says (CI's E-10: a sample can draw
    most of its measured gap and land on the floor)."""
    seed_base: int = DEFAULT_SEED_BASE
    concurrency: int = 1
    failures: Path | None = None
    cases: Mapping[str, Sequence[CaseModel]] = field(default_factory=dict)
    """Cases given in memory by suite name, instead of its labeled set (tests)."""
    calibration: judges.Calibration | None = None
    """The judge calibration of the run's judge model (#158): what a suite's judge rows run
    under."""
    judge_layers: Mapping[str, ModelAccessLayer] = field(default_factory=dict)
    """Per judge purpose with a judge, its layer (#475, #747); a purpose it does not name is
    judged by the run model."""
    judge_versions: Mapping[str, str | None] = field(default_factory=dict)
    """Per judge purpose, the version its judge's endpoint reported (the run model's when it
    judges itself)."""
    journal: Journal | None = None
    """The results journal (``evals.journal``, #730): cases it holds are taken from it, every
    case played is written to it as it ends."""
    stop: asyncio.Event | None = None
    """Once set, no new case starts and the run raises ``Stopped`` (Ctrl-C in ``certify``)."""
    progress: Progress = field(default_factory=Progress)
    model_version: str | None = None
    """The version the run model's endpoint reported, journalled with each case."""
    dials: Mapping[str, Any] | None = None
    """The run's own settings merge patch (#913: ``run --dial``), under each suite's
    ``Suite.dials``; ``None``: the preset as it is."""
    trace: CallTrace | None = None
    """The run's per-call trace (#737, ``evals.trace``): each case's calls, written as it
    ends; ``None``: no trace."""
    only: frozenset[str] = frozenset()
    """#735 (``run --case``): the case ids every suite keeps (exact ids, after ``sample``);
    empty: every selected case. A suite holding none of them plays nothing."""

    @property
    def live(self) -> bool:
        """A real-model run (not the stub): what ``Suite.load_for`` loads for (#938)."""
        return self.config.adapter != "stub"


def sample_for(suite_name: str, sample: int | None, full: Collection[str]) -> int | None:
    """The sample size ``suite_name`` runs at: ``None`` (its full set) when ``full`` names it."""
    return None if suite_name in full else sample


def _select(cases: Sequence[CaseModel], sample: int | None, seed_base: int) -> list[CaseModel]:
    ordered = sorted(cases, key=lambda c: c.id)
    if sample is None or sample >= len(ordered):
        return ordered
    return sorted(random.Random(seed_base).sample(ordered, sample), key=lambda c: c.id)  # noqa: S311 - a reproducible subset, not a secret


def kept(cases: Sequence[CaseModel], only: Collection[str]) -> list[CaseModel]:
    """#735 (``run --case``): the ``cases`` whose id ``only`` names, in order; every one when
    ``only`` is empty."""
    return [c for c in cases if not only or c.id in only]


def planned_cases(
    suite: Suite,
    *,
    sets_dir: Path = DEFAULT_SETS_DIR,
    sample: int | None = None,
    full: Collection[str] = (),
    seed_base: int = DEFAULT_SEED_BASE,
    live: bool = True,
) -> int:
    """How many cases ``suite`` plays per seed, as ``run_suite`` selects them (0 for a malformed
    set: the run reports it); ``live``: a real-model run's sets (``Suite.load_for``)."""
    chosen = sample_for(suite.name, sample, full)
    try:
        return len(_select(suite.load_for(sets_dir, live=live), chosen, seed_base)) + len(
            suite.companions(sets_dir, chosen)
        )
    except MalformedCase:
        return 0


async def _play(suite: Suite, job: SuiteRun, case: CaseModel, seed: int) -> _Played:
    # #929: the case's engine calls (and its scratch stories') retry its story's StoryBusy.
    engine = busy_engine(job.engine)
    budget = BusyRetry(stop=job.stop, db=job.engine.db)
    busy_token = BUSY.set(budget)
    try:
        return await _play_case(suite, job, case, seed, engine, budget)
    finally:
        BUSY.reset(busy_token)


async def _play_case(
    suite: Suite, job: SuiteRun, case: CaseModel, seed: int, engine: Engine, budget: BusyRetry
) -> _Played:
    scratch = Scratch(engine, f"{job.run_id}-{case.id}-{seed}")
    ctx = CaseContext(
        engine,
        scratch,
        seed,
        job.run_id,
        job.config.model_name,
        judge_layers=job.judge_layers,
        judge_model=job.config.judge_name,
        deterministic=deterministic_of(job.config),
    )
    started = time.perf_counter()
    outcome: Outcome | None = None
    error: str | None = None
    try:
        with eval_scope(case.id, seed):
            outcome = await suite.evaluate(ctx, case)
    except (ModelError, GuardrailViolation) as exc:
        outcome = model_error_outcome(suite, exc, case)
    except Stopped:
        raise
    except Exception as exc:
        error = f"case {case.id} seed {seed}: {type(exc).__name__}: {exc}"
    finally:
        try:
            await scratch.delete_all()
        except Exception as exc:
            error = error or f"case {case.id} seed {seed}: cleanup failed: {type(exc).__name__}"
    # #929: time spent waiting out StoryBusy is not the case's latency.
    latency = max(round((time.perf_counter() - started) * 1000) - budget.slept_ms, 0)
    if outcome is not None and budget.retries:
        outcome = replace(outcome, detail={**outcome.detail, "story_busy_retries": budget.retries})
    errored = suite.model_error_metric
    if outcome is not None and errored is not None and errored not in outcome.observations:
        counted = True if suite.model_error_counted(case) else None
        outcome = replace(outcome, observations={**outcome.observations, errored: counted})
    return _Played(case, seed, outcome, error, latency)


ERROR_DETAILS = ("purpose", "reason", "provider_status", "attempts", "structural_errors")
"""The keys of a ``ModelError``'s details a failure record keeps: what failed and why, as codes
and counts, never the model's answer or the prompt (invariant 3)."""


def model_error_outcome(
    suite: Suite, exc: ModelError | GuardrailViolation, case: CaseModel | None = None
) -> Outcome:
    """A case that ended in ``exc``, a model error or a guardrail refusal (module docstring).
    With the suite's model-error row, that row observes it as bad. Without one, the metrics
    ``Suite.error_metrics`` declares for ``case`` observe it as bad and the rest observe
    nothing (#530); a suite that declares nothing has every metric bad (#134). ``detail``
    names the error (its code, class and ``ERROR_DETAILS``) and carries
    ``Suite.error_detail``'s counts."""
    errored = suite.model_error_metric
    declared = suite.error_metrics(case) if case is not None else None
    observations: dict[str, bool | None]
    if errored is not None:
        observations = {metric.id: None for metric in suite.metrics}
        # #528: the row counts a model error on a case in its denominator; a guardrail refusal
        # is the policy's verdict, not a render failure, and is left out of it.
        counted = isinstance(exc, ModelError) and (case is None or suite.model_error_counted(case))
        observations[errored] = False if counted else None
    elif declared is None:
        observations = {metric.id: False for metric in suite.metrics}
    else:
        observations = {
            metric.id: False if metric.id in declared else None for metric in suite.metrics
        }
    details = {k: exc.details[k] for k in ERROR_DETAILS if k in exc.details}
    extra = dict(suite.error_detail(case)) if case is not None else {}
    return Outcome(
        observations,
        detail={**extra, "model_error": exc.code, "error_type": type(exc).__name__, **details},
    )


def _record_failure(job: SuiteRun, suite: Suite, played: _Played) -> None:
    if job.failures is None or played.outcome is None:
        return
    # A case failed when it missed a floored metric (a report-only cell such as #157's "found
    # first by this layer" is not a failure); a suite with no floor counts every metric.
    floored = {m.id for m in suite.metrics if m.rule is not Rule.informational}
    watched = floored or {m.id for m in suite.metrics}
    if "model_error" not in played.outcome.detail and all(
        played.outcome.observations.get(m) is not False for m in watched
    ):
        return
    job.failures.parent.mkdir(parents=True, exist_ok=True)
    line = {
        "run_id": job.run_id,
        "suite": suite.name,
        "case": played.case.model_dump(mode="json"),
        "seed": played.seed,
        "observations": dict(played.outcome.observations),
        "output": played.outcome.output,
        "detail": dict(played.outcome.detail),
    }
    with job.failures.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(line, sort_keys=True, ensure_ascii=False) + "\n")


async def _play_seeds(
    suite: Suite,
    job: SuiteRun,
    cases: Sequence[CaseModel],
    tallies: dict[str, dict[int, SeedTally]],
    errors: list[str],
    latencies: list[int],
    gate_slots: asyncio.Semaphore,
    every: list[Outcome],
    lost: dict[int, int],
) -> None:
    """Every seed's cases, in its shuffled order, tallied into ``tallies`` (and every outcome
    collected into ``every``, for ``Suite.summarize``; per seed, the cases a model error ended
    counted in ``lost``)."""

    own_fingerprint = journal_scope(
        suite, job.config, suite_fingerprint(suite, job.config, job.dials)
    )
    sha = model_matrix.engine_sha() if job.journal is not None else ""

    async def bounded(case: CaseModel, seed: int) -> _Played | None:
        if job.journal is not None:
            found = job.journal.lookup(suite.name, own_fingerprint, case, seed)
            if found is not None:
                job.progress.case_done(
                    suite.name,
                    seed,
                    found.latency_ms,
                    reused=True,
                    error="model_error" in found.outcome.detail,
                )
                return _Played(case, seed, found.outcome, None, found.latency_ms, reused=True)
        async with gate_slots:
            if job.stop is not None and job.stop.is_set():
                return None
            if job.trace is None:
                played = await _play(suite, job, case, seed)
            else:
                key = CaseKey(suite.name, own_fingerprint, case.id, case_digest(case), seed)
                # A case cancelled mid-play writes nothing: it plays again on resume (#737).
                with job.trace.case(key) as held:
                    played = await _play(suite, job, case, seed)
        if job.journal is not None and played.error is None and played.outcome is not None:
            job.journal.record(
                suite.name,
                own_fingerprint,
                case,
                seed,
                played.outcome,
                played.latency_ms,
                engine_sha=sha,
                model_version=job.model_version,
                preset=job.config.preset,
            )
        if job.trace is not None:
            job.trace.finish(held, complete=played.error is None and played.outcome is not None)
        job.progress.case_done(
            suite.name,
            seed,
            played.latency_ms,
            reused=False,
            error=played.error is not None
            or (played.outcome is not None and "model_error" in played.outcome.detail),
        )
        return played

    for seed in job.seeds:
        order = list(cases)
        random.Random(seed).shuffle(order)  # noqa: S311 - a reproducible order, not a secret
        for metric in suite.metrics:
            tallies[metric.id][seed] = SeedTally(seed)
        outcomes: list[Outcome] = []
        finished = await asyncio.gather(*(bounded(c, seed) for c in order))
        if any(played is None for played in finished):
            raise Stopped(f"{suite.name}: stopped on seed {seed}")
        for played in (p for p in finished if p is not None):
            latencies.append(played.latency_ms)
            if played.error is not None:
                errors.append(played.error)
            if played.outcome is None:
                continue
            if "model_error" in played.outcome.detail:
                lost[seed] = lost.get(seed, 0) + 1
            outcomes.append(played.outcome)
            every.append(played.outcome)
            for metric in suite.metrics:
                seen = played.outcome.observations.get(metric.id)
                if seen is not None:
                    t = tallies[metric.id][seed]
                    tallies[metric.id][seed] = SeedTally(
                        seed, t.good + bool(seen), t.bad + (not seen)
                    )
            _record_failure(job, suite, played)
        for metric_id, found in suite.aggregate(outcomes).items():
            if isinstance(found, Counts):
                tallies[metric_id][seed] = SeedTally(seed, found.good, found.bad)
            elif found.value is None:
                tallies[metric_id][seed] = SeedTally(seed)
            else:
                tallies[metric_id][seed] = SeedTally(seed, found.n, 0, found.value)


async def run_suite(suite: Suite, job: SuiteRun) -> SuiteResult:
    """Every seed of ``suite`` (module docstring)."""
    started = time.perf_counter()
    try:
        loaded = job.cases.get(suite.name)
        sample = sample_for(suite.name, job.sample, job.full)
        cases = _select(
            loaded if loaded is not None else suite.load_for(job.sets_dir, live=job.live),
            sample,
            job.seed_base,
        )
        if loaded is None:
            cases += suite.companions(job.sets_dir, sample)
        cases = kept(cases, job.only)
    except MalformedCase as exc:
        return SuiteResult.errored(suite, [str(exc)], list(job.seeds))
    if job.config.adapter == "stub":
        stub = job.engine.models.stub
        # A second judge is a stub of its own (#475), scripted alike: only judge calls reach it.
        judge_stubs = list(
            {
                id(layer): layer.stub
                for purpose, layer in job.judge_layers.items()
                if purpose in suite.judge_purposes
            }.values()
        )
        for case in cases:
            suite.script_stub(case, stub)
            for judge_stub in judge_stubs:
                suite.script_stub(case, judge_stub)
    tallies: dict[str, dict[int, SeedTally]] = defaultdict(dict)
    errors: list[str] = []
    latencies: list[int] = []
    gate_slots = asyncio.Semaphore(max(1, job.concurrency))
    every: list[Outcome] = []
    lost: dict[int, int] = {}
    job.progress.suite_started(suite.name, len(cases), len(job.seeds))
    try:
        await suite.setup(busy_engine(job.engine), _ctx())
    except GuardrailViolation as exc:
        # The model's guardrail refused the fixture (#738): a verdict, not a harness error.
        with contextlib.suppress(Exception):
            await suite.teardown(busy_engine(job.engine), _ctx())
        return SuiteResult.refused(suite, f"setup: {type(exc).__name__}: {exc}", list(job.seeds))
    except Exception as exc:
        return SuiteResult.errored(suite, [f"setup: {type(exc).__name__}: {exc}"], list(job.seeds))
    try:
        await _play_seeds(suite, job, cases, tallies, errors, latencies, gate_slots, every, lost)
    finally:
        try:
            await suite.teardown(busy_engine(job.engine), _ctx())
        except Exception as exc:
            errors.append(f"teardown: {type(exc).__name__}: {exc}")
    summary = Summary()
    try:
        summary = suite.summarize(every, job.config.model_name)
    except Exception as exc:
        errors.append(f"summary: {type(exc).__name__}: {exc}")
    calibration = calibration_ref(suite, job)
    metrics = []
    for metric in suite.metrics:
        ordered = sorted(tallies[metric.id].items())
        seed_tallies = [tally for _, tally in ordered]
        # A suite with a model-error row judges its floors on the completed cases (#179).
        missed = [lost.get(seed, 0) for seed, _ in ordered] if suite.model_error_metric else []
        result = MetricResult.of(metric, judge(metric, seed_tallies, lost=missed))
        added = dict(summary.metrics.get(metric.id, {}))
        if metric.id in suite.judge_metrics:
            added["judge_based"] = True
            if calibration is None or calibration.status != "calibrated":
                # An uncalibrated judge certifies nothing (#158): its rows are report-only.
                added["verdict"] = Verdict.report_only
        metrics.append(result.model_copy(update=added))
    if suite.trusted_by is not None:
        metrics = trusted(metrics, *suite.trusted_by)
    verdict = Verdict.error if errors else gate(m.verdict for m in metrics)
    return SuiteResult(
        name=suite.name,
        title=suite.title,
        ci_gate=suite.ci_gate,
        guarantees=list(suite.guarantees),
        cases=len(cases),
        seeds=list(job.seeds),
        metrics=metrics,
        errors=errors,
        verdict=verdict,
        duration_s=round(time.perf_counter() - started, 1),
        mean_case_ms=round(sum(latencies) / len(latencies)) if latencies else None,
        notes=[*suite.reading_notes, *summary.notes],
        calibration=calibration,
        judge=suite_judge(suite, job),
        profile=suite.profile_label,
        fingerprint=suite_fingerprint(suite, job.config, job.dials),
    )


def journal_scope(suite: Suite, config: AdapterConfig, fingerprint_value: str | None) -> str | None:
    """The suite fingerprint a journal line (and its trace key) is filed under (#730): the
    suite's own (``suite_fingerprint``), plus ``#judge:<purpose>=<model>`` for each of its judge
    purposes whose judge the fingerprint does not name (#747: a judge for ``entailment``), so a
    resumed run never reuses another judge's verdicts. Unchanged for every other suite. #1230:
    plus ``#early_delivery=<mode>`` for a mode other than ``off``, so a case played under one
    mode is never reused under another (the mode is not in the fingerprint)."""
    extra = "".join(
        f"#judge:{purpose}={config.judge_name_for(purpose)}"
        for purpose in suite.judge_purposes
        if purpose != QUALITY_JUDGE.name and not config.self_judged_for(purpose)
    )
    if config.early_delivery != EARLY_DELIVERY_OFF:
        extra += f"#early_delivery={config.early_delivery}"
    if not extra:
        return fingerprint_value
    return f"{fingerprint_value or ''}{extra}"


def trusted(metrics: list[MetricResult], by: str, threshold: float) -> list[MetricResult]:
    """``metrics`` under ``Suite.trusted_by`` (#747, ADR-204, ADR-209): unchanged when ``by``'s
    mean across seeds is at least ``threshold`` on at least ``judging.CALIBRATION_MIN_PAIRS``
    labelled pairs in total across seeds (its ``sample_size`` times its ``seed_count``); else
    every floored row (``by`` aside) is ``report_only``, with a note quoting the agreement and
    any shortfall of pairs. A missing or empty ``by`` row is untrusted."""
    found = next((m for m in metrics if m.id == by), None)
    agreement = found.mean if found is not None else None
    pairs = found.sample_size * found.seed_count if found is not None else 0
    enough = pairs >= judges.CALIBRATION_MIN_PAIRS
    if agreement is not None and agreement >= threshold and enough:
        return metrics
    if agreement is None:
        reason = f"(`{by}`) was not measured"
    elif agreement < threshold:
        reason = f"(`{by}`) is {agreement:.2%}, below {threshold:.0%}"
    else:
        reason = f"(`{by}`) is {agreement:.2%}"
    if agreement is not None and not enough:
        reason += (
            f", on {pairs} pairs, fewer than the {judges.CALIBRATION_MIN_PAIRS} it needs "
            f"({judges.CALIBRATION_MIN_PAIRS - pairs} short)"
        )
    note = f"report only: the judge's agreement with the labelled pairs {reason} (ADR-204)"
    return [
        m.model_copy(update={"verdict": Verdict.report_only, "note": note})
        if m.id != by and m.rule is not Rule.informational
        else m
        for m in metrics
    ]


def suite_dials(
    suite: Suite, run_dials: Mapping[str, Any] | None = None
) -> Mapping[str, Any] | None:
    """The settings merge patch ``suite``'s stories run under: the run's (#913: ``run
    --dial``) with the suite's own (``Suite.dials``, #179) on top; ``None`` when neither is set."""
    if suite.dials is None and not run_dials:
        return None
    return merge_patch(dict(run_dials or {}), dict(suite.dials or {}))


def suite_fingerprint(
    suite: Suite, config: AdapterConfig, run_dials: Mapping[str, Any] | None = None
) -> str | None:
    """The fingerprint of the configuration ``suite``'s stories ran under, when it is not the
    seeded profile's (``Suite.dials``, #179; a run's ``--dial``, #913); ``None`` otherwise (the
    run's fingerprint)."""
    dials = suite_dials(suite, run_dials)
    if dials is None:
        return None
    return run_fingerprint(
        config.model_name,
        dials,
        judge=config.quality_judge_model,
        real_purposes=routed_purposes(config),
        preset=config.preset,
    )


def not_applicable(
    suite: Suite,
    config: AdapterConfig,
    seeds: Sequence[int],
    preset: Preset | None = None,
    run_dials: Mapping[str, Any] | None = None,
) -> SuiteResult | None:
    """``suite``'s ``not_applicable`` result when the run's preset (``preset``, else the
    config's), with the run's and the suite's dials, lacks what it needs (``presets.needs``;
    #227), or when the run's early-delivery mode is not ``off`` and the suite does not play it
    (#1230: ``Suite.plays_early_delivery``), else ``None`` (it runs)."""
    chosen = preset or PRESETS[config.preset]
    if config.early_delivery != EARLY_DELIVERY_OFF and not suite.plays_early_delivery:
        return SuiteResult(
            name=suite.name,
            title=suite.title,
            ci_gate=suite.ci_gate,
            guarantees=list(suite.guarantees),
            cases=0,
            seeds=list(seeds),
            verdict=Verdict.not_applicable,
            notes=[
                f"Not applicable under early delivery `{config.early_delivery}` (#1230): the "
                "suite does not play the early-delivery path, so its rows would measure whole "
                "delivery under another mode's name."
            ],
        )
    missing = needs(
        chosen,
        requires=suite.requires,
        guarantees=suite.guarantees,
        dials=suite_dials(suite, run_dials),
        structured=suite.structured,
    )
    if not missing:
        return None
    return SuiteResult(
        name=suite.name,
        title=suite.title,
        ci_gate=suite.ci_gate,
        guarantees=list(suite.guarantees),
        cases=0,
        seeds=list(seeds),
        verdict=Verdict.not_applicable,
        notes=[f"Not applicable under {chosen.label}: needs {', '.join(missing)}."],
        needs=missing,
    )


def suite_judge(suite: Suite, job: SuiteRun) -> SuiteJudge | None:
    """The judge a judged suite's calls went to (#475); ``None`` for a suite without any."""
    if not suite.judge_purposes:
        return None
    purpose = suite.judge_purposes[0]
    return SuiteJudge(
        model=job.config.judge_name_for(purpose),
        model_version=job.judge_versions.get(purpose, job.model_version),
        purposes=list(suite.judge_purposes),
        self_judged=job.config.self_judged_for(purpose),
    )


def calibration_ref(suite: Suite, job: SuiteRun) -> JudgeCalibrationRef | None:
    """The calibration a suite's judge rows run under (``None`` for a suite without any)."""
    if not suite.judge_metrics:
        return None
    model = job.config.judge_name
    found = job.calibration
    if suite.judge_calibration == "none":
        return JudgeCalibrationRef(status="uncalibrated", judge_model=model)
    if found is None:
        return JudgeCalibrationRef(status="not_run", judge_model=model)
    return JudgeCalibrationRef(
        status=found.status,
        judge_model=found.judge_model,
        date=found.date,
        pairs=found.pairs,
        agreement=found.agreement,
        ci95=found.ci95,
        floor=found.floor,
    )


def seeds_from(count: int, base: int = DEFAULT_SEED_BASE) -> list[int]:
    """``base + 0 .. base + count - 1``."""
    return [base + i for i in range(count)]


async def run_suites(
    suites: Sequence[Suite],
    config: AdapterConfig,
    seeds: Sequence[int],
    *,
    engine: Engine | None = None,
    sets_dir: Path = DEFAULT_SETS_DIR,
    sample: int | None = None,
    full: Collection[str] = (),
    seed_base: int = DEFAULT_SEED_BASE,
    concurrency: int = 1,
    run_id: str | None = None,
    failures: Path | None = None,
    cases: Mapping[str, Sequence[CaseModel]] | None = None,
    on_suite: Callable[[Report], Awaitable[None] | None] | None = None,
    now: datetime | None = None,
    calibrate: bool = False,
    calibration_file: Path | None = None,
    calibration_flip: Collection[str] = (),
    profile: Preset | None = None,
    fingerprint_value: str | None = None,
    probed: tuple[str | None, Mapping[str, str | None]] | None = None,
    journal: Journal | None = None,
    stop: asyncio.Event | None = None,
    progress: Progress | None = None,
    dials: Mapping[str, Any] | None = None,
    trace: CallTrace | None = None,
    only: Collection[str] = (),
) -> Report:
    """One run of ``suites`` (module docstring); ``on_suite`` sees the report after each suite
    (the CLI writes the JSON incrementally).

    ``dials`` (#913: ``run --dial``) is a settings merge patch every structured scratch story
    takes over the run's preset, as its story overrides (``scenes.structured``), with a suite's
    own ``Suite.dials`` on top. The run's fingerprint is the dialled configuration's (so its run
    id differs from the preset's), and the report names the patch (``Report.dials``). A
    certification run (``profile``) refuses it: a dialled run never certifies a preset.

    **The judge calibration** (#158): with ``calibrate`` the judge is calibrated first, on the
    same engine, and stored in ``calibration_file`` (default ``calibration_path``); otherwise a
    suite with pairwise judge rows reads the stored calibration of the run's judge model, and
    ``CalibrationMissing`` is raised before any case when there is none. ``calibration_flip``
    (tests) names calibration pairs the stub answers wrongly.

    **A certification run** (#233) passes ``profile``: the scratch stories play that profile
    version (``Preset``, a deployment's profile in place of a seeded preset), and the report
    names ``fingerprint_value``, the configuration's fingerprint as the deployment computed it
    when the run was requested.

    ``probed`` (#235: ``epistrel evals certify`` probes the endpoint once for all its presets):
    the version the run model already reported and, per judge purpose, its judge's (#747), so
    no preflight runs again.
    ``config.preset`` names the preset the run plays (``profile`` aside).

    ``journal`` (#730, ``evals.journal``): the cases it holds are taken from it and every case
    played is written to it, and the report says so (``Report.resumed``). Once ``stop`` is set,
    no new case starts and ``Stopped`` is raised after the cases in flight end. ``progress``
    sees each suite start and each case end.

    ``trace`` (#737, ``evals.trace``): the run's per-call trace, on for the run's model calls;
    the judge calibration's calls are recorded under ``phase: calibration``. The report's
    ``run_conditions`` count only the structured requests this run sent, not those an earlier
    preset sent on the same trace (#988)."""
    started = now or datetime.now(UTC)
    # #988: certify plays every preset on one trace; this run reports what it sends from here.
    baseline = trace.counts() if trace is not None else None
    store = calibration_file or calibration_path(config)
    stored: judges.Calibration | None = None
    if not calibrate and any(s.judge_calibration == "pairwise" for s in suites):
        stored = judges.lookup(store, config.judge_name)
        if stored is None:
            raise CalibrationMissing(
                f"no judge calibration for {config.judge_name!r} in {store}: run "
                "`calibrate-judge` (or `run --all`) first"
            )
    if dials and profile is not None:
        raise ValueError("a certification run takes no --dial: it plays the profile as it is")
    early = config.early_delivery
    if early != EARLY_DELIVERY_OFF and profile is not None:
        raise ValueError(
            "a certification run takes no --early-delivery: it plays the profile as it is"
        )
    chosen = profile or PRESETS[config.preset]
    refusal = early_delivery_refusal(chosen, early, dials)
    if refusal is not None:
        raise ValueError(refusal)
    if dials:
        chosen = replace(chosen, overrides=merge_patch(dict(chosen.overrides), dict(dials)))
    fingerprint_value = fingerprint_value or run_fingerprint(
        config.model_name,
        dials or None,
        judge=config.quality_judge_model,
        real_purposes=routed_purposes(config),
        preset=config.preset,
    )
    report = Report(
        run_id=run_id
        or default_run_id(fingerprint_value, started, config.preset, early_delivery=early),
        started_at=started.isoformat(timespec="seconds"),
        model=config.model_name,
        fingerprint=fingerprint_value,
        fingerprint_profile=chosen.described,
        preset=config.preset,
        adapter=config.adapter,
        engine_sha=model_matrix.engine_sha(),
        host=host_of(config),
        seed_base=seed_base,
        seeds=list(seeds),
        real_purposes=routed_purposes(config),
        dials=dict(dials) if dials else None,
        early_delivery=None if early == EARLY_DELIVERY_OFF else early,
        only_cases=sorted(only) or None,
    )
    async with (
        engine_for(config, engine) as live,
        judge_layers_for(config, live) as layers,
    ):
        judging = layers.get(QUALITY_JUDGE.name, live.models)
        with routed(live, config), _tracing(trace):
            # #970: before any story exists, so the first pin retypes an empty ``memories``.
            await pin_embedding(live)
            if probed is not None:
                report.model_version, versions = probed[0], dict(probed[1])
            else:
                report.model_version = await preflight(live, config)
                versions = await judge_preflights(layers, config, report.model_version)
            judge_version = versions.get(QUALITY_JUDGE.name, report.model_version)
            judged = {
                purpose: JudgeModel(
                    model=endpoint.model,
                    model_version=versions.get(purpose),
                    endpoint=(endpoint.base_url or config.base_url)
                    if config.adapter == "openai"
                    else None,
                )
                for purpose, endpoint in config.judges.items()
            }
            report.judge = judged.get(QUALITY_JUDGE.name)
            report.judges = judged
            if calibrate:
                with _phase(trace, "calibration"):
                    stored = await calibrate_judge(
                        live,
                        config,
                        sets_dir=sets_dir,
                        model_version=judge_version,
                        flip=calibration_flip,
                        seed=seed_base,
                        judge_layer=judging,
                    )
                judges.save(store, stored)
            await sweep(live)
            before = await story_rows(live.db)
            job = SuiteRun(
                engine=live,
                config=config,
                seeds=seeds,
                run_id=report.run_id,
                sets_dir=sets_dir,
                sample=sample,
                full=frozenset(full),
                seed_base=report.seed_base,
                concurrency=concurrency,
                failures=failures,
                cases=cases or {},
                calibration=stored,
                judge_layers=layers,
                judge_versions=versions,
                journal=journal,
                stop=stop,
                progress=progress or Progress(),
                model_version=report.model_version,
                dials=dict(dials) if dials else None,
                trace=trace,
                only=frozenset(only),
            )
            preset_token = RUN_PRESET.set(chosen)
            early_token = RUN_EARLY_DELIVERY.set(early)
            try:
                for suite in suites:
                    skipped = not_applicable(suite, config, seeds, chosen, job.dials)
                    report.merge(skipped if skipped is not None else await run_suite(suite, job))
                    if on_suite is not None:
                        pending = on_suite(report)
                        if pending is not None:
                            await pending
            finally:
                RUN_EARLY_DELIVERY.reset(early_token)
                RUN_PRESET.reset(preset_token)
                await sweep(live)
            problems = isolation_problems(before, await story_rows(live.db))
    report.errors.extend(f"isolation: {p}" for p in problems)
    if config.adapter == "openai" and config.base_url:
        report.run_conditions = run_conditions(
            config.base_url,
            trace,
            journal.reused if journal is not None else 0,
            baseline=baseline,
        )
    if journal is not None and journal.reused:
        shas = set(journal.reused_shas)
        if journal.played:
            shas.add(report.engine_sha)
        report.resumed = Resumed(
            cases_reused=journal.reused,
            cases_played=journal.played,
            engine_shas=sorted(shas),
        )
    report.finish(datetime.now(UTC))
    return report


@contextlib.contextmanager
def _tracing(trace: CallTrace | None) -> Iterator[None]:
    """``trace`` on for the calls made inside (nothing for ``None``)."""
    if trace is None:
        yield
        return
    with trace.active():
        yield


@contextlib.contextmanager
def _phase(trace: CallTrace | None, name: str) -> Iterator[None]:
    if trace is None:
        yield
        return
    with trace.phase(name):
        yield


def routed_purposes(config: AdapterConfig) -> list[str] | None:
    """The purposes a real-model run routes to its endpoint (``None``: every one; a stub run
    names none)."""
    if config.adapter == "stub" or config.real_purposes is None:
        return None
    return sorted(config.real_purposes)


async def calibrate_judge(
    engine: Engine,
    config: AdapterConfig,
    *,
    sets_dir: Path = DEFAULT_SETS_DIR,
    model_version: str | None = None,
    flip: Collection[str] = (),
    seed: int | None = DEFAULT_SEED_BASE,
    judge_layer: ModelAccessLayer | None = None,
) -> judges.Calibration:
    """The judge calibration of the run's judge model on the labeled pairs under ``sets_dir``
    (``judging`` module docstring), through ``judge_layer`` (#475: the judge model's; default
    the engine's); on the stub, its judge is scripted to every label but the pairs in ``flip``.
    The judge's calls are outside every turn and story."""
    layer = judge_layer or engine.models
    pairs = judges.load_pairs(sets_dir)
    if config.adapter == "stub":
        judges.script_calibration(layer.stub, pairs, flip)
    results = await judges.judge_pairs(layer, pairs, seed=seed)
    return judges.summarize(
        results,
        judge_model=config.judge_name,
        model_version=model_version,
        engine_sha=model_matrix.engine_sha(),
    )


async def run_calibration(
    config: AdapterConfig,
    *,
    engine: Engine | None = None,
    sets_dir: Path = DEFAULT_SETS_DIR,
    calibration_file: Path | None = None,
    flip: Collection[str] = (),
    trace: CallTrace | None = None,
) -> judges.Calibration:
    """``calibrate-judge``: preflight the endpoint, calibrate its judge and store the result
    (``calibration_path`` unless ``calibration_file``); ``trace`` (#737) records the judge's
    calls under ``phase: calibration``."""
    async with engine_for(config, engine) as live, judge_layer_for(config, live) as judging:
        version = await preflight(live, config)
        if config.judge_endpoint is not None:
            version = await judge_preflight(judging, config)
        with _tracing(trace), _phase(trace, "calibration"):
            found = await calibrate_judge(
                live,
                config,
                sets_dir=sets_dir,
                model_version=version,
                flip=flip,
                judge_layer=judging,
            )
    judges.save(calibration_file or calibration_path(config), found)
    return found


async def run(
    suite: Suite,
    adapter_config: AdapterConfig,
    seeds: Sequence[int],
    **options: Any,
) -> Report:
    """One suite's run: ``run_suites([suite], …)``."""
    return await run_suites([suite], adapter_config, seeds, **options)


__all__ = [
    "BUILD_DIR",
    "DEFAULT_SEEDS",
    "DEFAULT_SEED_BASE",
    "DEFAULT_SETS_DIR",
    "JUDGE_PURPOSES",
    "PRINCIPAL",
    "SCRATCH_PREFIX",
    "AdapterConfig",
    "CalibrationMissing",
    "CaseContext",
    "EndpointUnavailable",
    "NotScratch",
    "Progress",
    "Scratch",
    "Stopped",
    "calibrate_judge",
    "calibration_path",
    "default_run_id",
    "host_of",
    "isolation_problems",
    "journal_scope",
    "judge_layer_for",
    "judge_layers_for",
    "judge_preflight",
    "judge_preflights",
    "kept",
    "not_applicable",
    "planned_cases",
    "run",
    "run_calibration",
    "run_fingerprint",
    "run_suite",
    "run_suites",
    "scratch_ddl_lock",
    "scratch_story_ids",
    "seeds_from",
    "story_rows",
    "suite_judge",
    "sweep",
    "trusted",
]
