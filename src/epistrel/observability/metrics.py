"""Prometheus metrics and ``GET /metrics`` (FR-OBS-1, invariant 3; #74).

``/metrics`` serves the default registry in the Prometheus text format, unauthenticated
(invariant 4's exempt list). It is on ``routes.public_router``, so a ``worker``-mode process
serves it too (#71). ``render_metrics()`` returns the same text for an embedder that serves it
its own way.

The registry holds:

- ``epistrel_http_request_duration_seconds{route,method,status}``: request latency, 5 ms to 30 s
  buckets; ``route`` is the matched route's name (its ``operation_id``), ``unmatched`` otherwise;
- ``epistrel_operations_total{kind,outcome}``: every ``Engine`` call, job and queued turn
  (``outcome`` ``ok``, ``rejected`` for a 4xx error, ``error`` otherwise);
- #54's model counters (``epistrel_model_*``) and #56/#68's guardrail counters;
- gauges computed at scrape on a dedicated sync connection: ``epistrel_jobs_queued{kind}``,
  ``epistrel_jobs_running``, ``epistrel_timers_overdue_seconds`` (the oldest overdue timer or
  recurring task, 0 when none), ``epistrel_workers_alive`` (heartbeats within
  ``worker_heartbeat_timeout``) and ``epistrel_turn_queue_depth{story_id}`` (turns waiting
  behind the running one, per story with any; #76);
- ``epistrel_turn_stage_seconds{stage}`` (``observability.stages``, #76, #153): turn latency by
  stage;
- ``epistrel_turn_first_delivery_seconds`` (``observability.stages``, #1115, NFR-PERF-9): each
  structured turn's time to first delivery, no labels;
- ``epistrel_turn_first_beat_seconds`` (``observability.stages``, #1177, ADR-261): under
  ``early_delivery: stream``, each turn whose first render streamed, its time to the first
  complete beat, no labels; and ``epistrel_model_stream_total{outcome}`` (``models.metrics``):
  the calls asked to stream, by how each came (``used``, ``fallback``, ``unsupported``);
- ``epistrel_quarantines_total{reason}`` (``author`` or ``repeated_implication``) and
  ``epistrel_sanitizes_total``: #145's mutation primitives (``core.mutation``);
- ``epistrel_thunks_total{event}`` (``introduced``, ``resolved``, ``expired``),
  ``epistrel_ledger_total{event}`` (``created``, ``discharged``) and
  ``epistrel_minimal_commits_total``: #146's commitment lifecycle (``core.commit.lifecycle``);
- ``epistrel_belief_transitions_total{kind}`` and ``epistrel_belief_transitions_refused_total``:
  #160's belief transitions (``core.epistemic.transitions``);
- ``epistrel_perception_repairs_total{reason}``: #161's perception qualifiers repaired at routing
  (``core.epistemic.perception``; the structured pipeline counts them);
- #147's hot set (FR-MEM-8): the scrape-time gauges ``epistrel_hot_overflow{scope}`` (the
  summed excess of the open overflow episodes, ``character`` or ``story``; 0 when none is open)
  and ``epistrel_hot_overflow_episodes_open{scope}``, and the counters
  ``epistrel_hot_retirements_total{reason}`` (``covered``, ``floor``, ``uncovered``) and
  ``epistrel_hot_counts_corrected_total`` (the daily reconcile);
- ``epistrel_claims_detected_total{layer,category}`` and
  ``epistrel_claims_checked_total{verdict,category}``: #148's claim detection, two separate
  series (FR-VERIFY-13: detection and checking are reported apart), counted at a turn's commit;
- ``epistrel_repairs_total{rung,class}``: #151's repair ladder, one per corrected beat, counted
  at a turn's commit (``count_repair``): ``rung`` names the rung accepted (``narrowing``,
  ``substitution``, ``regeneration``, ``safe_fallback``; #1014: ``dropped`` for a fallback line
  the drop rule removed, counted only there) and ``class`` its FR-REPAIR-4 class
  (``cosmetic``, ``substitution``, ``cascade``), both bounded enums;
- ``epistrel_repair_regenerations_total{outcome,code}`` (#1014, FR-REPAIR-5): each regeneration
  the ladder ran or gave up on, counted as it ends: ``accepted`` (its extraction-less acceptance
  included), ``failed`` (unusable output, a model error or a rejected candidate),
  ``skipped_max_attempts`` and ``skipped_budget`` (once per beat that wanted one and could not);
  #1103: ``code`` is the beat's first violation's code (``ladder.violation_code``), one of
  ``REGENERATION_CODES`` or ``other``;
- ``epistrel_repair_renders_total{regenerated}`` (#1014): every render that ran the repair
  ladder, ``regenerated`` ``true`` when it ran at least one regeneration, so the per-render
  regeneration rate is ``rate(..{regenerated="true"}) / rate(..)``. No story, character or
  profile id is a label;
- ``epistrel_verify_escalations_total{gate_reason,shape,flipped}`` and
  ``epistrel_verify_shadow_total{shape,agreed}``: #155's escalation records, counted at a
  turn's commit: the gate reason and the predicate shape (its four enum values joined by
  ``__``, ``core__functional__fluent__affirmed``), whether the model flipped the tentative
  verdict (``true``, ``false``, ``none``), and, for an escalation a proposed tightening would
  have skipped, whether skipping agreed;
- ``epistrel_multi_turns_total{mode}`` and ``epistrel_director_order_total{outcome}``: #174's
  sequential turns with several primaries and the director's ordering of them;
- ``epistrel_speculation_total{outcome}`` (#1117, ADR-240): next-speaker speculations, by
  outcome: ``adopted`` (the early render kept), ``discarded`` (its prompt differed, it failed,
  or it needed what it may not do) or ``unafforded`` (the remainder or the deadline refused it);
- ``epistrel_progressive_lead_total{outcome}`` (#1164, ADR-258): each progressive turn's early
  delivery of its first speaker's leading beats, by outcome: ``delivered``, or the code that
  stopped it (``extraction``, ``violation``, ``effects``, ``narrator``, ``no_visible``,
  ``held``, ``off``, ``not_first``);
- ``epistrel_turn_degradation_total{step}`` (#456): each degradation step a committed turn took
  (NFR-PERF-7's and every other stage's, the names its ``degradation`` lists), counted at the
  turn's commit (``count_degradation``); a name outside the identifier grammar is ``other``;
- ``epistrel_commit_retries_total{reason,outcome}`` (#1126, ADR-276): each turn commit
  transaction run again after Postgres rolled it back, by ``reason`` (``deadlock``: 40P01,
  ``serialization_failure``: 40001) and how the one retry ended (``committed``; ``conflict``,
  a second conflict, answered 503 ``database_unavailable``; ``other``);
- ``epistrel_budget_rejected_total{reason}`` (#456): calls and queued turns refused 422
  before any model call, by the error code: ``budget_below_safety_minimum`` (the call budget)
  or (#602) ``deadline_below_safety_minimum`` (the deadline at the latency estimates); counted
  once per unit of work by ``observability.instrument``.
- ``epistrel_image_counter_drift_total{scope}`` (#262): per ``image_counter_reconcile`` run, one
  per image limit counter whose stored sums differ from its reservation records' (``deployment``
  or ``entry``) and one per ``held`` record whose job is terminal or missing (``stuck_held``).
- ``epistrel_image_revalidation_total{outcome}`` (#264): each story image job's revalidation
  inside its attaching transaction, by outcome (``ok``, ``wait``, ``needs_evaluation``,
  ``stale``, ``target_gone``).
- ``epistrel_image_attempt_outcomes_total{outcome}`` (#267): each outcome written on an image
  provider attempt (``image_reservations.outcome``: ``promoted``, ``rejected``, ``failed``,
  ``discarded``, ``settled``, ``adopted``, ``cancelled``, ``released_at_horizon``,
  ``abandoned_fallback``, ``late_discarded``, ``late_after_horizon``), and each
  ``late_duplicate`` return, which is reported but never stored.

Label values are enums, ULIDs, route names, HTTP statuses or sanitised model names (#44's rule),
never content. prometheus-client's default process, platform and GC collectors are removed.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import threading
from collections.abc import Iterable, Iterator
from contextvars import ContextVar

from fastapi import APIRouter, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    GC_COLLECTOR,
    PLATFORM_COLLECTOR,
    PROCESS_COLLECTOR,
    REGISTRY,
    Histogram,
    generate_latest,
)
from prometheus_client import Counter as PrometheusCounter
from prometheus_client.metrics_core import GaugeMetricFamily, Metric
from prometheus_client.registry import Collector
from sqlalchemy import Engine, select, text

from epistrel.core.config_changes import section
from epistrel.core.db import make_sync_engine
from epistrel.core.settings_schema import WorkerHealthSettings
from epistrel.core.tables import deployment_state

for _default in (PROCESS_COLLECTOR, PLATFORM_COLLECTOR, GC_COLLECTOR):
    with contextlib.suppress(KeyError):
        REGISTRY.unregister(_default)


class HeldCounts:
    """The increments ``holding_counts`` holds back: each ``(child, amount, exemplar)``.
    ``discard`` drops them; once its scope ended, an increment is never held (a task the scope
    started may outlive it)."""

    def __init__(self) -> None:
        self.held: list[tuple[PrometheusCounter, float, dict[str, str] | None]] = []
        self.open = True

    def discard(self) -> None:
        self.held.clear()


_HELD: ContextVar[HeldCounts | None] = ContextVar("epistrel_held_counts", default=None)


class Counter(PrometheusCounter):
    """Every counter of this module: an increment made inside ``holding_counts`` is held until
    the scope ends (#1126, ADR-276), so the counts of a turn commit attempt that is rolled back
    and retried can be dropped with it; anywhere else it counts at once."""

    def inc(self, amount: float = 1, exemplar: dict[str, str] | None = None) -> None:
        held = _HELD.get()
        if held is None or not held.open:
            super().inc(amount, exemplar)
            return
        self._raise_if_not_observable()  # type: ignore[no-untyped-call]
        if amount < 0:
            raise ValueError("Counters can only be incremented by non-negative amounts.")
        held.held.append((self, amount, exemplar))


@contextlib.contextmanager
def holding_counts() -> Iterator[HeldCounts]:
    """Hold this module's counter increments made in the block (in this task and the tasks it
    starts) and make them when it ends, unless ``HeldCounts.discard`` dropped them first: a
    turn's commit attempt (``core.events.operation``), whose rolled-back work a retry redoes
    and counts again (#1126). A nested scope hands what it kept to the enclosing one."""
    outer = _HELD.get()
    held = HeldCounts()
    token = _HELD.set(held)
    try:
        yield held
    finally:
        _HELD.reset(token)
        held.open = False
        if outer is not None and outer.open:
            outer.held.extend(held.held)
        else:
            for child, amount, exemplar in held.held:
                PrometheusCounter.inc(child, amount, exemplar)
        held.held.clear()


REQUEST_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)
UNMATCHED_ROUTE = "unmatched"
SCRAPE_TIMEOUT_S = 2.0

HTTP_DURATION = Histogram(
    "epistrel_http_request_duration_seconds",
    "REST request latency by route name, method and status.",
    ("route", "method", "status"),
    buckets=REQUEST_BUCKETS,
)
OPERATIONS = Counter(
    "epistrel_operations",
    "Engine calls, jobs and queued turns by kind and outcome (ok, rejected or error).",
    ("kind", "outcome"),
)

QUARANTINES = Counter(
    "epistrel_quarantines",
    "Memories quarantined, by reason (author: an author's call; repeated_implication: the "
    "output gate's convergence rule).",
    ("reason",),
)
SANITIZES = Counter("epistrel_sanitizes", "Memory texts sanitized by a surrogate.")
THUNKS = Counter(
    "epistrel_thunks",
    "Thunks by lifecycle event (introduced, resolved by a dependence, a binding rejected by "
    "reconciliation, expired).",
    ("event",),
)
LEDGER = Counter(
    "epistrel_ledger",
    "Promissory-ledger entries by event (created by a salient reference, discharged).",
    ("event",),
)
MINIMAL_COMMITS = Counter(
    "epistrel_minimal_commits",
    "Salient references discharged by the deterministic minimal commit.",
)
BELIEF_TRANSITIONS = Counter(
    "epistrel_belief_transitions",
    "Belief transitions written, by kind (observation, testimony, inference, discovery, "
    "correction, forgetting, revision, author, resolution).",
    ("kind",),
)
TESTIMONY_OUTCOMES = Counter(
    "epistrel_testimony",
    "Testimony outcomes written, one per witness and proposition heard (#162): accept, reject, "
    "suspend, speech_act_only.",
    ("outcome",),
)
ADJUDICATIONS = Counter(
    "epistrel_adjudications",
    "Testimony adjudications of salient witnesses (#162), by result: adjudicated (the model's "
    "decision taken), kept (the default stood: low confidence or a guarded verdict), defaulted "
    "(the budget or the per-turn cap left no call), unavailable (the model failed).",
    ("result",),
)
MULTI_TURNS = Counter(
    "epistrel_multi_turns",
    "Structured turns that rendered several primaries (#174), by interaction mode.",
    ("mode",),
)
ESCALATIONS = Counter(
    "epistrel_escalations",
    "Reactive characters whose narrated reaction needed a primary render (#176, FR-MULTI-10), "
    "by outcome: escalated (rendered as a primary) or deferred_fixed_role / deferred_budget.",
    ("outcome",),
)
PLAYER_AUTHORITY = Counter(
    "epistrel_player_authority",
    "Player input spans about another character (#180, FR-RESP-11), by player_authority mode and "
    "outcome: a request's complied / refused / unresolved, a co_author span narrated, or the "
    "code it was dropped with.",
    ("mode", "outcome"),
)
PRIMARIES_REDUCED = Counter(
    "epistrel_primaries_reduced",
    "Named primaries budget planning turned into reactive narration (#176, NFR-PERF-7 (6)).",
)
DIRECTOR_ORDER = Counter(
    "epistrel_director_order",
    "The director's ordering of a sequential turn's primaries (#174), by outcome: director (its "
    "order taken, a subset completed in request order) or skipped (request order: the budget, "
    "the model or an invalid answer).",
    ("outcome",),
)
SPECULATIONS = Counter(
    "epistrel_speculation",
    "Next-speaker speculations in sequential turns (#1117, ADR-240), by outcome: adopted (the "
    "early render was kept), discarded (its prompt differed, it failed, or it needed work it "
    "may not do), or unafforded (the unreserved remainder or the deadline refused it).",
    ("outcome",),
)
PROGRESSIVE_LEADS = Counter(
    "epistrel_progressive_lead",
    "Progressive turns' early delivery of the first speaker's clean leading beats (#1164, "
    "ADR-258), by outcome: delivered, or the code that stopped it (extraction, violation, "
    "effects, narrator, no_visible, held, off, not_first).",
    ("outcome",),
)
CHARACTERS_MODELED = Counter(
    "epistrel_characters_modeled",
    "Characters modeled lazily (#163, FR-EPI-9), by trigger: interaction (a direct interaction "
    "with a modeled character) or salience (the salience step, a render's introduction or the "
    "author's directive).",
    ("trigger",),
)
COULD_HAVE_KNOWN = Counter(
    "epistrel_could_have_known_checks",
    "Could-have-known checks by acquisition replay (#165), by outcome (known, no_path, "
    "not_applicable).",
    ("outcome",),
)
COULD_HAVE_KNOWN_FLAGS = Counter(
    "epistrel_could_have_known_flags",
    "Thunk resolutions flagged because the bound character would plausibly have known (#165), "
    "by severity (mild, moderate, strong).",
    ("severity",),
)
BELIEF_TRANSITIONS_REFUSED = Counter(
    "epistrel_belief_transitions_refused",
    "Belief transitions refused (self-attestation, an invalid antecedent, inconsistent "
    "confidence).",
)
PERCEPTION_REPAIRS = Counter(
    "epistrel_perception_repairs",
    "Perception qualifiers dropped because they could not be honored, by reason (no_path, "
    "sealed_barrier, no_channel, unknown_character, target_absent, unknown_location).",
    ("reason",),
)
RETIREMENTS = Counter(
    "epistrel_hot_retirements",
    "Memories retired from the hot set, by reason (covered, floor, uncovered).",
    ("reason",),
)
HOT_COUNTS_CORRECTED = Counter(
    "epistrel_hot_counts_corrected",
    "Stories whose stored hot-set counters the daily reconcile found wrong and corrected.",
)
CLAIMS_DETECTED = Counter(
    "epistrel_claims_detected",
    "Claims claim detection found, by layer (declared, detector, extraction) and category "
    "(FR-VERIFY-13): what was detected, apart from what was checked.",
    ("layer", "category"),
)
CLAIMS_CHECKED = Counter(
    "epistrel_claims_checked",
    "Detected claims verification checked, by verdict (supported, contradicted, novel, "
    "uncertain, denied) and category: what was checked, apart from what was detected.",
    ("verdict", "category"),
)
REPAIRS = Counter(
    "epistrel_repairs",
    "Beats the repair ladder corrected, by the rung accepted (narrowing, substitution, "
    "regeneration, safe_fallback) and FR-REPAIR-4 class (cosmetic, substitution, cascade).",
    ("rung", "class"),
)
REPAIR_RUNGS: dict[int, str] = {
    1: "narrowing",
    2: "substitution",
    3: "regeneration",
    4: "safe_fallback",
}
"""The ``rung`` label of ``epistrel_repairs_total``: each rung's name (label values are enums,
#44's rule)."""
REPAIR_CLASSES = frozenset({"cosmetic", "substitution", "cascade"})
REPAIR_DROPPED_RUNG = "dropped"
"""#1014: the ``rung`` label of a fallback line the drop rule removed."""
REPAIR_REGENERATIONS = Counter(
    "epistrel_repair_regenerations",
    "Repair regenerations, by outcome (accepted, failed: unusable output, model error or "
    "rejected candidate, skipped_max_attempts, skipped_budget) and code: the first violation's "
    "code (unpermitted:<reason>, hallucinated, contradicted, uncertain, ...; other otherwise).",
    ("outcome", "code"),
)
REGENERATION_OUTCOMES = frozenset({"accepted", "failed", "skipped_max_attempts", "skipped_budget"})
DENIAL_REASONS: tuple[str, ...] = (
    "external_value",
    "locked_canon",
    "state_change",
    "player_character",
    "other_character_secret",
    "player_authority",
    "policy",
    "protected_content",
)
"""``core.verify.permission.Reason``'s values (spelled here: this module imports no verifier)."""
REGENERATION_CODES: frozenset[str] = frozenset(
    {
        # a denied novel claim (``unpermitted:<reason>``; bare when no reason was recorded)
        "unpermitted",
        *(f"unpermitted:{reason}" for reason in DENIAL_REASONS),
        # the verifier's repair tags
        "hallucinated",
        "think_leak",
        "confabulation",
        "resolution_conflict",
        "copied_line",
        # a State finding's tag (``core.states.effects.TAGS``)
        "state_constraint",
        "effect_unresolved",
        "state_undeclared",
        "state_unpermitted",
        "state_capped",
        "state_unnarrated",
        "time_stop",
        "external_outcome_unconfirmed",
        "unprompted_skip",
        "unestimated_skip",
        # no tag: a hidden conflict, else the verdict (``core.verify.rules.VerdictKind``)
        "hidden_conflict",
        "supported",
        "contradicted",
        "novel",
        "uncertain",
        "unchecked",
    }
)
"""#1103: the ``code`` label of ``epistrel_repair_regenerations_total``: every value
``orchestrator.repair.ladder.violation_code`` can return (a test holds it to the enums it is
spelled from). Any other code counts as ``REGENERATION_OTHER``, so the label stays bounded; it is
a class of violation, never a story, character or profile id (FR-REPAIR-5(d))."""
REGENERATION_OTHER = "other"
COPIED_LINES = Counter(
    "epistrel_copied_lines",
    "Beats of a turn with several primaries flagged as copying another speaker's line (#1013), "
    "by outcome: regenerated (its one regeneration accepted) or dropped.",
    ("outcome",),
)
COPIED_LINE_OUTCOMES = frozenset({"regenerated", "dropped"})
REPAIR_RENDERS = Counter(
    "epistrel_repair_renders",
    "Renders that ran the repair ladder, by whether at least one regeneration ran.",
    ("regenerated",),
)


VERIFY_ESCALATIONS = Counter(
    "epistrel_verify_escalations",
    "Entailment escalations recorded at a turn's commit, by gate reason, predicate shape "
    "(layer|cardinality|temporal|polarity) and whether the model flipped the tentative verdict "
    "(true, false, none: no valid answer).",
    ("gate_reason", "shape", "flipped"),
)
VERIFY_SHADOW = Counter(
    "epistrel_verify_shadow",
    "Escalations a proposed gate tightening would have skipped, by predicate shape and whether "
    "skipping agreed with the model.",
    ("shape", "agreed"),
)


_SHAPE_LABEL = re.compile(r"^[a-z_]+$")


def shape_label(shape: str) -> str:
    """A predicate shape key as a label value: its four enum values joined by ``__`` (``|`` is
    outside #44's label grammar); ``other`` for anything that is not four enum values."""
    label = shape.replace("|", "__")
    return label if shape.count("|") == 3 and _SHAPE_LABEL.match(label) else "other"


def count_escalation(gate_reason: str, shape: str, flipped: bool | None) -> None:
    """Count one recorded escalation (``epistrel_verify_escalations_total``; #155)."""
    label = "none" if flipped is None else ("true" if flipped else "false")
    VERIFY_ESCALATIONS.labels(
        gate_reason=gate_reason, shape=shape_label(shape), flipped=label
    ).inc()


def count_shadow(shape: str, agreed: bool) -> None:
    """Count one would-have-skipped escalation (``epistrel_verify_shadow_total``; #155)."""
    VERIFY_SHADOW.labels(shape=shape_label(shape), agreed="true" if agreed else "false").inc()


PERCEPTION_REPAIR_REASONS = (
    "no_path",
    "sealed_barrier",
    "no_channel",
    "unknown_character",
    "target_absent",
    "unknown_location",
)


def count_perception_repair(reason: str) -> None:
    """Count one dropped perception qualifier (``epistrel_perception_repairs_total{reason}``)."""
    if reason not in PERCEPTION_REPAIR_REASONS:
        raise ValueError(f"unknown perception repair reason {reason}")
    PERCEPTION_REPAIRS.labels(reason=reason).inc()


def count_repair(rung: int, repair_class: str, *, dropped: bool = False) -> None:
    """Count one corrected beat (``epistrel_repairs_total{rung,class}``; #1014: a fallback line
    the drop rule removed counts as ``rung="dropped"`` only); a rung or class outside the
    ladder's is a programming error."""
    if rung not in REPAIR_RUNGS or repair_class not in REPAIR_CLASSES:
        raise ValueError(f"unknown repair rung {rung} or class {repair_class}")
    label = REPAIR_DROPPED_RUNG if dropped else REPAIR_RUNGS[rung]
    REPAIRS.labels(rung=label, **{"class": repair_class}).inc()


def regeneration_code(code: str) -> str:
    """#1103: ``code`` as the ``code`` label: itself when it is in ``REGENERATION_CODES``, else
    ``other``."""
    return code if code in REGENERATION_CODES else REGENERATION_OTHER


def count_regeneration(outcome: str, code: str) -> None:
    """Count one regeneration outcome (``epistrel_repair_regenerations_total{outcome,code}``;
    #1014, #1103: ``code`` is the first violation's, bounded by ``regeneration_code``); an
    outcome outside the four is a programming error."""
    if outcome not in REGENERATION_OUTCOMES:
        raise ValueError(f"unknown regeneration outcome {outcome}")
    REPAIR_REGENERATIONS.labels(outcome=outcome, code=regeneration_code(code)).inc()


def count_copied_line(outcome: str) -> None:
    """Count one copied line's outcome (``epistrel_copied_lines_total{outcome}``; #1013); an
    outcome outside the two is a programming error."""
    if outcome not in COPIED_LINE_OUTCOMES:
        raise ValueError(f"unknown copied-line outcome {outcome}")
    COPIED_LINES.labels(outcome=outcome).inc()


def count_repair_render(regenerated: bool) -> None:
    """Count one render that ran the repair ladder (``epistrel_repair_renders_total``;
    #1014)."""
    REPAIR_RENDERS.labels(regenerated="true" if regenerated else "false").inc()


TURN_DEGRADATION = Counter(
    "epistrel_turn_degradation",
    "Degradation steps committed turns took, by step (NFR-PERF-7's ladder: skip_polish, "
    "repair_deterministic, testimony_defaulted, entailment_safe_disposition, "
    "unestimated_skip_removed, primaries_reduced, primaries_deferred, "
    "beat_replaced_safe_fallback; and every other stage's: safe_fallback, "
    "salience_skipped, narrator_skipped, ...).",
    ("step",),
)
BUDGET_REJECTED = Counter(
    "epistrel_budget_rejected",
    "Calls and queued turns refused before any model call because the budget could not cover "
    "the calls the safety reservation needs (reason budget_below_safety_minimum) or the deadline "
    "could not fit them at the latency estimates (reason deadline_below_safety_minimum).",
    ("reason",),
)
COMMIT_RETRIES = Counter(
    "epistrel_commit_retries",
    "Turn commit transactions run again after Postgres rolled them back for a deadlock or a "
    "serialization failure, by reason (deadlock, serialization_failure) and how the retry "
    "ended (committed; conflict: a second conflict, answered 503 database_unavailable; other: "
    "any other error or a revalidation).",
    ("reason", "outcome"),
)
IMAGE_COUNTER_DRIFT = Counter(
    "epistrel_image_counter_drift",
    "Image limit counters whose stored sums differ from their reservation records' (scope "
    "deployment or entry), and held records whose job is terminal or missing (stuck_held), "
    "per reconcile run (#262).",
    ("scope",),
)
IMAGE_REVALIDATION = Counter(
    "epistrel_image_revalidation",
    "Story image jobs' revalidations at promotion, by outcome (ok, wait, needs_evaluation, "
    "stale, target_gone; #264).",
    ("outcome",),
)
IMAGE_REVALIDATION_OUTCOMES = frozenset({"ok", "wait", "needs_evaluation", "stale", "target_gone"})


def count_revalidation(outcome: str) -> None:
    """Count one story image revalidation (``epistrel_image_revalidation_total{outcome}``;
    #264); an outcome outside the five is a programming error."""
    if outcome not in IMAGE_REVALIDATION_OUTCOMES:
        raise ValueError(f"unknown image revalidation outcome {outcome}")
    IMAGE_REVALIDATION.labels(outcome=outcome).inc()


IMAGE_ATTEMPT_OUTCOMES = Counter(
    "epistrel_image_attempt_outcomes",
    "Image provider attempts' outcomes, as written on their records, and late duplicate "
    "and late unaccounted returns (#267, #268).",
    ("outcome",),
)
IMAGE_ATTEMPT_OUTCOME_VALUES = frozenset(
    {
        "promoted",
        "rejected",
        "failed",
        "discarded",
        "settled",
        "adopted",
        "cancelled",
        "released_at_horizon",
        "abandoned_fallback",
        "late_discarded",
        "late_after_horizon",
        "late_duplicate",
        "presumed",
        "resent",
        "late_after_presumed",
        "late_unaccounted",
    }
)


def count_attempt_outcome(outcome: str) -> None:
    """Count one image attempt outcome (``epistrel_image_attempt_outcomes_total{outcome}``;
    #267); an outcome outside ``IMAGE_ATTEMPT_OUTCOME_VALUES`` is a programming error."""
    if outcome not in IMAGE_ATTEMPT_OUTCOME_VALUES:
        raise ValueError(f"unknown image attempt outcome {outcome}")
    IMAGE_ATTEMPT_OUTCOMES.labels(outcome=outcome).inc()


IMAGE_AUTO_JOBS_QUEUED = Counter(
    "epistrel_image_auto_jobs_queued",
    "Automatic illustration jobs queued in a turn's commit, by pipeline (lite, structured; #265).",
    ("pipeline",),
)
IMAGE_AUTO_POINTS_DROPPED = Counter(
    "epistrel_image_auto_points_dropped",
    "Illustration points a turn marked that were not queued: beyond the story's "
    "max_auto_images_per_turn (cap), or on a beat the turn did not commit (unmapped; #265).",
    ("reason",),
)
IMAGE_AUTO_HINTS_DROPPED = Counter(
    "epistrel_image_auto_hints_dropped",
    "Illustration hints dropped as invalid: a Lite tag whose value is not one of the three "
    "reasons, or a structured render's illustrate entry that does not validate (#265).",
)
IMAGE_AUTO_POINT_REASONS = frozenset({"cap", "unmapped"})


def count_auto_queued(pipeline: str, n: int) -> None:
    """Count ``n`` automatic illustration jobs a turn queued (``pipeline``: lite, structured)."""
    if n:
        IMAGE_AUTO_JOBS_QUEUED.labels(pipeline=pipeline).inc(n)


def count_auto_points_dropped(reason: str, n: int = 1) -> None:
    """Count ``n`` illustration points not queued (``cap`` or ``unmapped``)."""
    if reason not in IMAGE_AUTO_POINT_REASONS:
        raise ValueError(f"unknown dropped-point reason {reason}")
    if n:
        IMAGE_AUTO_POINTS_DROPPED.labels(reason=reason).inc(n)


def count_auto_hints_dropped(n: int = 1) -> None:
    """Count ``n`` invalid illustration hints dropped."""
    if n:
        IMAGE_AUTO_HINTS_DROPPED.inc(n)


_STEP_LABEL = re.compile(r"^[a-z][a-z_]{0,63}$")
OTHER_STEP = "other"


def step_label(step: str) -> str:
    """A degradation step's name as a label value: the step names are code constants (snake
    case identifiers); anything else is ``other``, so a label never carries content (#44)."""
    return step if _STEP_LABEL.match(step) else OTHER_STEP


def count_degradation(steps: Iterable[str]) -> None:
    """Count each degradation step a committed turn took
    (``epistrel_turn_degradation_total{step}``; #456)."""
    for step in steps:
        TURN_DEGRADATION.labels(step=step_label(step)).inc()


def count_budget_rejected(reason: str = "budget_below_safety_minimum") -> None:
    """Count one call or queued turn refused before any model call
    (``epistrel_budget_rejected_total{reason}``; #456; #602's ``reason``: the error code)."""
    BUDGET_REJECTED.labels(reason).inc()


COMMIT_RETRY_REASONS = {"40P01": "deadlock", "40001": "serialization_failure"}
COMMIT_RETRY_OUTCOMES = ("committed", "conflict", "other")


def count_commit_retry(sqlstate: str, outcome: str) -> None:
    """Count one retried turn commit (``epistrel_commit_retries_total{reason,outcome}``; #1126,
    ADR-276) by the SQLSTATE that caused it; a SQLSTATE or an outcome outside the bounded sets
    is a programming error."""
    if sqlstate not in COMMIT_RETRY_REASONS or outcome not in COMMIT_RETRY_OUTCOMES:
        raise ValueError(f"unknown commit retry {sqlstate} or outcome {outcome}")
    COMMIT_RETRIES.labels(reason=COMMIT_RETRY_REASONS[sqlstate], outcome=outcome).inc()


HOT_SCOPES = ("character", "story")

_GAUGES_SQL = text(
    """
    SELECT
      (SELECT count(*) FROM jobs WHERE status = 'running') AS running,
      (SELECT count(*) FROM worker_heartbeats
        WHERE at > now() - make_interval(secs => :timeout)) AS alive,
      (SELECT coalesce(extract(epoch FROM now() - min(due)), 0) FROM (
          SELECT due_at AS due FROM timers
           WHERE due_at < now() AND (lease_until IS NULL OR lease_until < now())
          UNION ALL
          SELECT next_run_at FROM recurring_tasks WHERE next_run_at < now()
        ) AS overdue) AS overdue_s
    """
)
_QUEUED_SQL = text("SELECT kind, count(*) AS n FROM jobs WHERE status = 'queued' GROUP BY kind")
_OVERFLOW_SQL = text(
    "SELECT scope, count(*) AS n, coalesce(sum(excess), 0) AS excess FROM overflow_episodes "
    "WHERE closed_turn IS NULL GROUP BY scope"
)
_TURN_QUEUE_SQL = text(
    """
    SELECT q.story_id, count(*) AS n FROM turn_queue q
      JOIN operations o ON o.operation_id = q.operation_id
     WHERE o.status = 'queued'
     GROUP BY q.story_id
    """
)


class SchedulerGauges(Collector):
    """Job, timer and worker gauges read at scrape time from the bound database (none when no
    app is running in this process)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._engine: Engine | None = None
        self._url: str | None = None
        self._binds = 0

    def bind(self, url: str) -> None:
        with self._lock:
            self._binds += 1
            if self._engine is None:
                self._url = url
                self._engine = make_sync_engine(
                    url, pool_size=1, max_overflow=0, connect_args={"connect_timeout": 2}
                )

    def unbind(self) -> None:
        with self._lock:
            self._binds = max(0, self._binds - 1)
            if self._binds == 0 and self._engine is not None:
                self._engine.dispose()
                self._engine = None
                self._url = None

    def describe(self) -> Iterator[Metric]:
        return iter(())

    def collect(self) -> Iterator[Metric]:
        with self._lock:
            engine = self._engine
        if engine is None:
            return
        try:
            with engine.connect() as conn:
                conn.execute(text(f"SET LOCAL statement_timeout = {int(SCRAPE_TIMEOUT_S * 1000)}"))
                settings = section(
                    WorkerHealthSettings,
                    conn.scalar(select(deployment_state.c.settings).limit(1)),
                )
                row = conn.execute(
                    _GAUGES_SQL, {"timeout": settings.worker_heartbeat_timeout}
                ).one()
                queued = conn.execute(_QUEUED_SQL).all()
                waiting = conn.execute(_TURN_QUEUE_SQL).all()
                overflowing = {str(r.scope): r for r in conn.execute(_OVERFLOW_SQL)}
        except Exception:
            return
        excess = GaugeMetricFamily(
            "epistrel_hot_overflow",
            "How far the hot sets with an open overflow episode are over their budgets, summed "
            "over the stories (0: no episode open), by scope (character, story).",
            labels=["scope"],
        )
        episodes = GaugeMetricFamily(
            "epistrel_hot_overflow_episodes_open",
            "Open hot-set overflow episodes, by scope (character, story).",
            labels=["scope"],
        )
        for scope in HOT_SCOPES:
            found = overflowing.get(scope)
            excess.add_metric([scope], float(found.excess) if found is not None else 0.0)
            episodes.add_metric([scope], float(found.n) if found is not None else 0.0)
        yield excess
        yield episodes
        family = GaugeMetricFamily(
            "epistrel_jobs_queued", "Queued background jobs by kind.", labels=["kind"]
        )
        for kind, count in queued:
            family.add_metric([str(kind)], float(count))
        yield family
        turns = GaugeMetricFamily(
            "epistrel_turn_queue_depth",
            "Turns waiting in a story's turn queue behind the one in progress (stories with "
            "none waiting are absent).",
            labels=["story_id"],
        )
        for story_id, count in waiting:
            turns.add_metric([str(story_id)], float(count))
        yield turns
        yield GaugeMetricFamily(
            "epistrel_jobs_running", "Background jobs running now.", value=float(row.running)
        )
        yield GaugeMetricFamily(
            "epistrel_timers_overdue_seconds",
            "Age of the oldest overdue timer or recurring task (0: none).",
            value=float(row.overdue_s or 0),
        )
        yield GaugeMetricFamily(
            "epistrel_workers_alive",
            "Worker loops with a heartbeat within worker_heartbeat_timeout.",
            value=float(row.alive),
        )


GAUGES = SchedulerGauges()
REGISTRY.register(GAUGES)


def render_metrics() -> bytes:
    """The default registry in the Prometheus text format (blocking: the gauges query)."""
    return generate_latest(REGISTRY)


router = APIRouter(tags=["ops"])


@router.get(
    "/metrics",
    operation_id="metrics",
    summary="Prometheus metrics",
    description="The Prometheus text exposition of the engine's metrics: identifiers and counts "
    "only, never story content (invariant 3). Served without a credential (invariant 4).",
    response_class=Response,
    responses={200: {"content": {"text/plain": {"schema": {"type": "string"}}}}},
)
async def metrics() -> Response:
    body = await asyncio.to_thread(render_metrics)
    return Response(content=body, media_type=CONTENT_TYPE_LATEST)


__all__ = [
    "ADJUDICATIONS",
    "BELIEF_TRANSITIONS",
    "BELIEF_TRANSITIONS_REFUSED",
    "BUDGET_REJECTED",
    "CHARACTERS_MODELED",
    "COPIED_LINES",
    "COPIED_LINE_OUTCOMES",
    "COULD_HAVE_KNOWN",
    "COULD_HAVE_KNOWN_FLAGS",
    "DIRECTOR_ORDER",
    "ESCALATIONS",
    "GAUGES",
    "HOT_COUNTS_CORRECTED",
    "HOT_SCOPES",
    "HTTP_DURATION",
    "IMAGE_ATTEMPT_OUTCOMES",
    "IMAGE_ATTEMPT_OUTCOME_VALUES",
    "IMAGE_AUTO_HINTS_DROPPED",
    "IMAGE_AUTO_JOBS_QUEUED",
    "IMAGE_AUTO_POINTS_DROPPED",
    "IMAGE_AUTO_POINT_REASONS",
    "IMAGE_COUNTER_DRIFT",
    "IMAGE_REVALIDATION",
    "IMAGE_REVALIDATION_OUTCOMES",
    "LEDGER",
    "MINIMAL_COMMITS",
    "MULTI_TURNS",
    "OPERATIONS",
    "OTHER_STEP",
    "PERCEPTION_REPAIRS",
    "PERCEPTION_REPAIR_REASONS",
    "PLAYER_AUTHORITY",
    "PRIMARIES_REDUCED",
    "PROGRESSIVE_LEADS",
    "QUARANTINES",
    "REGENERATION_CODES",
    "REGENERATION_OTHER",
    "REPAIRS",
    "REPAIR_CLASSES",
    "REPAIR_REGENERATIONS",
    "REPAIR_RENDERS",
    "REPAIR_RUNGS",
    "REQUEST_BUCKETS",
    "RETIREMENTS",
    "SANITIZES",
    "SPECULATIONS",
    "TESTIMONY_OUTCOMES",
    "THUNKS",
    "TURN_DEGRADATION",
    "SchedulerGauges",
    "count_attempt_outcome",
    "count_auto_hints_dropped",
    "count_auto_points_dropped",
    "count_auto_queued",
    "count_budget_rejected",
    "count_copied_line",
    "count_degradation",
    "count_perception_repair",
    "count_regeneration",
    "count_repair",
    "count_repair_render",
    "count_revalidation",
    "regeneration_code",
    "render_metrics",
    "router",
    "step_label",
]
