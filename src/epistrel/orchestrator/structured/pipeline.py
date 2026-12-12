"""The structured turn: plan → render → detect → verify → (repair) → compose → commit
(FR-TURN-1,4,5,6, FR-CAT-12, FR-RESP-1,8,12, FR-GUARD-5, FR-COMMIT-7, FR-MEM-1,5; docs/02 §4.4,
§4.9, §5; #150).

``Engine.respond`` plays a turn here when the story's effective configuration runs the
``structured`` pipeline (#129's ``level_at_least(settings, "pipeline", "structured")``, from
#113's ``effective.py``; never a request flag). Everything the request may do and every
precheck is the Lite turn's (``orchestrator.lite.pipeline.respond``): the cast check, the
archived and paused checks, the idempotency claim, the expected revision, the viewpoint, the
budget (#69), the input gate (#56) and the turn gate (#63). Two differences: one character is
rendered (an explicit ``render_character_ids`` of two or more is 422 ``validation_error``;
unnamed, the first non-player character after the actor by ``ordinal``), and the turn is one
``turn`` operation under #47's revision protocol with a ``StructuredReadSet`` (#136): every
keyed lookup its verdicts rely on is recorded, and a change to one regenerates the turn.

**Read** (the operation's snapshot, ``begin``): #57's turn inputs (rating guidance, custom
instructions, text pins, the rolling summary when the profile keeps one, the cast, a scenario
story's scenario text and director notes), the fingerprint stamp (#109), the rendering
character's working memory (``core.memory.records.working_memory``: the latest
``render.working_memory_beats`` beats as it perceives them, FR-MEM-5) and the narrator's, the
scene (#137, through ``KeyedLookup``), the director guidance (#122's notes and #149's
unmaterialized ``director`` items, ``core.genesis.structured.deferred_items``), and the
narrator's triggers. The narrator renders first, and only, when the turn needs narration
(deterministic): the scene changed since the last turn, the player's input addresses no
character (it says nothing and its action names no cast member), or a salient reference is
still open in #146's ledger.

**Render** (``produce``, inside #68's output gate): each render retrieves afresh (#141's
``core.retrieval.pipeline.retrieve`` for the rendering character's viewpoint, the turn's read
set, embedders counted with ``counted_embedder``; the narrator's for ``omniscient``), assembles
its prompt (``orchestrator.structured.prompt``) and calls ``generation`` with a beat
``response_schema`` (``orchestrator.structured.render``). Introduced characters without an age
are repaired by one batched age-repair call. The draft the gate checks is every beat's text
(``think`` and ``latent`` are stored content too), carrying the records and pins its prompt
held (``policies.implication.draft_context``) so a rejected render implicates them and an
``Implicator`` can quarantine a repeat offender (FR-GUARD-5, #145); the regeneration retrieves
again without it. A render every attempt of which broke a policy ends as the safe fallback, one
``say`` of the rendering character.

**Detect and verify** (after the gate): each beat's declared propositions are normalized
(#140's ``normalize_declared``: an unregistered relation registers), #148's ``ClaimDetector``
runs over the player's input and every render (with a connection, so an extraction claim's
relation registers too), and every detected claim goes to #142's verifier
(``story_verifier``, one per turn) beat by beat with its asserter (#144's permission). A
``StagedSource`` lays the turn's earlier permitted claims over canon, so a later beat sees what an
earlier one established (the same-turn overlay). One ``Introductions`` per turn (#479,
``core.verify.introduce``; shared by the follow-up's and the repairs' re-checks and the composed
message's detection) mints an id for an untracked place or object a claim names. #1163: a
render's check runs in two phases (``turn_check``, ``TurnCheck``): phase A normalizes and runs
layers (a) and (b), phase B runs the extraction backstop and then verifies every beat in beat
order; ``TurnCheck.verify_to`` can verify a settled prefix of beats between the two. A ``say``'s
labels follow
(``core.turns.beats``): ``objective_relation`` from the verdicts, ``belief_relation``
``unknown``, ``intent`` as declared. Salience (#146) reads every render's observable beats.

**Stage and commit** (one transaction): the player's input at beat 1 (with its labels,
propositions and mentions), the rejected drafts as ``guardrail_output_rejected`` (#145's payload
v2), each beat as its ``beat_<kind>`` event (#150's registered types; narrator beats first, then
the character's), a ``character_defined`` per introduction, the composed message (a
``message_rendered`` event with ``composed`` after the beats) and, when the polish was rejected,
its ``composition_rejected`` audit record. The commit steps write, in order: the introduced
characters and their canon ``age`` facts; the permitted canon
(``core.canon.canonize.canonize_all``, each request with the minted entities its claim
names, ``canon_requests``: only a canonized claim creates one) and every ``latent`` beat's
propositions with its declared visibility (FR-TURN-4); the utterances; the episodic
memories of the observable beats (``write_episodic``, with each beat's occasion from
``beat_occasion``; under per-character partitions with perception on, #161's routing instead:
``route_committed`` routes every beat at the level current at commit and the memory sink writes
one memory per perceiver, the qualifiers having been validated before staging,
``validate_perception``); the salient references (``record_salience``), the dependences
(``apply_dependences`` → ``lifecycle.depend``), the incidental details (FR-COMMIT-9:
``detail_claims`` → ``boundary.depend_on_detail``, a novel ``think``/``do`` claim about an
attribute a ``consequential`` fact leaves open, never canonized itself) and the turn's close
(``close_turn``, its ``follow_up`` seam); and ``operations.turn_report`` (#69's report plus
``render``, ``detection``, ``verify``, ``uncertain_claims``, ``commit`` and ``composition``).

**Compose** (#152, ``orchestrator.compose``, after the repair ladder and before the commit
transaction: an ordinary turn commits its beats and its response together, docs/02 §7): the
post-repair beats as the resolved viewpoint receives them are polished by one ``generation``
call (``composition.j2``) and the polished text passes #68's output gate and the final check
(#148's detection on the composed text, every claim traced to a beat, attribution, no private
thought for a character viewpoint); otherwise, or when the polish is off, skipped under budget
pressure or the turn has one beat, the message is the deterministic assembly of the beats. The
composed message's detection call (C) is reserved at planning (#156) and released when the
assembly is used. A composition failure changes no beat: the events are
the same either way.

**The result** is M3's ``RespondResult``: the composed message, the turn's beats for the
resolved viewpoint (a character viewpoint never gets ``think`` or ``latent``; an omniscient one
gets them, labelled), and the degradation of every stage with its cause (the output gate's,
retrieval's, detection's, verification's, salience's and the ledger's).

A render that stays malformed after #53's retries fails the turn: 503 ``model_unavailable``,
``details.reason = invalid_structure`` (``age_unrepaired`` for the age repair) with
``details.structural_errors``; the operation ends ``failed`` and nothing is recorded but why
(#1092, ``_record_structure_failure``: ``turn_report.failure`` = ``render.failure_record``, the
render, reason, attempts and content-free structural codes, and one WARNING line with the same).
#1092 (FR-MULTI-11, FR-GUARD-6, FR-MODEL-6): in a turn with several primaries, a primary's render
that never validates (``invalid_structure``) releases that primary's safe fallback line instead
(``safe_fallback`` with cause ``invalid_structure``, and ``render_invalid_structure``), and the
other primaries' renders stand; ``turn_report.structure_failures`` lists each such render. A
single primary's keeps the 503 (#157, E-07).

**Repair** (#151, ``repair_turn``, after the follow-up render and before the commit): when the
profile's ``repair`` module is on, every rendered beat with a claim that ``needs_repair``
(contradicted, undecided under the ``repair`` disposition, or an ``unpermitted`` novel claim;
not a ``say`` declared deceptive or joking) goes to ``orchestrator.repair.ladder.RepairLadder``;
the correction it accepts (re-detected and re-verified) replaces the beat at its position with
``repaired_from {rung, class}``, the rejected beat's canon requests are dropped, and the commit
stages each repaired beat's ``verify_verdict`` and every rejected text as ``render_rejected``
(both ``audit``), with ``turn_report.repairs`` and ``epistrel_repairs_total``. With the module
off a contradicted beat stands, labelled. #1014 (FR-REPAIR-5): ``repair.max_attempts`` is each
render's (``render_key``), the drop rule (``drop_fallbacks``) runs after each repair pass over
the turn so far, and each repair's ``degradation_details`` entry is per beat
(``repair_details``), with ``turn_report.repair``'s totals. #1013 (FR-MULTI-8,11): with
several primaries ``repair_turn`` also checks each beat, and each repair candidate, for a
sentence another speaker already said in the turn (``copies``; ``copy_scope``), regenerated
once or dropped.

**Regenerate** (#154, ``regenerate``): the head turn's recorded input is played again as a new
variant. Its reads leave the replaced variant's records out (``core.membership.excluding``), so
the render, retrieval, verification and the thunk reads see the story as it stood before the
turn; the commit retires the old variant (``dormant``) and ``core.commit.boundary`` reverts what
it committed. ``turn_report.regenerated_variant`` names the variant replaced (FR-FB-3) and
``turn_report.commit`` counts ``reverted_facts`` and ``reopened_thunks``. The turn's check runs
#154's resolution screen (``orchestrator.commit.resolution``): a binding of an open thunk that
conflicts with recorded history is a contradiction the repair ladder steers away from
(``reconciliations``, ``rejected_bindings``); the renders carry the deferral bias while an
earlier turn's thunk is open (``prompt.RESOLUTION_STEERING``).

**Budget** (#156, ``orchestrator.structured.planner``): the turn is planned before its first
model call (``plan_structured``: one primary, B one extraction per planned render, C the
composed message's detection, G the model-assisted guardrail calls; a cap below ``1 + B + C +
G`` is 422 ``budget_below_safety_minimum`` with nothing recorded). B and C are owner-only
(``TurnBudget.named``); the player's input is detected by layers (a) and (b) only; unused B is
released once the renders are detected, C by the deterministic assembly. A triggered narrator
reserves its render and extraction or is skipped (``narrator_skipped``); the age repair
displaces optional work (503 ``age_unrepaired`` at the exact minimum); salience, entailment,
the follow-up render, a model repair and the polish are optional work (``try_optional``), given
up in NFR-PERF-7's order (``skip_polish``, ``repair_deterministic``,
``entailment_safe_disposition``; ``salience_skipped`` leaves every beat texture); a render
whose reserved extraction cannot start before the deadline is replaced by the safe fallback
(``beat_replaced_safe_fallback``). No beat commits without a detection record
(``undetected_beats``). ``turn_report.budget`` adds ``minimum``, ``reservation``, ``released``,
``used_by_kind`` and ``plan``.

**State effects** (#187, ``orchestrator.structured.effects``; FR-TURN-11, FR-STATE-5,6,
FR-RESP-7): each attempt reads the story's States (``effects.load``); the renders' schemas
validate each beat's ``effects`` against them (``render.effect_errors``: ``invalid_structure``),
the narrator's prompt lists every State with its value and a character's its declarable ones
(``## Tracked values``). After each primary's verification its effects are dry-run (the
snapshot plus the turn's earlier effects, #174's stage in a sequential turn) and its prose read
for State changes it declared no effect for; each finding is a claim that ``needs_repair``
(``state_constraint``, ``effect_unresolved``, ``state_undeclared``) and goes to the ladder, its
re-check dry-running the repaired render's effects again. What the ladder could not run for is
settled deterministically after reconciliation (``settle_states``). The commit applies the
surviving effects first (``effects.apply_declared``; a violation there regenerates the turn),
records the turn's State reads for the rebase re-check (``effects.remember``) and the response
returns the committed changes (``state_effects``; ``turn_report.state_effects``).

**Reconciliation and the audience filter** (#177): after #175's adjudication and the repairs,
``reconcile_checked`` reconciles the turn's concurrent commitments on one timeline
(``orchestrator.structured.reconcile``: a contradictory pair's loser rewritten as an attempt or
its ``latent`` dropped; ``turn_report.reconcile``, the response's ``reconcile``, a
``turn_reconciled`` audit event). The composition then takes the beats the output viewpoint
receives (``audience_of``, ``core.epistemic.audience``: routed over the scene at the turn's
start with the moves its canon writes stage, under the request's or the story's
``player_view``), the content it withheld held against it (``fidelity_leak``); the message
records the level and player view it was filtered under, and the response's beats come from the
same filter over the committed turn (``core.history.filtered_turn_beats``). The player's
``whisper_to`` qualifies the input's ``say`` like a render's (``target_absent`` repaired
silently); a ``think`` in the input is dropped (``turn_report.player_think_dropped``).

Logs carry ids and counts only (invariant 3).
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass, field, replace
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from epistrel.core import idempotency, pause, turn_gate, turn_memo, world_clock
from epistrel.core import outbox as core_outbox
from epistrel.core import pending as pending_writes
from epistrel.core.bench import PRESENT
from epistrel.core.canon import facts as canon_facts
from epistrel.core.canon.canonize import CanonRequest, canonize_all
from epistrel.core.commit import boundary, hidden, lifecycle, matching
from epistrel.core.commit import epistemic as knowledge_flags
from epistrel.core.commit import salience_shadow as salience_samples
from epistrel.core.commit.sketch import ThunkSketch, fills, open_sketch
from epistrel.core.concurrency import (
    ConfigRecheck,
    KeyedReadSetSource,
    Regenerate,
    RevalidationRequired,
    check_expected_revision,
    run_with_revalidation,
)
from epistrel.core.concurrency import decide as revalidation_decide
from epistrel.core.config_changes import read_section
from epistrel.core.context import RequestContext
from epistrel.core.enums import (
    PRIOR_SETTLEMENT_INCOMPLETE,
    SETTLEMENT_INCOMPLETE,
    OperationKind,
    OperationStatus,
    Provenance,
    RecordProvenance,
    ScheduledStatus,
    StagedTurnStage,
    StateType,
    StoryStatus,
)
from epistrel.core.epistemic import audience as audience_rules
from epistrel.core.epistemic import context as character_context
from epistrel.core.epistemic import exposure as exposure_records
from epistrel.core.epistemic import modeling as char_modeling
from epistrel.core.epistemic import observation as _observation  # noqa: F401 - registers the sink
from epistrel.core.epistemic import perception, replay
from epistrel.core.epistemic import scene as scene_loader
from epistrel.core.epistemic import testimony as testimony_rules
from epistrel.core.epistemic import transitions as belief_transitions
from epistrel.core.epistemic.conflicts import STATE as STATE_CONFLICT
from epistrel.core.epistemic.context import CharacterContext
from epistrel.core.epistemic.stage import Acceptance, StagedBeat, TurnStage
from epistrel.core.erasure.index import index_records
from epistrel.core.erasure.records import operation_record
from epistrel.core.errors import InvalidRequest, RevisionConflict, StoryArchived, TimelineChanged
from epistrel.core.events import Operation
from epistrel.core.events.types import (
    BeatLabels,
    CompositionRejected,
    MessageRendered,
    PlayerInput,
    RenderRejected,
    TurnReconciled,
    VerifyVerdict,
)
from epistrel.core.genesis.structured import deferred_items
from epistrel.core.history import filtered_turn_beats, visible_details
from epistrel.core.images import story_images
from epistrel.core.membership import (
    Position,
    active_operation,
    beat_steps,
    bound_of,
    excluding,
    step_of,
)
from epistrel.core.memory import records
from epistrel.core.policies.evaluate import evaluate
from epistrel.core.policies.model import ModelAssistedRule, Target
from epistrel.core.profiles.capabilities import level_at_least, module_on
from epistrel.core.profiles.effective import (
    ProfileVersionRef,
    StoryProfile,
    effective_configuration,
)
from epistrel.core.profiles.fingerprint import Stamp
from epistrel.core.profiles.reservation import extraction_on
from epistrel.core.profiles.schema import ON as ON_LEVEL
from epistrel.core.profiles.schema import ProfileSettings, merge_interpretive
from epistrel.core.propositions import store
from epistrel.core.propositions.model import Polarity, Proposition, TemporalKind
from epistrel.core.propositions.registry import (
    Registry,
    auto_name,
    canonical,
    consider_proposals,
    file_identity_proposal,
)
from epistrel.core.propositions.registry import forget as forget_registries
from epistrel.core.propositions.registry import load as load_registry
from epistrel.core.propositions.registry import turn_cache as registry_turn_cache
from epistrel.core.propositions.vocabulary import CLOCK_CHECKS, CORE_BY_NAME
from epistrel.core.readset import KeyedLookup, StructuredReadSet
from epistrel.core.repair.rungs import name_words
from epistrel.core.repair.rungs import sentences as sentence_spans
from epistrel.core.resolution import identity as identity_rules
from epistrel.core.resolution.context import load_context, load_index
from epistrel.core.resolution.entities import NARRATOR, PLAYER
from epistrel.core.resolution.types import Mention, ReasonCode
from epistrel.core.retrieval import coverage_marks
from epistrel.core.retrieval.lexical import LexicalSearch
from epistrel.core.retrieval.pipeline import (
    RetrievalQuery,
    RetrievalResult,
    beat_occasion,
    deferring_touches,
    flush_touches,
    retrieve,
)
from epistrel.core.settings_schema import (
    CHARACTER_VIEWPOINT_PREFIX,
    DEFAULT_DIRECTIVE_SUPPORT,
    OMNISCIENT,
    DirectiveSupport,
    ResolvedGeneration,
    VerifySettings,
    resolve_generation,
    state_tie_break_name,
)
from epistrel.core.states import external as external_values
from epistrel.core.states.effects import TIME_STOP, UNESTIMATED_SKIP, UNPROMPTED_SKIP
from epistrel.core.tables import characters, entity_aliases, events, facts, operations, stories
from epistrel.core.tables.characters import TRUE_AGE_MAX, TRUE_AGE_MIN
from epistrel.core.tables.commitments import thunks
from epistrel.core.tables.operations import REGENERATED_VARIANT
from epistrel.core.tables.propositions import entities
from epistrel.core.turn_gate import Concurrency
from epistrel.core.turns import (
    CastEntry,
    RecordedTurn,
    StoryCast,
    TurnInputs,
    cast_at_turn,
    joined_input,
    read_correctable,
    read_regenerable,
    read_story_cast,
    read_turn_inputs,
)
from epistrel.core.turns.assembly import PRIVATE_KINDS
from epistrel.core.turns.beats import (
    AGE,
    LATENT_UNNORMALIZED,
    OBSERVABLE_KINDS,
    AssertedClaim,
    DeclaredSalient,
    Introduction,
    TurnBeat,
    beat_event_ids,
    stage_beats,
    stage_introductions,
    utterance_of,
    visibility_of,
    write_character_facts,
    write_introductions,
    write_utterances,
)
from epistrel.core.verify import attribution, duplicates
from epistrel.core.verify.detect import DeclaredClaim, DetectBeat, DetectedClaim, Detection
from epistrel.core.verify.introduce import Introductions
from epistrel.core.verify.normalize import (
    RELATION_ALIASES,
    ClaimSketch,
    Unnormalizable,
    normalize_declared,
)
from epistrel.core.verify.permission import Asserter
from epistrel.core.verify.protected import PrivateRecord
from epistrel.core.verify.rules import CANON, Record, Verdict, VerdictKind, VerdictReason, check
from epistrel.core.viewpoint import (
    is_omniscient,
    resolve_viewpoint,
    try_resolve,
)
from epistrel.core.visibility import Visibility
from epistrel.core.world_clock import schedule_statements
from epistrel.core.world_clock import skips as skip_rules
from epistrel.core.world_clock import timing as timing_rules
from epistrel.core.world_clock import verify as clock_verify
from epistrel.core.world_clock.service import turn_clock_of
from epistrel.core.world_clock.timing import SEQUENTIAL as SEQUENTIAL_MODE
from epistrel.core.world_clock.timing import SIMULTANEOUS as SIMULTANEOUS_MODE
from epistrel.core.world_clock.timing import TurnTiming, restamp
from epistrel.observability import stages, tracing
from epistrel.observability.logging import get_logger
from epistrel.observability.metrics import (
    CHARACTERS_MODELED,
    count_auto_points_dropped,
    count_degradation,
    count_perception_repair,
    count_repair,
    count_repair_render,
)
from epistrel.orchestrator import directives as author_directives
from epistrel.orchestrator.budget import (
    EXTRACTION,
    FOLLOW_UP,
    INPUT_ACTS,
    NARRATOR_RENDER,
    OUTCOME,
    SALIENCE,
    SPECULATION,
    STOP,
    TurnBudget,
    counted_embedder,
)
from epistrel.orchestrator.commit import resolution, salience, salience_shadow
from epistrel.orchestrator.compose import compose as composing
from epistrel.orchestrator.epistemic import adjudicate, speech
from epistrel.orchestrator.images import auto as auto_images
from epistrel.orchestrator.lite import pipeline as lite
from epistrel.orchestrator.lite.cast import ResolvedCast, refuse_benched, resolve_cast
from epistrel.orchestrator.lite.prompt import prompt_hash
from epistrel.orchestrator.lite.schemas import (
    BudgetReport,
    CorrectRequest,
    DegradationStep,
    FinishedMessage,
    RegenerateRequest,
    RegenerateResult,
    RespondRequest,
    RespondResult,
    TurnWarning,
    body_of,
)
from epistrel.orchestrator.models.access import ModelAccessLayer
from epistrel.orchestrator.models.adapter import ModelParams
from epistrel.orchestrator.models.config import Route, routes_of
from epistrel.orchestrator.models.errors import ModelError, ModelUnavailable
from epistrel.orchestrator.models.facts import runtime_facts
from epistrel.orchestrator.models.metrics import (
    CallLog,
    count_stream,
    model_seconds_since,
    recording,
)
from epistrel.orchestrator.models.metrics import calls_so_far as model_calls_so_far
from epistrel.orchestrator.models.registry import (
    RESOLUTION_STEERING_MAX,
    GenerationInputs,
    SceneContext,
)
from epistrel.orchestrator.models.registry import PlayerInput as PromptPlayer
from epistrel.orchestrator.policies.check import refuse_withheld
from epistrel.orchestrator.policies.implication import Implicator, draft_context, threshold_of
from epistrel.orchestrator.policies.output_gate import (
    CALL_BUDGET,
    OUTPUT_POLICY,
    STRUCTURE_CAUSE,
    Draft,
    FallbackLines,
    FallbackSource,
    Gated,
    Rejected,
    deterministic_check,
    gate_output,
    output_policies,
    raised_temperature,
    regeneration_cost,
    rejected_event,
)
from epistrel.orchestrator.policies.rebase import output_passes, output_recheck
from epistrel.orchestrator.policies.store import guard_context
from epistrel.orchestrator.providers import external_facts, unavailability
from epistrel.orchestrator.providers.in_process import InProcessRegistry
from epistrel.orchestrator.providers.pinned import PinnedReads
from epistrel.orchestrator.repair import ladder as repair_ladder
from epistrel.orchestrator.repair.ladder import NARRATOR_RENDER as NARRATOR_REPAIR
from epistrel.orchestrator.repair.ladder import (
    REPAIR,
    REPAIR_DROPPED,
    Recheck,
    RepairLadder,
    RepairResult,
    drop_plan,
)
from epistrel.orchestrator.repair.ladder import SAFE_FALLBACK as REPAIR_FALLBACK
from epistrel.orchestrator.structured import (
    clocking,
    multi,
    planner,
    progressive,
    speculation,
    stopping,
    turn_edges,
)
from epistrel.orchestrator.structured import copies as copy_check
from epistrel.orchestrator.structured import effects as state_effects
from epistrel.orchestrator.structured import player_authority as authority_rules
from epistrel.orchestrator.structured import prompt as prompts
from epistrel.orchestrator.structured import rebase as structured_rebase
from epistrel.orchestrator.structured import reconcile as reconcile_rules
from epistrel.orchestrator.structured import roles as roles_rt
from epistrel.orchestrator.structured import schedules as schedule_commit
from epistrel.orchestrator.structured import simultaneous as simultaneous_rules
from epistrel.orchestrator.structured import staged as staged_turns
from epistrel.orchestrator.structured import steps as render_steps
from epistrel.orchestrator.structured import time_estimation as skipping
from epistrel.orchestrator.structured.eval_hooks import StageClock, eval_hooks
from epistrel.orchestrator.structured.render import (
    AGE_UNREPAIRED,
    CLOCK_EFFECT_DROPPED,
    FOREIGN_BEAT_DROPPED,
    INVALID_STRUCTURE,
    LATENT_HOLDER_REPAIRED,
    NARRATOR_KIND_DROPPED,
    RENDER_INVALID_STRUCTURE,
    RENDER_UNAFFORDED,
    SALIENCE_INSTRUCTION,
    STRUCTURED,
    BeatDecl,
    IntroductionDecl,
    PropositionSketch,
    RenderedBeats,
    SalientBeatDecl,
    StepDecl,
    advances_of,
    declared_of,
    failure_record,
    hold_length,
    length_chars,
    length_line,
    opener_for,
    render_beats,
    render_beats_stream,
    render_params,
    render_schema,
    repair_ages,
    reschedules_of,
    stream_beat,
)
from epistrel.orchestrator.structured.render import (
    NARRATOR as NARRATOR_VARIANT,
)
from epistrel.orchestrator.verify import extraction, yields
from epistrel.orchestrator.verify import licensed as licensed_claims
from epistrel.orchestrator.verify.extraction import (
    CheckedClaim,
    ClaimDetector,
    DetectionConfig,
    DetectionOutcome,
)
from epistrel.orchestrator.verify.verifier import (
    ANCHORING,
    ENTAILMENT_BUDGET,
    ClaimSource,
    TimeFrame,
    Verifier,
    VerifyResult,
    story_verifier,
)
from epistrel.testing import crash

log = get_logger(__name__)

PIPELINE = "pipeline"
REPAIR_MODULE = "repair"
STRUCTURED_LEVEL = "structured"
QUERY_BEATS = 3
"""The retrieval query: the player's input and the rendering character's last beats."""
SCENE_CHANGED = "scene_changed"
UNADDRESSED = "unaddressed"
OPEN_REFERENCE = "open_reference"
CONTRADICTED_LATENT = "latent_contradicted"
INTRODUCTION_DENIED = "introduction_denied"
SAY, DO, LATENT, NARRATION, THINK = "say", "do", "latent", "narration", "think"
_COMBINED = ProfileSettings()
"""The schema's defaults (``multi_character = combined``): the cast check without a profile."""


def is_structured(configuration: StoryProfile) -> bool:
    """Whether the story's effective configuration runs the structured pipeline (#129)."""
    return level_at_least(configuration.settings, PIPELINE, STRUCTURED_LEVEL)


# -- the cast -----------------------------------------------------------------------------------


def resolve_structured_cast(
    story: StoryCast,
    request: RespondRequest,
    settings: ProfileSettings | None = None,
    story_id: str = "",
) -> ResolvedCast:
    """The actor and the characters rendered: the request's (#174: several only under
    ``per_character`` renders in ``sequential`` mode, ``multi.check``; under ``combined`` two or
    more named are 422 ``validation_error``, ``one_render_character``), or one, the first
    non-player, non-``minor`` character after the actor by ``ordinal`` (#163; else the first
    non-player one, else the first other one, else the actor). ``settings``: the story's
    effective profile settings (``None``: one primary, as M4). #180: under ``player_authority =
    own_character`` a character the input asks something of renders (``player_authority``'s
    ``requested_renders``): after the named primaries under ``per_character`` renders, else as
    the default render character. #1110: under ``per_character`` renders the story's
    ``primary_selection`` and ``max_primaries`` then choose which of those render
    (``multi.select_primaries``; the rest react)."""
    resolved, keep = _requested_cast(story, request, settings, story_id)
    if settings is None or not multi.per_character(settings):
        return resolved
    chosen = multi.select_primaries(
        resolved.render,
        cast=story.cast,
        say=request.player_input.say_text,
        do=request.player_input.do_text,
        actor_id=resolved.actor.id,
        selection=multi.primary_selection_of(story.settings),
        cap=multi.max_primaries_of(story.settings),
        keep=keep,
    )
    if chosen is None:
        return resolved
    return replace(
        resolved,
        render=chosen.selected,
        selected=tuple(c.id for c in chosen.selected),
        demoted=chosen.demoted,
    )


def _requested_cast(
    story: StoryCast,
    request: RespondRequest,
    settings: ProfileSettings | None,
    story_id: str,
) -> tuple[ResolvedCast, frozenset[str]]:
    """``resolve_structured_cast``'s requested characters, and those #1110's selection never
    demotes: a request's ``primary`` override (#176) and a character the input asks something
    of (#180, whose render resolves the request)."""
    resolved = resolve_cast(story, request)
    if settings is None or not multi.per_character(settings):
        # #176: a stored role is inert here; a request's role override is refused.
        lite.refuse_role_overrides(request)
        promoted: tuple[str, ...] = ()
    else:
        named = [c.id for c in resolved.render] if request.render_character_ids else []
        promoted = roles_rt.promoted(story.cast, request, named, resolved.actor.id)
    if promoted:
        # #176: a ``primary`` override names the character, after the named ones.
        by_id = story.by_id()
        extra = tuple(by_id[c] for c in promoted if c in by_id)
        render = (*resolved.render, *extra) if request.render_character_ids else extra
        resolved = ResolvedCast(actor=resolved.actor, render=render)
        multi.check(settings or _COMBINED, story_id, story.settings, request, resolved.render)
        return resolved, frozenset(promoted)
    # #180 (FR-RESP-11): the characters an ``own_character`` input asks something of.
    asked = authority_rules.requested_renders(
        story.cast,
        request.player_input.say_text,
        request.player_input.do_text,
        story=story.settings,
        actor_id=resolved.actor.id,
        rendering=[c.id for c in resolved.render] if request.render_character_ids else [],
    )
    keep = frozenset(c.id for c in asked)
    per_character = settings is not None and multi.per_character(settings)
    if request.render_character_ids is not None:
        if settings is None:
            multi.check(_COMBINED, story_id, story.settings, request, resolved.render)
        else:
            multi.check(settings, story_id, story.settings, request, resolved.render)
        if asked and per_character and multi.mode_of(story.settings, request) == multi.SEQUENTIAL:
            # Appended after the named primaries, in mention order.
            resolved = ResolvedCast(actor=resolved.actor, render=(*resolved.render, *asked))
        return resolved, keep
    if not per_character:
        multi.refuse_override(story_id, request)
    if asked:
        # The requested characters render (one under ``combined``).
        return ResolvedCast(
            actor=resolved.actor, render=tuple(asked) if per_character else (asked[0],)
        ), keep
    others = [c for c in story.cast if c.id != resolved.actor.id]
    # #163: a minor (lazily modeled) character is never the default render character.
    chosen = next(
        (c for c in others if not c.is_player and not c.minor),
        next((c for c in others if not c.is_player), others[0] if others else resolved.actor),
    )
    return ResolvedCast(actor=resolved.actor, render=(chosen,)), keep


def _skip_key(candidate: skipping.Candidate) -> tuple[Any, ...]:
    """#638: one skip as the turn decided it: its beat and, declared, its reason and minutes;
    undeclared, the sentence that narrates it."""
    if candidate.declared:
        return (candidate.beat, True, candidate.reason, candidate.minutes)
    return (candidate.beat, False, candidate.text)


def _planned_cast(cast_: ResolvedCast, plan: planner.TurnPlan) -> ResolvedCast:
    """The cast the plan renders (#174: the primaries the budget deferred left out)."""
    if len(cast_.render) <= plan.primaries:
        return cast_
    return replace(cast_, render=cast_.render[: plan.primaries])


# -- respond ------------------------------------------------------------------------------------


async def respond(
    db: AsyncEngine,
    models: ModelAccessLayer,
    ctx: RequestContext,
    story_id: str,
    request: RespondRequest,
    *,
    principal: str,
    gate: lite.Gate,
    queue_turn: lite.QueueTurn,
    lexical: LexicalSearch | None = None,
    providers: InProcessRegistry | None = None,
    respond_async: bool = False,
) -> RespondResult:
    """Play one structured turn; see the module docstring (the prechecks are Lite's). #621:
    the whole turn reads each predicate registry once (``registry.turn_cache``).
    ``respond_async`` (#1115, ``Prefer: respond-async``): a progressive story's turn is handed
    to the story's turn queue even when the story is idle, so the request answers 202 at once
    and the turn is delivered through ``GET /operations/{id}/stream``."""
    with registry_turn_cache(), turn_memo.scope(), deferring_touches():
        try:
            return await _respond(
                db,
                models,
                ctx,
                story_id,
                request,
                principal=principal,
                gate=gate,
                queue_turn=queue_turn,
                lexical=lexical,
                providers=providers,
                respond_async=respond_async,
            )
        finally:
            # #618: the retrieved memories' ``last_accessed_at``, once, off the hot path.
            await flush_touches(db)


async def _respond(
    db: AsyncEngine,
    models: ModelAccessLayer,
    ctx: RequestContext,
    story_id: str,
    request: RespondRequest,
    *,
    principal: str,
    gate: lite.Gate,
    queue_turn: lite.QueueTurn,
    lexical: LexicalSearch | None = None,
    providers: InProcessRegistry | None = None,
    respond_async: bool = False,
) -> RespondResult:
    started = ctx.received_at if ctx.received_at is not None else time.monotonic()
    # #831 (FR-MULTI-13): a benched character named is 409; the rest never see one.
    story = refuse_benched(await read_story_cast(db, story_id), request)
    concurrency = await turn_gate.read_concurrency(db, story_id)
    resolved_cast = resolve_structured_cast(
        story, request, lite._captured(concurrency).settings, story_id
    )
    if story.status == StoryStatus.ARCHIVED.value:
        raise StoryArchived(
            f"story {story_id} is archived; unarchive it to change it", {"story_id": story_id}
        )
    await pause.refuse(db, story_id, story.status)
    resolution = partial(
        resolve_viewpoint,
        ctx.viewpoint,
        actor_character_id=resolved_cast.actor.id,
        story_default=story.settings.default_output_viewpoint,
        cast_ids=story.ids,
    )
    call = idempotency.current_call()
    if call is not None:
        await call.claim(
            {
                "story_id": story_id,
                "body": body_of(request, "output_viewpoint")
                | {"render_character_ids": resolved_cast.render_ids},
                "actor_character_id": resolved_cast.actor.id,
                "viewpoint": try_resolve(resolution),
                "expected_revision": ctx.expected_revision,
            },
            sent={
                "story_id": story_id,
                "body": body_of(request),
                "viewpoint": ctx.viewpoint,
                "expected_revision": ctx.expected_revision,
            },
        )
    await check_expected_revision(db, story_id, ctx.expected_revision)
    viewpoint = resolution()
    with lite._routed(concurrency):
        estimated = await planner.timing_of(models)
    plan, budget = await planner.plan_structured(
        db,
        story_id,
        resolved_cast,
        request,
        lite._captured(concurrency),
        story_max_calls=concurrency.max_model_calls_per_turn,
        turn_deadline=concurrency.turn_deadline,
        override=request.budget,
        started=started,
        director=multi.order_of(story.settings, request) == multi.DIRECTOR,
        stored=roles_rt.stored_of(story.cast, story.settings),
        timing=estimated,
        refuse_deadline=True,
    )
    resolved_cast = _planned_cast(resolved_cast, plan)
    timing = lite.TurnTiming(front=started)
    with recording() as calls, lite.reporting_costs(calls, budget), lite._routed(concurrency):
        gating = time.perf_counter()
        await gate(
            budget,
            joined_input(request.player_input.say_text, request.player_input.do_text),
            resolved_cast.actor.id,
            resolved_cast.render_ids,
        )
        timing.policy_check_s += time.perf_counter() - gating
        budget.release_to(planner.held_after_input(plan, budget))
        op = Operation(
            db,
            story_id=story_id,
            kind=OperationKind.TURN,
            principal=principal,
            idempotency_key=ctx.idempotency_key,
            viewpoint=viewpoint,
        )
        held = await turn_gate.acquire(db, story_id, op.operation_id, lease_s=concurrency.lease_s)
        queued = {
            "body": body_of(request),
            "turn_budget": {"max_calls": budget.max_calls, "deadline_s": budget.deadline_s},
        }
        if held is not None:
            if concurrency.mode == "reject":
                raise held.busy(story_id)
            return await queue_turn(op.operation_id, queued, viewpoint, concurrency)
        op.holds_turn_slot = True
        try:
            if respond_async and progressive.delivery_of(story.settings) == progressive.PROGRESSIVE:
                # #1115 (ADR-242): ``Prefer: respond-async`` on a progressive story answers 202
                # at once: the turn is queued while its slot is still held (a newcomer meanwhile
                # finds the story busy, as it would once the turn runs), the slot then goes back
                # (``finally``) and the story's drainer plays it as any queued turn.
                return await queue_turn(op.operation_id, queued, viewpoint, concurrency)
            async with turn_gate.renewing(db, story_id, op.operation_id, concurrency.lease_s):
                return await play(
                    db,
                    models,
                    story_id,
                    request,
                    resolved_cast,
                    viewpoint,
                    op,
                    budget,
                    calls,
                    story=story,
                    configuration=lite._captured(concurrency),
                    timing=timing,
                    lexical=lexical,
                    providers=providers,
                    plan=plan,
                )
        finally:
            if op.status is None:  # took the slot but never began
                await turn_gate.release_now(db, story_id, op.operation_id)


async def run_queued(
    db: AsyncEngine,
    models: ModelAccessLayer,
    ctx: RequestContext,
    story_id: str,
    request: RespondRequest,
    *,
    operation_id: str,
    principal: str,
    concurrency: Concurrency,
    planned: dict[str, Any] | None = None,
    lexical: LexicalSearch | None = None,
    providers: InProcessRegistry | None = None,
) -> RespondResult:
    """Play a queued structured turn (#63's drainer took the slot for it); see Lite's."""
    story = refuse_benched(await read_story_cast(db, story_id), request)
    resolved_cast = resolve_structured_cast(
        story, request, lite._captured(concurrency).settings, story_id
    )
    await pause.refuse(db, story_id, story.status)
    viewpoint = ctx.viewpoint
    if viewpoint is None:  # pragma: no cover - always resolved at enqueue
        raise RuntimeError(f"queued turn {operation_id} has no viewpoint")
    op = Operation(
        db,
        story_id=story_id,
        kind=OperationKind.TURN,
        principal=principal,
        idempotency_key=ctx.idempotency_key,
        viewpoint=viewpoint,
        operation_id=operation_id,
        queued=True,
    )
    op.holds_turn_slot = True
    planned = planned or {}
    front = time.monotonic()
    timing = lite.TurnTiming(front=front, queued_ms=await lite.queued_ms(db, operation_id))
    with lite._routed(concurrency):
        estimated = await planner.timing_of(models)
    plan, budget = await planner.plan_structured(
        db,
        story_id,
        resolved_cast,
        request,
        lite._captured(concurrency),
        story_max_calls=planned.get("max_calls", concurrency.max_model_calls_per_turn),
        turn_deadline=planned.get("deadline_s") or concurrency.turn_deadline,
        started=front,
        director=multi.order_of(story.settings, request) == multi.DIRECTOR,
        stored=roles_rt.stored_of(story.cast, story.settings),
        timing=estimated,
    )
    resolved_cast = _planned_cast(resolved_cast, plan)
    budget.release_to(planner.held_after_input(plan, budget))
    with recording() as calls, lite.reporting_costs(calls, budget), lite._routed(concurrency):
        return await play(
            db,
            models,
            story_id,
            request,
            resolved_cast,
            viewpoint,
            op,
            budget,
            calls,
            story=story,
            configuration=lite._captured(concurrency),
            timing=timing,
            lexical=lexical,
            providers=providers,
            plan=plan,
        )


async def regenerate(
    db: AsyncEngine,
    models: ModelAccessLayer,
    ctx: RequestContext,
    story_id: str,
    request: RegenerateRequest,
    *,
    principal: str,
    gate: lite.Gate,
    lexical: LexicalSearch | None = None,
    providers: InProcessRegistry | None = None,
    correction: CorrectRequest | None = None,
) -> RegenerateResult:
    """Regenerate a structured story's head turn (FR-COMMIT-8, FR-STORE-12; #66, #154): the
    recorded input played again as a new variant, reading the story as it stood before the turn
    (``core.membership.excluding``); the commit retires the old variant to ``dormant``, and
    ``core.commit.boundary`` reverts what it committed (its facts ``revised``, the thunks it
    resolved open again) in the same transaction. The prechecks are Lite's
    (``lite.regenerate``). ``correction`` (#598, FR-RESP-14): the regenerate a ``correct``
    runs, with its replacement input (``core.turns.read_correctable``'s refusals)."""
    started = ctx.received_at if ctx.received_at is not None else time.monotonic()
    story = await read_story_cast(db, story_id)
    if story.status == StoryStatus.ARCHIVED.value:
        raise StoryArchived(
            f"story {story_id} is archived; unarchive it to change it", {"story_id": story_id}
        )
    await pause.refuse(db, story_id, story.status)
    if correction is not None:
        recorded = await read_correctable(db, story_id, correction.turn)
    else:
        recorded = await read_regenerable(db, story_id, request.turn)
    # #831: the cast as the turn saw it (benched before it out; its render ids kept).
    story = await cast_at_turn(db, story, story_id, recorded.turn)
    replay = lite._replayed_request(
        recorded, request, None if correction is None else correction.player_input
    )
    concurrency = await turn_gate.read_concurrency(db, story_id)
    resolved_cast = resolve_structured_cast(
        story, replay, lite._captured(concurrency).settings, story_id
    )
    await check_expected_revision(db, story_id, ctx.expected_revision)
    viewpoint = resolve_viewpoint(
        ctx.viewpoint or recorded.viewpoint,
        actor_character_id=resolved_cast.actor.id,
        story_default=story.settings.default_output_viewpoint,
        cast_ids=story.ids,
    )
    with lite._routed(concurrency):
        estimated = await planner.timing_of(models)
    plan, budget = await planner.plan_structured(
        db,
        story_id,
        resolved_cast,
        replay,
        lite._captured(concurrency),
        story_max_calls=concurrency.max_model_calls_per_turn,
        turn_deadline=concurrency.turn_deadline,
        override=request.budget,
        started=started,
        director=multi.order_of(story.settings, replay) == multi.DIRECTOR,
        stored=roles_rt.stored_of(story.cast, story.settings),
        timing=estimated,
    )
    resolved_cast = _planned_cast(resolved_cast, plan)
    timing = lite.TurnTiming(front=started)
    with recording() as calls, lite.reporting_costs(calls, budget), lite._routed(concurrency):
        gating = time.perf_counter()
        await gate(
            budget,
            joined_input(replay.player_input.say_text, replay.player_input.do_text),
            resolved_cast.actor.id,
            resolved_cast.render_ids,
        )
        timing.policy_check_s += time.perf_counter() - gating
        budget.release_to(planner.held_after_input(plan, budget))
        op = Operation(
            db,
            story_id=story_id,
            kind=OperationKind.TURN,
            principal=principal,
            turn=recorded.turn,
            idempotency_key=ctx.idempotency_key,
            viewpoint=viewpoint,
        )
        held = await turn_gate.acquire(db, story_id, op.operation_id, lease_s=concurrency.lease_s)
        if held is not None:
            raise held.busy(story_id)
        op.holds_turn_slot = True
        try:
            async with turn_gate.renewing(db, story_id, op.operation_id, concurrency.lease_s):
                played = await play(
                    db,
                    models,
                    story_id,
                    replay,
                    resolved_cast,
                    viewpoint,
                    op,
                    budget,
                    calls,
                    story=story,
                    configuration=lite._captured(concurrency),
                    timing=timing,
                    lexical=lexical,
                    providers=providers,
                    regenerating=recorded,
                    plan=plan,
                    corrected_from=None if correction is None else recorded.operation_id,
                )
        finally:
            if op.status is None:  # took the slot but never began
                await turn_gate.release_now(db, story_id, op.operation_id)
    assert isinstance(played, RegenerateResult)  # noqa: S101 - play built it for a regenerate
    return played


# -- what the turn reads -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TurnRead:
    """What ``begin`` read in the turn's snapshot."""

    inputs: TurnInputs
    resolved: ResolvedGeneration
    turn: int
    character: CastEntry
    actor: CastEntry
    names: Mapping[str, str]
    player_id: str | None
    narrator_memory: tuple[str, ...]
    last_beats: tuple[str, ...]
    scene: str
    present: tuple[str, ...]
    director: str
    triggers: tuple[str, ...]
    allow_new_arrivals: bool
    present_ids: tuple[str, ...] = ()
    """The entities authoritatively present (#170: the character's ``## Scene`` card)."""
    present_benched: tuple[str, ...] = ()
    """#832 (FR-MULTI-14): the names of the present entities whose characters are benched
    ``present`` (sorted): in the scene line, never rendered; the narrator's and each primary's
    "Present but not taking part" line."""
    present_benched_ids: tuple[str, ...] = ()
    """#832: their character ids, in the same order (``turn_report.bench.present``)."""
    location_name: str | None = None
    deferred: bool = False
    """#154 (FR-COMMIT-11): an open thunk an earlier turn introduced is in the context, so the
    renders carry the deferral bias (``prompts.RESOLUTION_STEERING``)."""
    flagged: bool = False
    """#165 (FR-COMMIT-11): the previous turn's resolution raised a could-have-known soft flag,
    so this turn's renders (only) carry ``prompts.KNOWLEDGE_STEERING``."""
    characters: tuple[CastEntry, ...] = ()
    """#174: every primary in request order (``character`` is the one rendering: the first, or
    the current one inside a sequential turn's loop)."""
    scene_doings: tuple[str, ...] = ()
    """#199 (FR-CLOCK-8): the ``do`` beats of the working-memory window (the player's inputs'
    included), oldest first: what the scene established as under way."""
    steers: tuple[tuple[str, str], ...] = ()
    """#226 (FR-DIRECT-2): the author's queued ephemeral directives ``(id, text)``, oldest
    first: every render of this turn carries them, and its commit consumes them."""
    output_viewpoint: str = OMNISCIENT
    """#623 (owner decision): the viewpoint the turn is delivered to; a narrated hidden State's
    value is verified at it, so one the viewpoint holds no belief about is repaired, not
    supported (hidden canon a perceived narration states stays #566's reveal)."""
    placed: bool = False
    """#1019: whether any character of the story has a placement (a placement row or a
    ``present_at`` fact); with none, the whole cast is present."""
    present_character_ids: tuple[str, ...] = ()
    """#1019 (FR-MULTI-9): the turn's present set, sorted: the characters at the turn actor's
    place as the turn starts (``core.epistemic.scene.present_at_turn``), fixed for the turn.
    Roles, ``multi.not_present`` and the response read it; ``present``/``present_ids`` (the
    scene line and ``## Scene``) keep the player's scene."""
    name_words: frozenset[str] = frozenset()
    """#1019: the words of the whole cast's names and aliases (the ladder's ``name_only``)."""
    input_lines: tuple[str, ...] = ()
    """#1060: the turn's own ``player_input`` ``say`` and ``do`` (the actor's): a claim of the
    actor's rendered beat restating them is not repaired for want of support
    (``orchestrator.verify.licensed.echoes``); a repair's re-check reads them here too."""
    directive_support: DirectiveSupport = DEFAULT_DIRECTIVE_SUPPORT
    """#1060: the story's ``directive_support`` as the turn starts: what ``steers`` license in
    verification (``orchestrator.verify.licensed.directed``)."""


async def _deferred(conn: AsyncConnection, story_id: str, turn: int) -> bool:
    """Whether the story has an open thunk introduced before ``turn``."""
    t = thunks.alias("t")
    found = await conn.scalar(
        select(t.c.id)
        .where(
            t.c.story_id == story_id,
            lifecycle.open_clause(t),
            t.c.narrative_turn.is_not(None),
            t.c.narrative_turn < turn,
        )
        .limit(1)
    )
    return found is not None


async def _flagged(conn: AsyncConnection, story_id: str, turn: int) -> bool:
    """Whether the active turn before ``turn`` reported a could-have-known soft flag (#165)."""
    o = operations.alias("flagged_turn")
    flags = o.c.turn_report["commit"]["could_have_known_flags"]
    found = await conn.scalar(
        select(flags)
        .where(
            o.c.story_id == story_id,
            o.c.narrative_turn == turn - 1,
            active_operation(o),
            flags.is_not(None),
        )
        .limit(1)
    )
    return bool(found)


async def _unsettled_before(conn: AsyncConnection, story_id: str, turn: int) -> bool:
    """#1114: whether the active turn before ``turn`` is a progressive turn that ended
    ``settlement_incomplete`` (a ``failed`` settlement entry)."""
    o = operations.alias("unsettled_turn")
    found = await conn.scalar(
        select(o.c.operation_id)
        .where(
            o.c.story_id == story_id,
            o.c.narrative_turn == turn - 1,
            active_operation(o),
            o.c.stage_log.contains([{"stage": staged_turns.SETTLEMENT, "status": "failed"}]),
        )
        .limit(1)
    )
    return found is not None


STEERS_CUT = "steers_cut"
"""#1122 degradation: the queued steers did not fit a render's steering line together, so the
oldest were kept whole and the rest cut at a word boundary or dropped
(``directives.fit_steers``)."""


def _fixed_steering(read: TurnRead, *, establish_time: bool = False) -> tuple[str, str, str]:
    """The steering line's fixed parts: the deferral bias (#154) or a directed regeneration's
    "Author decision" (#241), the knowledge steer (#165) and, for the narrator after a
    ``possibly_due`` pause (#197, ``establish_time``), ``prompts.TIME_STEERING``."""
    from epistrel.orchestrator.commit import directed

    decision = directed.DECISION.get()
    return (
        decision if decision else (prompts.RESOLUTION_STEERING if read.deferred else ""),
        prompts.KNOWLEDGE_STEERING if read.flagged else "",
        prompts.TIME_STEERING if establish_time else "",
    )


def _fitted_steers(
    read: TurnRead, *, narrator: bool = False, establish_time: bool = False
) -> tuple[list[tuple[str, str]], bool]:
    """#1122: the queued steers that fit the render's steering line beside its fixed parts, and
    whether any was cut (``directives.fit_steers``)."""
    fixed = _fixed_steering(read, establish_time=establish_time)
    room = author_directives.steer_room(fixed, narrator=narrator)
    return author_directives.fit_steers(read.steers, room)


def _steering(read: TurnRead, *, narrator: bool = False, establish_time: bool = False) -> str:
    """The renders' ``resolution_steering`` line(s): the deferral bias (#154) and the knowledge
    steer after a could-have-known flag (#165). #241: a directed regeneration's "Author
    decision" replaces the deferral bias (FR-COMMIT-12: author authority overrides the
    insignificance presumption). #1059: the narrator's (``narrator``) frames the author direction
    for it (``directives.NARRATOR_STEERING``). #197: the narrator's ends with
    ``prompts.TIME_STEERING`` while an event is paused ``possibly_due`` (``establish_time``).
    #1122: the steers are cut to fit ``RESOLUTION_STEERING_MAX`` (``_fitted_steers``), and a
    line still too long (a directed decision longer than the room) is cut at a word boundary,
    so the render's inputs always validate."""
    head, knowledge, time_steer = _fixed_steering(read, establish_time=establish_time)
    steers, _ = _fitted_steers(read, narrator=narrator, establish_time=establish_time)
    lines = [
        head,
        knowledge,
        author_directives.steering_line(steers, narrator=narrator),
        time_steer,
    ]
    joined = " ".join(x for x in lines if x)
    return author_directives.cut_at_word(joined, RESOLUTION_STEERING_MAX)


def _steers_cut(read: TurnRead, *, establish_time: bool) -> bool:
    """#1122: whether any render of the turn (a character's, or the narrator's with its longer
    fixed parts) had its queued steers cut."""
    return (
        _fitted_steers(read)[1]
        or _fitted_steers(read, narrator=True, establish_time=establish_time)[1]
    )


def _scene_last_beats(beats: Sequence[Any], character_id: str) -> tuple[str, ...]:
    """The scene context's last beats (detection's: the extraction backstop's, salience's): the
    rendering character's last observable beats, never a ``think`` or a ``latent`` of an
    earlier turn (#629, FR-MODEL-13: a model sees a thought only in its own render)."""
    return tuple(
        b.text
        for b in beats
        if b.character_id == character_id and b.kind not in ("think", "latent")
    )[-QUERY_BEATS:]


def _establish_time(schedule: stopping.Schedule | None) -> bool:
    """#197: whether the narrator is steered to establish the time (an event is paused
    ``possibly_due`` for the anchor as it stands, ``Schedule.establish_time``)."""
    return schedule is not None and schedule.establish_time


async def _aliases(conn: AsyncConnection, story_id: str, ids: Sequence[str]) -> list[str]:
    """The names and aliases of the cast members ``ids`` (their entities', #139)."""
    found = await conn.execute(
        select(entity_aliases.c.alias)
        .join(entities, entities.c.id == entity_aliases.c.entity_id)
        .where(entities.c.story_id == story_id, entities.c.id.in_(list(ids)))
    )
    return [str(r.alias) for r in found]


async def _name_words(conn: AsyncConnection, story_id: str) -> frozenset[str]:
    """#1019: the case-folded words of every cast member's name and its entity's aliases (the
    player's included), read once per turn (not keyed: no generation reads them)."""
    names = [
        str(n)
        for n in await conn.scalars(
            select(characters.c.name).where(characters.c.story_id == story_id)
        )
    ]
    names += [
        str(a)
        for a in await conn.scalars(
            select(entity_aliases.c.alias)
            .join(entities, entities.c.id == entity_aliases.c.entity_id)
            .where(entities.c.story_id == story_id, entities.c.character_id.is_not(None))
        )
    ]
    return name_words(names)


def _addresses(text: str, names: Sequence[str]) -> bool:
    folded = f" {' '.join(text.casefold().split())} "
    return any(f" {n.casefold()} " in folded or f" {n.casefold()}," in folded for n in names)


def _present_benched(scene: Any) -> list[tuple[str, str]]:
    """#832 (FR-MULTI-14): the scene's characters benched ``present``, as (name, character id),
    sorted by name."""
    if scene is None:
        return []
    return sorted(
        (e.name, scene.benched_characters[e.entity_id])
        for e in scene.present
        if scene.bench.get(e.entity_id) == PRESENT
    )


async def _scene(lookup: KeyedLookup, story_id: str, as_of: int) -> tuple[str | None, Any]:
    if as_of < 0:
        return None, None
    try:
        scene = await lookup.scene(story_id, as_of=as_of, viewpoint=OMNISCIENT)
    except InvalidRequest:
        return None, None
    location = None if scene.location is None else scene.location.entity_id
    return location, scene


async def read_turn(
    conn: AsyncConnection,
    story_id: str,
    cast_: ResolvedCast,
    request: RespondRequest,
    *,
    configuration: StoryProfile,
    read_set: StructuredReadSet,
    story: StoryCast,
    regenerating: int | None = None,
) -> TurnRead:
    """The structured turn's inputs, read in its snapshot (see the module docstring); for a
    regenerate of turn ``regenerating`` (#154), what is positioned before it (its variant's own
    records are left out of every derived read by ``core.membership.excluding``)."""
    settings = configuration.settings
    inputs = await read_turn_inputs(
        conn, story_id, before_turn=regenerating, configuration=configuration
    )
    resolved = resolve_generation(inputs.generation, request.prompt_params)
    head = int(
        await conn.scalar(select(stories.c.next_turn_index).where(stories.c.id == story_id)) or 1
    )
    if regenerating is not None:
        head = regenerating
    turn = head
    current = {c.id: c for c in inputs.cast}
    character = current.get(cast_.render[0].id, cast_.render[0])
    actor = current.get(cast_.actor.id, cast_.actor)
    names = {c.id: c.name for c in inputs.cast}
    player = next((c.id for c in inputs.cast if c.is_player), None)
    n = settings.render.working_memory_beats
    # The orchestration context's shared view (detection's last beats); the character's own
    # prompt is #170's ``build_context``, viewpoint-filtered.
    mine = await records.working_memory(conn, story_id, character.id, None, n)
    everyone = await records.working_memory(conn, story_id, None, None, n)
    narrator_memory = tuple(
        prompts.working_line(b.kind, names.get(b.character_id or ""), b.text, own=False)
        for b in everyone
        if b.kind not in ("think", "latent")
    )
    last_beats = _scene_last_beats(mine, character.id)
    scene_doings = tuple(b.text for b in everyone if b.kind == "do")
    lookup = KeyedLookup(conn, read_set)
    location, scene = await _scene(lookup, story_id, head - 1)
    # #1019: the present set, anchored on the turn actor's place.
    placed, present_set = await scene_loader.present_at_turn(
        conn, story_id, actor.id, head, read_set=read_set
    )
    before, _ = await _scene(lookup, story_id, head - 2)
    # By name: the scene lists them by id, which is random across runs (#154, NFR-DETERM-1).
    present = tuple(sorted(e.name for e in scene.present)) if scene is not None else ()
    scene_text = ""
    if scene is not None and (scene.location is not None or present):
        where = scene.location.name if scene.location is not None else "an unnamed place"
        scene_text = f"Location: {where}." + (f" Present: {', '.join(present)}." if present else "")
    triggers: list[str] = []
    if location is not None and before is not None and location != before:
        triggers.append(SCENE_CHANGED)
    say, do = request.player_input.say_text, request.player_input.do_text
    others = [c.id for c in inputs.cast if c.id != actor.id]
    if not say and others:
        called = [names[i] for i in others] + await _aliases(conn, story_id, others)
        if not _addresses(do or "", called):
            triggers.append(UNADDRESSED)
    if lifecycle.commitment_enabled(settings) and await lifecycle.blockers(conn, story_id):
        triggers.append(OPEN_REFERENCE)
    director = [inputs.director_notes] if inputs.director_notes else []
    for item in await deferred_items(conn, story_id):
        if item.field_class.value == "director":
            value = item.payload.get("value")
            if isinstance(value, str) and value.strip():
                director.append(value.strip())
            elif isinstance(value, list):
                director.extend(str(v) for v in value if isinstance(v, str) and v.strip())
    kept = await author_directives.kept_author_facts(conn, story_id, turn)
    if kept:
        # #699: Lite lasting author facts an upgrade kept as text, the narrator's alone.
        director.append(kept)
    return TurnRead(
        inputs=inputs,
        resolved=resolved,
        turn=turn,
        character=character,
        actor=actor,
        names=names,
        player_id=player,
        narrator_memory=narrator_memory,
        last_beats=last_beats,
        scene_doings=scene_doings,
        scene=scene_text,
        present=present,
        director="\n\n".join(director),
        triggers=tuple(triggers),
        allow_new_arrivals=story.settings.allow_new_arrivals,
        present_ids=tuple(e.entity_id for e in scene.present) if scene is not None else (),
        present_benched=tuple(name for name, _ in _present_benched(scene)),
        present_benched_ids=tuple(cid for _, cid in _present_benched(scene)),
        location_name=None if scene is None or scene.location is None else str(scene.location.name),
        deferred=lifecycle.commitment_enabled(settings) and await _deferred(conn, story_id, turn),
        flagged=lifecycle.commitment_enabled(settings) and await _flagged(conn, story_id, turn),
        characters=tuple(current.get(c.id, c) for c in cast_.render),
        steers=tuple(await author_directives.queued_steers(conn, story_id)),
        placed=placed,
        present_character_ids=tuple(sorted(present_set)),
        name_words=await _name_words(conn, story_id),
        input_lines=tuple(t for t in (say, do) if t),
        directive_support=story.settings.directive_support,
    )


# -- rendering -----------------------------------------------------------------------------------


@dataclass(slots=True)
class Rendered:
    """One attempt's renders: the beats in turn order (numbered from 2; claims not yet
    checked), their declared sketches, the introductions, the retrievals and the counts."""

    beats: list[TurnBeat]
    sketches: dict[int, list[PropositionSketch]]
    introductions: list[Introduction]
    retrievals: list[RetrievalResult]
    attempts: int = 0
    structure_retries: int = 0
    age_repairs: int = 0
    denied_introductions: int = 0
    latent_holder_repairs: int = 0
    """#750: the renders' latents whose named holder was repaired to ``canon``."""
    clock_effects_dropped: int = 0
    """#996: the renders' world-clock changes dropped after their correction."""
    narrator_kinds_dropped: int = 0
    """#1059: the narrator's beats of a kind it may not return, dropped after their
    correction."""
    foreign_beats_dropped: int = 0
    """#1092: the character renders' beats attributed to someone else, dropped after their
    correction."""
    narrator: bool = False
    model: str | None = None
    prompt_hash: str | None = None
    finish_reason: str | None = None
    character_inputs: GenerationInputs | None = None
    """The rendering character's ``generation`` inputs (a repair's regeneration edits in place
    from them, #151)."""
    narrator_inputs: GenerationInputs | None = None
    """The narrator render's ``generation`` inputs, when the narrator rendered."""
    steps: list[StepDecl] = field(default_factory=list)
    """The rendering character's declared causal steps (#168, FR-TURN-12)."""
    steps_beat: int = 0
    """The character render's first beat: where its steps sit (``steps.position_of``)."""
    context: CharacterContext | None = None
    """The rendering character's context (#170): what its prompt knew, and the exposures it
    needed (resolved in the commit)."""
    contexts: list[CharacterContext] = field(default_factory=list)
    """#174: every primary's context, in render order (one, for a single primary)."""
    reactions: list[Any] = field(default_factory=list)
    """#176: the reactions the character render declared (``render.ReactionDecl``)."""


def _canon_lines(result: RetrievalResult, own: str | None) -> tuple[list[str], list[str]]:
    """The retrieved context's lines: everything else, and the canon (never the rendering
    character's own age, M4)."""
    hidden = {
        f.id
        for f in result.canon
        if own is not None and f.proposition.subject_id == own and f.proposition.predicate_id == AGE
    }
    retrieved: list[str] = []
    canon: list[str] = []
    for item in result.context.items:
        if item.kind == "canon":
            if item.item_id not in hidden:
                canon.append(item.text)
        else:
            retrieved.append(item.text)
    return retrieved, canon


def _beats_of(
    render: RenderedBeats,
    *,
    start: int,
    actor: str | None,
    narrator: bool,
) -> tuple[list[TurnBeat], dict[int, list[PropositionSketch]]]:
    beats: list[TurnBeat] = []
    sketches: dict[int, list[PropositionSketch]] = {}
    marked = auto_images.first_hints(render.hints())  # #265: the render's illustration points
    characters = tuple(render.declared_characters())  # #1108
    for offset, decl in enumerate(render.beats):
        number = start + offset
        scope = decl.visibility.scope if decl.visibility is not None else "objective"
        chars = tuple(decl.visibility.characters) if decl.visibility is not None else ()
        beats.append(
            TurnBeat(
                kind=decl.kind,
                beat=number,
                text=decl.text.strip(),
                character_id=None if decl.kind == NARRATION else actor,
                intent=(decl.intent or "unspecified") if decl.kind == SAY else "unspecified",
                visibility=visibility_of(scope, chars)
                if decl.kind == LATENT
                else visibility_of(""),
                visibility_declared=scope,
                narrator=narrator,
                qualifiers=_qualifiers_of(decl),
                cites=tuple(decl.cites) if decl.kind == THINK else (),
                step=decl.step or 0,
                hidden=None
                if decl.kind != LATENT or decl.hidden is None
                else tuple(decl.hidden.noticers),
                observed="fact"
                if decl.kind != LATENT or decl.hidden is None
                else decl.hidden.observed,
                effects=declared_of(decl.effects),
                advances=advances_of(decl.effects),
                reschedules=reschedules_of(decl.effects),
                flashback=decl.flashback,
                illustrate=marked.get(offset),
                declared_salient=_declared_salient(decl),
                declared_characters=characters,
            )
        )
        sketches[number] = [*decl.propositions, *_reschedule_sketches(decl, narrator=narrator)]
    unmapped = sum(1 for index in marked if index >= len(render.beats))
    if unmapped:
        count_auto_points_dropped("unmapped", unmapped)
    return beats, sketches


def _declared_report(checked: Checked) -> dict[str, Any]:
    """#1108: ``turn_report.commit.salience``'s declared-salience part (counts and offsets only):
    under ``declared``, the renders' declarations (``declared``); on a shadow sample, the spans
    the turn's salience took (``spans``) and ``shadow: pending`` (``core.commit.salience_shadow``
    writes the sample over it)."""
    if not checked.salience_counts and not checked.salience_shadow:
        return {}
    found: dict[str, Any] = {"declared": dict(checked.salience_counts)}
    if checked.salience_shadow:
        found["spans"] = [
            [beat.index, span[0], span[1]] for beat, _, span in checked.salient if span is not None
        ]
        found["shadow"] = salience_samples.PENDING
    return found


def _declared_salient(decl: BeatDecl) -> tuple[DeclaredSalient, ...]:
    """#1108: the spans a beat declared salient (none unless its render was asked to)."""
    if not isinstance(decl, SalientBeatDecl):
        return ()
    return tuple(
        DeclaredSalient(
            span=s.span,
            subject=s.proposition_sketch.subject,
            relation=s.proposition_sketch.relation,
            object=s.proposition_sketch.object,
            time=s.proposition_sketch.time,
        )
        for s in decl.salient
    )


def _reschedule_sketches(decl: BeatDecl, *, narrator: bool) -> list[PropositionSketch]:
    """#198 (FR-CLOCK-19): a character's declared ``reschedule`` is its statement that the
    event is now at the new time, when the beat declares no ``scheduled`` claim of its own: it
    is classified (with ``explicit_change``) like any schedule statement, so it reschedules the
    event only when the speaker may change it."""
    if narrator or decl.kind == NARRATION:
        return []
    named = {p.relation.strip().casefold() for p in decl.propositions}
    if "scheduled" in named:
        return []
    return [
        PropositionSketch(subject="I", relation="scheduled", object=r.event, time=r.planned)
        for r in reschedules_of(decl.effects)
    ]


def _qualifiers_of(decl: BeatDecl) -> perception.Qualifiers:
    """A rendered beat's perception qualifiers (#161), as declared (validated at routing)."""
    channel = decl.remote_channel
    return perception.Qualifiers(
        addressee=decl.addressee,
        manner=(decl.manner or "").strip() or None,
        whisper_to=tuple(decl.whisper_to),
        aside=decl.aside,
        eavesdrop_by=tuple(decl.eavesdrop_by),
        remote_channel=None
        if channel is None
        else perception.RemoteChannel(channel.channel_id, tuple(channel.participants)),
        language=decl.language,
        partial_text=(decl.partial_text or "").strip() or None,
        location=decl.location,
    )


def _clue(decl: IntroductionDecl, beats: Sequence[BeatDecl]) -> str:
    return decl.clue or next(
        (b.text for b in beats if decl.name.casefold() in b.text.casefold()), ""
    )


async def _introductions(
    models: ModelAccessLayer,
    read: TurnRead,
    renders: Sequence[tuple[RenderedBeats, list[TurnBeat]]],
    taken: Mapping[str, str],
    sections: prompts.RenderSections,
    *,
    params: ModelParams,
    budget: TurnBudget,
) -> tuple[list[Introduction], int, int]:
    """The turn's new characters: each ``introduces`` item whose name the cast does not have,
    while the story allows new arrivals; an age the render did not give comes from one batched
    age-repair call. Answers them, the repairs made and the introductions denied."""
    wanted: list[tuple[IntroductionDecl, TurnBeat, Sequence[BeatDecl]]] = []
    seen: set[str] = set()
    for render, beats in renders:
        for decl in render.introduces:
            key = decl.name.strip().casefold()
            if key in taken or key in seen:
                continue  # a mention of a character the story already has
            seen.add(key)
            where = next((b for b in beats if key in b.text.casefold()), beats[0])
            wanted.append((decl, where, render.beats))
    if not wanted:
        return [], 0, 0
    if not read.allow_new_arrivals:
        return [], 0, len(wanted)
    missing = {d.name.strip(): d.bounds() for d, _, _ in wanted if d.age is None}
    ages: dict[str, int] = {}
    if missing:
        # #156: the age repair displaces optional work, never a reserved call; at the exact
        # minimum an ageless introduction cannot be repaired (#150's 503).
        if budget.expired() or not budget.can_afford_unreserved(1):
            error = ModelUnavailable("generation", AGE_UNREPAIRED, attempts=0)
            error.details["structural_errors"] = ["budget_exhausted"]
            raise error
        budget.hold(1)
        clues = [(d.name.strip(), _clue(d, bs)) for d, _, bs in wanted if d.age is None]
        with budget.charging("age_repair"):
            ages = await repair_ages(
                models,
                prompts.age_inputs(sections, read.actor, clues),
                missing,
                params=params,
                budget=budget,
            )
    intros = [
        Introduction(
            name=d.name.strip(),
            age=d.age if d.age is not None else ages[d.name.strip().casefold()],
            source="declared" if d.age is not None else "repaired",
            beat=where.beat,
            definition=where.text,
        )
        for d, where, _ in wanted
    ]
    return intros, (1 if missing else 0), 0


# -- character modeling (#163) ------------------------------------------------------------------

MODELING = "modeling"
"""The budget kind of the modeling step's age repair (optional work: unfunded, the entities wait
for a later interaction, ``modeling_deferred``)."""


def _modeling_views(
    checked: Checked, read: TurnRead, *, say: str | None, do: str | None
) -> list[char_modeling.BeatView]:
    """The turn's beats as modeling reads them: the player's ``say``/``do`` (beat 1, read by
    name: its mentions are not split between the two texts) and every rendered observable beat
    with its resolved mentions."""
    views = [
        char_modeling.BeatView(kind, 1, text, read.actor.id)
        for kind, text in ((SAY, say), (DO, do))
        if text
    ]
    views += [
        char_modeling.BeatView(
            b.kind,
            b.beat,
            b.text,
            None if b.kind == NARRATION else b.character_id,
            tuple(checked.mentions.get(b.beat, ())),
        )
        for b in checked.beats
        if b.kind in (SAY, DO, NARRATION)
    ]
    return views


async def plan_modeling(
    db: AsyncEngine,
    models: ModelAccessLayer,
    story_id: str,
    read: TurnRead,
    checked: Checked,
    *,
    say: str | None,
    do: str | None,
    settings: ProfileSettings,
    budget: TurnBudget,
    sections: prompts.RenderSections,
) -> char_modeling.ModelingPlan | None:
    """The entities the turn models (FR-EPI-9; ``core.epistemic.modeling.candidates``), each
    with its true age from one batched age-repair call (the triggering beat's text and the
    descriptor as its clue): optional work, so an unaffordable or failed (implausible) repair
    leaves them unmodeled this turn (``modeling_deferred``). ``None`` without per-character
    partitions or while the story refuses new arrivals."""
    if not char_modeling.modeling_on(settings) or not read.allow_new_arrivals:
        return None
    async with db.connect() as conn:
        # #171: an entity canon holds to be a modeled character is that character.
        canon_ids = await identity_rules.identities_for(
            KeyedLookup(conn, StructuredReadSet()), story_id, identity_rules.CANON
        )
        known = await char_modeling.load_entities(
            conn,
            story_id,
            linked=identity_rules.linked_characters(
                canon_ids, [e for pair in canon_ids.pairs() for e in pair]
            ),
        )
    found = char_modeling.candidates(
        _modeling_views(checked, read, say=say, do=do),
        known,
        salient=checked.salient_characters,
    )
    plan = char_modeling.ModelingPlan()
    if not found:
        return plan
    held = budget.held
    if not budget.try_optional(MODELING, 1):
        plan.deferred = found
        checked.degradation.append((char_modeling.MODELING_DEFERRED, "budget"))
        return plan
    bounds = {c.name: (TRUE_AGE_MIN, TRUE_AGE_MAX) for c in found}
    try:
        with budget.charging("age_repair"):
            ages = await repair_ages(
                models,
                prompts.age_inputs(sections, read.actor, [(c.name, c.clue) for c in found]),
                bounds,
                params=ModelParams(temperature=0.0),
                budget=budget,
            )
    except ModelError:
        plan.deferred = found
        checked.degradation.append((char_modeling.MODELING_DEFERRED, "modeling"))
        return plan
    finally:
        budget.release_to(min(budget.held, held))
    for candidate in found:
        age = ages.get(candidate.name.casefold())
        if age is None:
            plan.deferred.append(candidate)
        else:
            plan.ready.append(char_modeling.ModelRequest(candidate, age))
    if plan.deferred:
        checked.degradation.append((char_modeling.MODELING_DEFERRED, "modeling"))
    return plan


# -- the same-turn overlay -----------------------------------------------------------------------


CONCLUSIVE = (VerdictKind.SUPPORTED, VerdictKind.CONTRADICTED)
CROSSABLE = frozenset({ScheduledStatus.PENDING, ScheduledStatus.POSSIBLY_DUE})
"""#636: the events an advance can still stop at (a stop's regeneration is reserved for them)."""


class StagedSource:
    """A ``ClaimSource`` over canon with the turn's earlier permitted claims laid over it (the
    same-turn overlay, #144's carried note): a claim canon leaves ``novel`` or ``uncertain`` is
    checked against the staged claims too, and a conclusive verdict there wins; one canon
    ``supported`` loses to a staged ``contradicted`` (#642: an earlier beat's change)."""

    def __init__(self, inner: ClaimSource) -> None:
        self.inner = inner
        self.staged: list[Record] = []
        self._clock: bool | None = None

    def stage(self, claim: Proposition, claim_id: str) -> None:
        self.staged.append(Record(claim, f"staged:{claim_id}"))

    async def registry(self) -> Registry:
        return await self.inner.registry()

    async def deterministic(self, claim: Proposition, **kwargs: Any) -> Any:
        found = await self.inner.deterministic(claim, **kwargs)
        if found is None or not self.staged:
            return found
        verdict, fetched = found
        if verdict.kind not in (VerdictKind.NOVEL, VerdictKind.UNCERTAIN, VerdictKind.SUPPORTED):
            return found
        if claim.predicate_id in CLOCK_CHECKS and await self._runs_clock():
            if verdict.kind is VerdictKind.SUPPORTED:
                return found
            # #627: a clock check is the clock's: decided against the anchor as the turn's
            # earlier anchoring statements narrow it, never as a functional fact over them.
            clocked = await self._clock_check(claim, **kwargs)
            if clocked is not None and clocked.kind in CONCLUSIVE:
                return clocked, fetched
            return found
        staged = check(
            claim,
            self.staged,
            registry=await self.inner.registry(),
            holder=kwargs.get("holder", verdict.holder),
            position=kwargs.get("position"),
            mover=kwargs.get("mover"),  # #518: a fluent change over the overlay too
        )
        if verdict.kind is VerdictKind.SUPPORTED:
            # #642: an earlier beat of the turn changed it (an exit, a pass-out): the staged
            # change is newer than the pre-turn canon that still holds during the turn.
            if staged.kind is VerdictKind.CONTRADICTED:
                return staged, [*fetched, *self.staged]
            return found
        if staged.kind in CONCLUSIVE:
            return staged, [*fetched, *self.staged]
        return found

    async def _runs_clock(self) -> bool:
        """Whether the story runs the world clock (read once per turn's overlay)."""
        if self._clock is None:
            conn = getattr(self.inner, "conn", None)
            story_id = getattr(self.inner, "story_id", None)
            self._clock = (
                conn is not None
                and story_id is not None
                and await clock_verify.checks_on(conn, story_id)
            )
        return self._clock

    async def _clock_check(self, claim: Proposition, **kwargs: Any) -> Verdict | None:
        """#627: a canon holder's clock check against the clock's anchor as the turn's earlier
        anchoring statements narrow it (``world_clock.verify.staged_anchor``); ``None`` for a
        belief holder's, or when nothing anchoring is staged."""
        holder = kwargs.get("holder")
        if holder is not None and holder.kind == "belief":
            return None
        anchoring = [r.proposition for r in self.staged if r.proposition.predicate_id in ANCHORING]
        if not anchoring:
            return None
        position = kwargs.get("position")
        owned = await clock_verify.read(
            self.inner.conn,  # type: ignore[attr-defined]
            self.inner.story_id,  # type: ignore[attr-defined]
            None,
            None if position is None else bound_of(position),
            kwargs.get("viewpoint", OMNISCIENT),
        )
        if not owned:
            return None
        return clock_verify.verdict(claim, [clock_verify.staged_anchor(owned[0], anchoring)])

    async def neighbors(self, claim: Proposition, **kwargs: Any) -> Any:
        return await self.inner.neighbors(claim, **kwargs)

    async def names(self, ids: Sequence[str]) -> Mapping[str, str]:
        return await self.inner.names(ids)

    async def time_frame(self) -> TimeFrame:
        return await self.inner.time_frame()

    async def permission(self, claim: Proposition, asserter: Any, **kwargs: Any) -> Any:
        return await self.inner.permission(claim, asserter, **kwargs)

    async def anchor(self, claim: Proposition, **kwargs: Any) -> Any:
        return await self.inner.anchor(claim, **kwargs)


# -- detection and verification ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StepSet:
    """One character render's declared steps (#168) and their verdicts: whose, and where its
    steps sit (the render's first beat). A sequential turn has one per primary (#174)."""

    holder: str
    steps: list[render_steps.Step]
    verdicts: dict[int, render_steps.StepVerdict]
    first_beat: int


@dataclass(slots=True)
class Checked:
    """What detection and verification made of the released renders."""

    beats: list[TurnBeat]
    input_claims: list[AssertedClaim]
    input_mentions: list[dict[str, Any]]
    outcomes: list[DetectionOutcome]
    checked: list[CheckedClaim]
    requests: list[CanonRequest]
    latent: list[tuple[TurnBeat, AssertedClaim]]
    mentions: dict[int, tuple[Mention, ...]]
    verifier: Verifier | None
    salient: list[tuple[salience.Beat, Any, tuple[int, int] | None]]
    salient_characters: list[str] = field(default_factory=list)
    """The figures #146's salience step marked as characters to model (#163)."""
    salience_counts: dict[str, int] = field(default_factory=dict)
    """#1108: under ``commitment.salience = declared``, the renders' declared spans located
    (``declared``) and dropped (``unlocated``), and the backstop's beats and calls
    (``turn_report.commit.salience.declared``)."""
    salience_shadow: bool = False
    """#1108: the turn is a salience shadow sample (``salience_shadow_sample_rate``): after the
    commit, the ``salience_shadow`` job runs the model salience and records what the
    declarations missed."""
    degradation: list[tuple[str, str]] = field(default_factory=list)
    staged: list[Record] = field(default_factory=list)
    """The overlay's staged claims after this check (a follow-up's check starts from them)."""
    follow_up: dict[str, Any] = field(default_factory=dict)
    """``turn_report.commit.follow_up``: whether the follow-up render ran, why not, and how
    many owed references it settled and left open."""
    follow_up_beats: frozenset[int] = frozenset()
    """The follow-up render's beat numbers."""
    follow_up_verifier: Verifier | None = None
    repairs: list[RepairResult] = field(default_factory=list)
    """What the repair ladder made of each beat it corrected (#151), in beat order."""
    repair_renders: list[bool] = field(default_factory=list)
    """#1014: each render that ran the repair ladder, ``True`` when it ran a regeneration
    (``turn_report.repair``)."""
    rejected_bindings: list[resolution.RejectedBinding] = field(default_factory=list)
    """The bindings of open thunks reconciliation rejected (#154), in claim order."""
    repair_verifiers: list[tuple[int, Verifier]] = field(default_factory=list)
    """The verifier of each repair re-check (#151) with the rung whose candidate it checked:
    #155 records their escalations as the pass ``repair_<rung>``."""
    introductions: Introductions = field(default_factory=Introductions)
    """The turn's minted places and objects (#479): the commit creates those a canonized claim
    names (``canon_requests``)."""
    perception_repairs: list[perception.Repair] = field(default_factory=list)
    """The perception qualifiers dropped before staging (#161; FR-TURN-13), in beat order."""
    input_acts: list[Any] = field(default_factory=list)
    """#523: what the player's ``do`` shows its witnesses (``observes_input_acts``): propositions
    about the actor, routed to observation with the input's ``do`` and never canonized."""
    qualifier_rejected: list[tuple[TurnBeat, tuple[perception.Repair, ...]]] = field(
        default_factory=list
    )
    """Each beat as rendered whose qualifiers were repaired, with its repairs (#161): staged as
    ``render_rejected`` (rung 1)."""
    adjudications: adjudicate.Adjudications | None = None
    """The salient witnesses' testimony adjudications (#162), by ``(beat, witness)``: the commit
    applies them to the default it recomputes."""
    modeling: char_modeling.ModelingPlan | None = None
    """The entities the turn models (#163, ``plan_modeling``): their ages found, or deferred."""
    steps: list[render_steps.Step] = field(default_factory=list)
    """The rendering character's declared steps, normalized (#168)."""
    step_verdicts: dict[int, render_steps.StepVerdict] = field(default_factory=dict)
    """Each step's verdict (#168; empty with verification off)."""
    steps_beat: int = 0
    """The character render's first beat (where its steps sit)."""
    step_sets: list[StepSet] = field(default_factory=list)
    """#174: every primary render's steps (the commit writes each for its holder)."""
    more_verifiers: list[Verifier] = field(default_factory=list)
    """#174: the later primaries' verifiers (the first is ``verifier``), in render order."""
    silent: frozenset[str] = frozenset()
    """#176: the turn's ``silent`` characters (never salient testimony witnesses)."""


LOCATED_PREDICATES = frozenset({CORE_BY_NAME["located_at"].id, CORE_BY_NAME["present_at"].id})
"""A located fact (#168): observing it needs a perception path to its place (#161)."""


def _stepper(
    conn: AsyncConnection,
    story_id: str,
    read: TurnRead,
    verifier: Verifier,
    steps: Sequence[render_steps.Step],
    *,
    first_beat: int,
    operation_id: str,
    read_set: StructuredReadSet,
) -> render_steps.StepVerifier | None:
    """The render's step verifier (#168; ``None``: no steps, or verification off): an
    ``observe`` is checked deterministically against the character's canon view through the
    turn's overlay, at the render's first beat, with a perception path for a located fact; a
    verified step joins the speaker's belief record set and the replay's staged paths."""
    if not steps or not verifier.config.on:
        return None
    character = read.character.id
    viewpoint = f"{CHARACTER_VIEWPOINT_PREFIX}{character}"
    scenes: list[perception.SceneState] = []

    async def located(claim: Proposition) -> bool:
        if claim.predicate_id not in LOCATED_PREDICATES or claim.object_id is None:
            return True
        if not scenes:
            scenes.append(
                await scene_loader.load_scene_state(conn, story_id, read.turn, read_set=read_set)
            )
        scene = scenes[0]
        here = scene.at(character)
        if here is None:
            return False
        return claim.object_id in scene.ancestry(here) or here in scene.ancestry(claim.object_id)

    async def observe(step: render_steps.Step) -> render_steps.Observed:
        claim = step.proposition
        if claim is None:  # pragma: no cover - checked by the verifier
            return render_steps.Observed(False, render_steps.UNNORMALIZABLE)
        found = await verifier.source.deterministic(
            claim, holder=CANON, viewpoint=viewpoint, position=(read.turn, first_beat)
        )
        if found is not None and found[0].reason is VerdictReason.PROVIDER_UNKNOWN:
            # #206 (FR-EXT-11): a value pinned Unknown is no one's newly acquired knowledge.
            return render_steps.Observed(False, render_steps.PROVIDER_UNKNOWN)
        if found is None or found[0].kind is not VerdictKind.SUPPORTED:
            return render_steps.Observed(False, render_steps.UNVERIFIED_OBJECT)
        if not await located(claim):
            return render_steps.Observed(False, render_steps.NO_PERCEPTION_PATH)
        verdict, _ = found
        beats_of = {f"staged:{r.claim_id}": r.beat for r in verifier.canon_requests() if r.claim_id}
        for evidence in verdict.evidence:
            if evidence.fact_id is not None:
                event = await conn.scalar(
                    select(facts.c.source_event_ids[1]).where(
                        facts.c.story_id == story_id, facts.c.id == evidence.fact_id
                    )
                )
                return render_steps.Observed(
                    True,
                    event_id=None if event is None else str(event),
                    fact_id=evidence.fact_id,
                )
            if evidence.proposition_id in beats_of:
                return render_steps.Observed(True, beat=beats_of[evidence.proposition_id])
        return render_steps.Observed(True)

    async def probe(record_id: str) -> Any:
        found = await render_steps.probe_any(conn, story_id, record_id, operation_id=operation_id)
        if found is not None and found.table == "beliefs" and found.holder_id != character:
            return None  # a belief antecedent is the holder's own
        return found

    beliefs = verifier.beliefs
    variant = 0 if beliefs is None else beliefs.variant

    def verified(step: render_steps.Step, verdict: render_steps.StepVerdict) -> None:
        del verdict
        if step.proposition is None or step.kind == render_steps.ACT:
            return
        at = render_steps.position_of(read.turn, variant, first_beat, step.index)
        if beliefs is not None:
            beliefs.stage(character, step.proposition, at, str(step.index))
        replay.stage_path(character, step.proposition, at, f"step:{step.index}")

    return render_steps.StepVerifier(steps, observe, probe, on_verified=verified)


def _self_attested(
    checked: Sequence[CheckedClaim],
    steps: Sequence[render_steps.Step],
    verdicts: Mapping[int, render_steps.StepVerdict],
    beats: Sequence[TurnBeat],
    registry: Registry,
) -> list[CheckedClaim]:
    """#168 (FR-TURN-12, FR-VERIFY-10): a rejected ``believe`` step's proposition, asserted in
    the beats of the first ``act`` step citing it, is self-attested: a hallucination #151
    repairs, never written."""
    marked: list[tuple[set[int], Proposition]] = []
    for step in steps:
        verdict = verdicts.get(step.index)
        if step.kind != render_steps.BELIEVE or verdict is None or verdict.verified:
            continue
        if step.proposition is None:
            continue
        act = render_steps.first_citing_act(steps, step.index)
        if act is None:
            continue
        numbers = {b.beat for b in beats if not b.narrator and b.step == act}
        marked.append((numbers, canonical(step.proposition, registry)))
    if not marked:
        return list(checked)
    found: list[CheckedClaim] = []
    for c in checked:
        claim = c.claim.proposition
        if c.result is not None and claim is not None:
            stored = canonical(claim, registry)
            if any(
                c.claim.beat in numbers
                and stored.normalized_key() == rejected.normalized_key()
                and stored.polarity is rejected.polarity
                for numbers, rejected in marked
            ):
                c = replace(c, result=replace(c.result, self_attested=True))
        found.append(c)
    return found


def _verdict_of(result: CheckedClaim) -> str | None:
    return result.verdict


def _asserted(c: CheckedClaim) -> AssertedClaim:
    claim = c.claim
    speech = None if c.result is None else c.result.speech
    return AssertedClaim(
        proposition=claim.proposition,
        verdict=_verdict_of(c),
        claim_id=c.claim_id,
        declared=claim.layer == "declared",
        span=(claim.span[1], claim.span[2]),
        category=claim.category,
        belief_relation=None if speech is None else speech.decision.belief_relation,
        classification=None if speech is None else speech.classification,
        intent_corrected=speech is not None and speech.decision.intent_corrected,
        attribution=claim.attribution,
        attribution_objective=(
            None
            if c.result is None or c.result.attribution is None
            else c.result.attribution.objective
        ),
        beyond=None
        if speech is None or speech.hidden not in (VerdictKind.SUPPORTED, VerdictKind.CONTRADICTED)
        else speech.hidden.value,
    )


async def _cued(
    conn: AsyncConnection,
    story_id: str,
    claim: DetectedClaim,
    beats: Mapping[int, TurnBeat],
    env: Any,
) -> DetectedClaim:
    """#167: a detected (not declared) claim of a character's ``say`` under an attribution cue
    of the attribution lexicon ("Bobby thinks …") is an attribution claim, its holder resolved
    in the speaker's view."""
    if claim.layer == "declared" or claim.attribution is not None or claim.channel != SAY:
        return claim
    beat = beats.get(claim.beat or -1)
    if beat is None or beat.character_id is None:
        return claim
    found = attribution.cue(beat.text, claim.span[1])
    if found is None:
        return claim
    resolved = await attribution.resolve_holder(
        conn, story_id, found, claim.speaker, env.context_for(claim.speaker)
    )
    return replace(claim, attribution=resolved)


def _sketch_text(sketch: PropositionSketch | None) -> str:
    """A step's proposition as words (its observation memory's line, #168)."""
    if sketch is None:
        return ""
    words = [sketch.subject, *(["not"] if sketch.negated else []), sketch.relation]
    return " ".join([*words, *([sketch.object] if sketch.object else [])])


def _sketch(sketch: PropositionSketch) -> ClaimSketch:
    return ClaimSketch(
        subject_text=sketch.subject,
        relation_text=sketch.relation,
        object_text=sketch.object,
        time_text=sketch.time,
        polarity=Polarity.NEGATED if sketch.negated else Polarity.AFFIRMED,
        qualifiers=dict(sketch.qualifiers),
        declared=True,
    )


def _speaker(beat: TurnBeat) -> str:
    if beat.kind == NARRATION or beat.narrator:
        return NARRATOR
    return beat.character_id or NARRATOR


def _turn_thoughts(beats: Sequence[TurnBeat]) -> list[PrivateRecord]:
    """#172: this turn's ``think`` beats as private records (the thought side index's
    turn-local part: every other speaker's beats are scanned for them)."""
    return [
        PrivateRecord.of(b.character_id, f"beat:{b.beat}", THINK, b.text)
        for b in beats
        if b.kind == THINK and b.character_id
    ]


Prefetched = tuple[VerifySettings, extraction.OpenEnv]
"""#1137: what ``prefetch_env`` reads ahead of a render's check."""


async def prefetch_env(
    db: AsyncEngine,
    story_id: str,
    read: TurnRead,
    *,
    read_set: StructuredReadSet,
    configuration: StoryProfile,
) -> Prefetched:
    """#1137 (NFR-PERF-9): the detection environment ``_begin_check`` reads for ``read``'s
    render, read while the render's model call is in flight, on a connection of its own: the
    deployment's verify settings and the input speaker's, the rendering character's and the
    narrator's contexts and protected indexes, at the turn's start (a narrated reactor's view
    is read once the render is in, ``OpenEnv.covering``). Its reads are recorded in
    ``read_set``, so the commit revalidates them as it does ``load_env``'s (FR-CONC-4). Only
    for a render no stage of the attempt committed before (the turn's first primary): what it
    reads is then what the check would read."""
    input_speaker = PLAYER if read.actor.id == read.player_id else read.actor.id
    async with db.connect() as conn:
        verify_settings = await read_section(conn, VerifySettings)
        opened = await extraction.open_env(
            conn,
            story_id,
            read_set,
            position=(read.turn, 0),
            speakers=[input_speaker, read.character.id],
            config=DetectionConfig.of(configuration.settings, verify_settings),
            addressed=read.actor.id,
        )
    return verify_settings, opened


async def check_turn(
    db: AsyncEngine,
    models: ModelAccessLayer,
    story_id: str,
    read: TurnRead,
    rendered: Rendered,
    **kwargs: Any,
) -> Checked:
    """``turn_check``'s two phases in sequence (``TurnCheck.finish``): the render's whole check
    (see the module docstring)."""
    async with turn_check(db, models, story_id, read, rendered, **kwargs) as check:
        return await check.finish()


@contextlib.asynccontextmanager
async def turn_check(
    db: AsyncEngine,
    models: ModelAccessLayer,
    story_id: str,
    read: TurnRead,
    rendered: Rendered,
    **kwargs: Any,
) -> AsyncIterator[TurnCheck]:
    """#1163: a render's check after its phase A (``_begin_check``), with the render's beats at
    their declared steps (#168: ``step_of``) and its verified steps staged for the could-have-known
    replay (``replay.staged_paths``) until it exits; #174: the rendering character's acceptances
    of earlier staged beats (``staged_beliefs``) staged there too; #640: ``timed_before``, a
    sequential turn's earlier renders, timed first. Phase B is ``TurnCheck.finish`` (after an
    optional ``TurnCheck.verify_to``); the verification connection closes on exit."""
    owners = render_steps.beat_steps([b for b in rendered.beats if not b.narrator])
    before: Checked | None = kwargs.pop("timed_before", None)
    with (
        beat_steps(str(kwargs["operation_id"]), owners),
        replay.staged_paths(),
        clocking.render_scope(
            story_id,
            read.turn,
            rendered.beats,
            steps={**_before_steps(before), **_render_steps(rendered)},
            before=() if before is None else before.beats,
        ),
    ):
        for accepted in kwargs.get("staged_beliefs", ()):
            replay.stage_path(
                accepted.witness, accepted.proposition, accepted.position, f"beat:{accepted.beat}"
            )
        check = await _begin_check(db, models, story_id, read, rendered, **kwargs)
        try:
            yield check
        finally:
            await check.aclose()


async def _begin_check(
    db: AsyncEngine,
    models: ModelAccessLayer,
    story_id: str,
    read: TurnRead,
    rendered: Rendered,
    *,
    say: str | None,
    do: str | None,
    operation_id: str,
    read_set: StructuredReadSet,
    configuration: StoryProfile,
    budget: TurnBudget,
    staged_before: Sequence[Record] = (),
    first_claim: int = 0,
    with_salience: bool = True,
    backstop: bool = True,
    answers_from: Sequence[Verifier | None] = (),
    clock: StageClock | None = None,
    introductions: Introductions | None = None,
    release_extraction: bool = True,
    settle_salience: bool = True,
    staged_beliefs: Sequence[Acceptance] = (),
    prefetched: Awaitable[Prefetched] | None = None,
    earlier_cites: bool = False,
    fixed: Mapping[int, Sequence[DetectedClaim]] | None = None,
    fixed_states: Mapping[int, str] | None = None,
    adopted: Adopted | None = None,
) -> TurnCheck:
    """Phase A of the check of the player's input and every render's beats (see the module
    docstring): the detection environment, the declared claims and steps normalized, and layers
    (a) and (b) over the groups (``TurnCheck``). #174: a sequential turn's earlier primaries keep
    the unspent extraction and salience reservations for the later ones (``release_extraction``,
    ``settle_salience``), and a later primary's staged acceptances join its belief record set
    (``staged_beliefs``). A follow-up render's check (``first_claim``: where its claim ids
    start) sees the claims the turn's earlier beats staged (``staged_before``) and reads no
    salience. A repair's re-check (#151) runs without the model backstop when ``backstop`` is
    off (layers a and b only) and reuses the entailment answers of ``answers_from``, the turn's
    verifiers. ``clock`` (#155) takes the time of its normalize, detection, verify and
    entailment stages. ``introductions`` are the turn's minted places and objects (#479; a
    follow-up's and a repair's re-check share the turn's, so one name is one id).
    ``prefetched`` (#1137): the detection environment ``prefetch_env`` read while the render
    was in flight. ``earlier_cites`` (#1174, ADR-261 decision 2): a claim reads only its
    speaker's ``think`` beats before its own (a streamed render's). ``fixed`` (#1175, #1176):
    beats whose claims an early check of the streamed render settled (a delivered beat's, the
    first beat's extracted ones), taken as they are and never extracted again; ``fixed_states``
    their extraction states. ``adopted`` (#1177): the early check's verification of the beats
    up to the delivered lead's last, taken as it is and never verified again (``Adopted``)."""
    clock = clock or StageClock()
    detecting = time.perf_counter()
    clock.begin("detection")
    settings = configuration.settings
    turn = read.turn
    input_speaker = PLAYER if read.actor.id == read.player_id else read.actor.id
    # #176: a narrated reaction's reactor speaks in its own view.
    reactors = [
        str(b.character_id)
        for b in rendered.beats
        if b.narrated_by is not None and b.character_id is not None
    ]
    speakers = list(dict.fromkeys([input_speaker, read.character.id, *reactors]))
    if prefetched is not None:
        # #1137: read during the render; a reactor's view is read now.
        verify_settings, opened = await prefetched
        config = DetectionConfig.of(settings, verify_settings)
        if not backstop:
            config = replace(config, level=DECLARED_LEVEL)
        env = await opened.covering(db, speakers)
    else:
        async with db.connect() as conn:
            verify_settings = await read_section(conn, VerifySettings)
            config = DetectionConfig.of(settings, verify_settings)
            if not backstop:
                config = replace(config, level=DECLARED_LEVEL)
            env = await extraction.load_env(
                conn,
                story_id,
                read_set,
                position=(turn, 0),
                speakers=speakers,
                config=config,
                # #483: the replies answer the input's actor, whose beat is not in the window.
                addressed=read.actor.id,
            )
    introductions = Introductions() if introductions is None else introductions
    env = replace(env, introductions=introductions).with_private(_turn_thoughts(rendered.beats))
    clock.add("detection", time.perf_counter() - detecting)
    # The declared propositions, normalized (an unregistered relation registers, in a short
    # transaction of its own).
    declared: dict[int, tuple[DeclaredClaim, ...]] = {}
    normalizing = time.perf_counter()
    clock.begin("normalize")
    async with db.begin() as conn:
        for beat in rendered.beats:
            found: list[DeclaredClaim] = []
            speaker = _speaker(beat)
            for n, sketch in enumerate(rendered.sketches.get(beat.beat, ())):
                normalized, registry = await normalize_declared(
                    conn,
                    story_id,
                    _sketch(sketch),
                    speaker,
                    (turn, beat.beat),
                    registry=env.registry,
                    context=env.context_for(speaker),
                    basis=env.basis,
                    introduce=introductions,
                )
                env = replace(env, registry=registry)
                claim_id = f"d{beat.beat}.{n}"
                attributed = None
                if sketch.attribution is not None:
                    # #167: a claim about someone's belief; its holder named in the speaker's view.
                    attributed = await attribution.resolve_holder(
                        conn,
                        story_id,
                        attribution.ClaimAttribution(
                            sketch.attribution.holder.strip()
                            if sketch.attribution.holder.strip().casefold() != "i"
                            else attribution.SELF,
                            sketch.attribution.mode,
                            sketch.attribution.factive,
                        ),
                        speaker,
                        env.context_for(speaker),
                    )
                if isinstance(normalized, Unnormalizable):
                    found.append(
                        DeclaredClaim(claim_id, unnormalized=normalized, attribution=attributed)
                    )
                else:
                    found.append(
                        DeclaredClaim(
                            claim_id,
                            proposition=normalized,
                            attribution=attributed,
                            time_text=_sketch(sketch).time_text,
                        )
                    )
            declared[beat.beat] = tuple(found)
        # #168: the character render's declared steps, normalized in the speaker's view at the
        # render's first beat.
        steps: list[render_steps.Step] = []
        # #1063 (#994): a record cite copying a shown line resolves to its record id.
        shown = next(
            (c.cite_lines for c in rendered.contexts if c.character_id == read.character.id),
            {},
        )
        for decl in rendered.steps:
            proposition: Proposition | None = None
            if decl.proposition is not None:
                normalized, registry = await normalize_declared(
                    conn,
                    story_id,
                    _sketch(decl.proposition),
                    read.character.id,
                    (turn, rendered.steps_beat),
                    registry=env.registry,
                    context=env.context_for(read.character.id),
                    basis=env.basis,
                    introduce=introductions,
                )
                env = replace(env, registry=registry)
                if not isinstance(normalized, Unnormalizable):
                    proposition = normalized
            steps.append(
                render_steps.Step(
                    index=decl.index,
                    kind=decl.kind,
                    step_cites=tuple(decl.step_cites()),
                    record_cites=tuple(prompts.resolve_record_cites(decl.record_cites(), shown)),
                    proposition=proposition,
                    confidence=decl.confidence,
                    unnormalizable=decl.proposition is not None and proposition is None,
                    text=_sketch_text(decl.proposition),
                )
            )
    clock.add("normalize", time.perf_counter() - normalizing)
    input_beats = [
        DetectBeat(1, channel, text, input_speaker, input=True)
        for channel, text in ((SAY, say), (DO, do))
        if text
    ]
    # #180: the ``co_author`` player's narrated beats are detected with the input, by layers
    # (a) and (b) only, each in its character's own view.
    input_beats += [
        DetectBeat(
            b.beat, b.kind, b.text, _speaker(b), declared.get(b.beat, ()), flashback=b.flashback
        )
        for b in rendered.beats
        if authority_rules.is_narrated(b)
    ]
    groups: list[list[DetectBeat]] = []
    configs: list[DetectionConfig] = []
    if input_beats:
        groups.append(input_beats)
        # #156: the player's input is detected by layers (a) and (b) only; only a render's
        # extraction is reserved (B).
        configs.append(replace(config, level=DECLARED_LEVEL))
    narrator_beats = [b for b in rendered.beats if b.narrator]
    character_beats = [
        b for b in rendered.beats if not b.narrator and not authority_rules.is_narrated(b)
    ]
    for render_group in (narrator_beats, character_beats):
        if render_group:
            groups.append(
                [
                    DetectBeat(
                        b.beat,
                        b.kind,
                        b.text,
                        _speaker(b),
                        declared.get(b.beat, ()),
                        flashback=b.flashback,
                    )
                    for b in render_group
                ]
            )
            configs.append(config)
    check = TurnCheck(
        db=db,
        models=models,
        story_id=story_id,
        read=read,
        rendered=rendered,
        operation_id=operation_id,
        read_set=read_set,
        settings=settings,
        budget=budget,
        clock=clock,
        verify_settings=verify_settings,
        env=env,
        introductions=introductions,
        steps=steps,
        scene_context=SceneContext(
            present_entities=list(read.present)[:100], last_beats=list(read.last_beats)
        ),
        groups=groups,
        configs=configs,
        narrator_beats=narrator_beats,
        character_beats=character_beats,
        staged_before=staged_before,
        first_claim=first_claim,
        with_salience=with_salience,
        answers_from=answers_from,
        release_extraction=release_extraction,
        settle_salience=settle_salience,
        staged_beliefs=staged_beliefs,
        routes=routes_of(settings),
        earlier_cites=earlier_cites,
        fixed=dict(fixed or {}),
        fixed_states=dict(fixed_states or {}),
        adopted=adopted,
    )
    check.detect_ahead()
    return check


@dataclass(eq=False)
class TurnCheck:
    """#1163: one render's check between its two phases (``turn_check``).

    **Phase A** (``_begin_check``, then ``detect_ahead``): the detection environment, the
    declared claims and steps normalized, and layers (a) and (b) (``ClaimDetector.detect``) over
    the groups (the input with the co-author's narrated beats, the narrator's beats, the
    character's and its reactors'), in order, up to and including the first group layer (c)
    will read (``detected``). A later group is detected in phase B once that extraction has run,
    as before the split: an extraction claim's normalization can register a relation or mint an
    id that the later group's detectors read.

    **Phase B** (``finish``): layer (c) over every group (``ClaimDetector.extract``: one
    ``extraction_backstop`` call per group that chose beats), the unspent extraction reservation
    released, then every beat verified in beat order (claim ids in beat order from
    ``first_claim``), the steps' ``run_all``, the self-attested claims, the commitment screens
    (``resolution.screen``, ``resolution.determined``) and salience.

    ``verify_to(n)`` (#1164's lead) verifies the beats up to ``n`` between the two, on phase A's
    detection; ``finish`` then verifies the rest after the extraction. Without it the model
    calls and every result are as before the split: extraction runs before any verification.
    Logs carry no story content (invariant 3)."""

    db: AsyncEngine
    models: ModelAccessLayer
    story_id: str
    read: TurnRead
    rendered: Rendered
    operation_id: str
    read_set: StructuredReadSet
    settings: ProfileSettings
    budget: TurnBudget
    clock: StageClock
    verify_settings: VerifySettings
    env: Any
    introductions: Introductions
    steps: list[render_steps.Step]
    scene_context: SceneContext
    groups: list[list[DetectBeat]]
    configs: list[DetectionConfig]
    narrator_beats: list[TurnBeat]
    character_beats: list[TurnBeat]
    staged_before: Sequence[Record] = ()
    first_claim: int = 0
    with_salience: bool = True
    answers_from: Sequence[Verifier | None] = ()
    release_extraction: bool = True
    settle_salience: bool = True
    staged_beliefs: Sequence[Acceptance] = ()
    routes: Mapping[str, Route] = field(default_factory=dict)
    earlier_cites: bool = False
    """#1174 (ADR-261 decision 2): a claim's ``cites`` come only from its speaker's ``think``
    beats before the claim's beat (under ``early_delivery = stream``)."""
    fixed: Mapping[int, Sequence[DetectedClaim]] = field(default_factory=dict)
    """#1175, #1176: beat number to the claims an early check of the streamed render settled
    for it: phase A takes them in place of its own for that beat, and layer (c) never reads it
    (``_with_fixed``)."""
    fixed_states: Mapping[int, str] = field(default_factory=dict)
    """#1175: those beats' extraction states (``ran``: the early call read the beat)."""
    adopted: Adopted | None = None
    """#1177: the delivered streamed lead's verification (the input's beat and the lead's), as
    its early check made it: ``_verify`` takes it in place of verifying those beats again."""
    detected: list[extraction.Detected] = field(default_factory=list)
    """Phase A's detection of each group it reached, in group order (see the class docstring)."""
    outcomes: list[DetectionOutcome] = field(default_factory=list)
    """Each group's detection with layer (c), once ``finish`` has extracted."""
    checked: list[CheckedClaim] = field(default_factory=list)
    verified_through: int = 0
    """The last beat verified (``0``: none yet)."""
    _detecting: float | None = None
    _stack: AsyncExitStack = field(default_factory=AsyncExitStack)
    _conn: AsyncConnection | None = None
    _verifier: Verifier | None = None
    _staged: StagedSource | None = None
    _stepper: render_steps.StepVerifier | None = None
    _verify_kwargs: dict[str, Any] = field(default_factory=dict)
    _mentions: dict[int, tuple[Mention, ...]] = field(default_factory=dict)
    _step_verdicts: dict[int, render_steps.StepVerdict] = field(default_factory=dict)
    _requests: list[CanonRequest] = field(default_factory=list)
    _rejected_bindings: list[resolution.RejectedBinding] = field(default_factory=list)
    _finished: bool = False

    def _detector(self, index: int, conn: AsyncConnection | None) -> ClaimDetector:
        return ClaimDetector(
            self.configs[index],
            self.env,
            models=self.models,
            budget=self.budget,
            routes=self.routes,
            scene_context=self.scene_context,
            conn=conn,
            story_id=self.story_id,
        )

    def detect_ahead(self) -> None:
        """Phase A's layers (a) and (b), group by group, until a group chooses beats for layer
        (c) (see the class docstring). The ``detection`` stage stays open into ``finish``'s
        extraction."""
        self._detecting = time.perf_counter()
        self.clock.begin("detection")
        for index, group in enumerate(self.groups):
            found = self._with_fixed(self._detector(index, None).detect(group, (self.read.turn, 0)))
            self.detected.append(found)
            if found.extracts:
                break

    def _with_fixed(self, found: extraction.Detected) -> extraction.Detected:
        """#1175, #1176: ``found`` with each of its beats in ``fixed`` holding the claims fixed
        for it (in place of its own, in ``detect.merge``'s order) and left out of layer (c)."""
        numbers = {b.index for b in found.beats if b.index in self.fixed}
        if not numbers:
            return found
        claims = [c for c in found.detection.claims if c.beat not in numbers]
        claims += [c for n in sorted(numbers) for c in self.fixed[n]]
        claims.sort(
            key=lambda c: (-1 if c.beat is None else c.beat, c.layer != "declared", c.span[1])
        )
        return replace(
            found,
            detection=found.detection.with_claims(claims),
            chosen=tuple(c for c in found.chosen if c not in numbers),
        )

    async def extract_ahead(self) -> dict[int, str]:
        """#1175 (ADR-261 decision 1): layer (c) now, before any verification, over the beats
        phase A chose (the streamed render's first beat alone, the caller's), its claims merged
        into phase A's detection, so ``prefix_ok`` holds for them and ``verify_to`` verifies
        them; the later groups are then detected as ``detect_ahead`` would. Answers each read
        beat's extraction state (``ran``, else ``failed``)."""
        states: dict[int, str] = {}
        for index, found in enumerate(list(self.detected)):
            if not found.extracts:
                continue
            async with self.db.begin() as conn:
                outcome = await self._detector(index, conn).extract(
                    found, operation_id=self.operation_id
                )
            self.detected[index] = replace(found, detection=outcome.detection, chosen=())
            states.update(
                {int(k): str(outcome.extraction.get(k, "failed")) for k in found.chosen if k}
            )
        for index in range(len(self.detected), len(self.groups)):
            found = self._with_fixed(
                self._detector(index, None).detect(self.groups[index], (self.read.turn, 0))
            )
            self.detected.append(found)
            if found.extracts:
                break
        return states

    def claims_of(self, numbers: Iterable[int]) -> dict[int, tuple[DetectedClaim, ...]]:
        """#1175, #1176: each of ``numbers``' claims in phase A's detection (with any
        ``extract_ahead`` merged), for a later check of the same render (``fixed``)."""
        found: dict[int, list[DetectedClaim]] = {int(n): [] for n in numbers}
        for detected in self.detected:
            for c in detected.detection.claims:
                if c.beat is not None and c.beat in found:
                    found[c.beat].append(c)
        return {n: tuple(v) for n, v in found.items()}

    def prefix_ok(self, last_beat: int) -> bool:
        """Whether ``verify_to(last_beat)`` may run: every group holding a beat up to
        ``last_beat`` was detected in phase A, and layer (c) reads none of those beats (so the
        extraction cannot change their claims)."""
        if self._finished:
            return False
        reached = {b.index for found in self.detected for b in found.beats}
        chosen = {c for found in self.detected for c in found.chosen if c is not None}
        for group in self.groups:
            for b in group:
                if b.index <= last_beat and (b.index not in reached or b.index in chosen):
                    return False
        return True

    async def verify_to(self, last_beat: int) -> None:
        """#1164's seam: verify the beats up to ``last_beat`` (the input's and the lead's) on
        phase A's detection, before the extraction. Raises ``ValueError`` when ``prefix_ok``
        refuses it."""
        if not self.prefix_ok(last_beat):
            raise ValueError("the prefix holds a beat phase A did not settle")
        if last_beat <= self.verified_through:
            return
        if self._detecting is not None:
            self.clock.add("detection", time.perf_counter() - self._detecting)
            self._detecting = None
        await self._verify([found.detection for found in self.detected], through=last_beat)

    def unknown_names(self, last_beat: int) -> set[int]:
        """#1174 (ADR-261): the beats up to ``last_beat`` holding, in phase A's detection, a
        mention of a name the story does not resolve (``unknown_name``): a person the render
        may introduce after its beats, so a streamed lead waits for them."""
        return {
            int(detected.beat)
            for found in self.detected
            for detected in found.detection.beats
            if detected.beat is not None
            and detected.beat <= last_beat
            and any(
                m.reason is not None and m.reason.code is ReasonCode.UNKNOWN_NAME
                for m in detected.mentions
            )
        }

    @property
    def verifier(self) -> Verifier | None:
        """#1174: the check's verifier, once it verified (a later check reuses its entailment
        answers, ``answers_from``)."""
        return self._verifier

    def extracts_group(self, beats: Sequence[TurnBeat]) -> bool:
        """#1164: whether the group holding ``beats`` (the narrator's) chose a beat for layer
        (c) in phase A (``False`` when phase A did not reach it)."""
        numbers = {b.beat for b in beats}
        return any(
            found.extracts and numbers & {b.index for b in found.beats} for found in self.detected
        )

    def prefix_checked(self, last_beat: int) -> Checked:
        """#1164's lead: the beats up to ``last_beat`` (``verify_to`` verified them) as a
        ``Checked``, as ``finish`` will make them: each beat's claims, its mentions from phase A
        (layer (c) reads none of these beats), the input's claims and mentions, their canon
        requests and latent canon. No extraction outcome, verifier or salience."""
        if last_beat > self.verified_through:
            raise ValueError("the prefix is not verified")
        mentions: dict[int, tuple[Mention, ...]] = {}
        for found in self.detected:
            for detected in found.detection.beats:
                if detected.beat is not None and detected.beat <= last_beat:
                    mentions[detected.beat] = (
                        *mentions.get(detected.beat, ()),
                        *detected.mentions,
                    )
        claims = [c for c in self.checked if c.claim.beat is not None and c.claim.beat <= last_beat]
        by_claim: dict[int, list[CheckedClaim]] = {}
        for c in claims:
            by_claim.setdefault(int(c.claim.beat or 0), []).append(c)
        beats = [
            replace(b, claims=tuple(_asserted(c) for c in by_claim.get(b.beat, [])))
            for b in self.rendered.beats
            if b.beat <= last_beat
        ]
        latent_ids = {c.claim_id for b in beats if b.kind == LATENT for c in b.claims}
        requests = [
            r
            for r in ([] if self._verifier is None else self._verifier.canon_requests())
            if r.beat is not None and r.beat <= last_beat and r.claim_id not in latent_ids
        ]
        return Checked(
            beats=beats,
            input_claims=[_asserted(c) for c in by_claim.get(1, [])],
            input_mentions=[m.as_payload() for m in mentions.get(1, ())],
            outcomes=[],
            checked=claims,
            requests=requests,
            latent=[],
            mentions=mentions,
            verifier=None,
            salient=[],
            introductions=self.introductions,
            steps_beat=self.rendered.steps_beat,
        )

    async def prefix_screened(self, last_beat: int) -> set[int]:
        """#1164's lead: the beats up to ``last_beat`` whose claims ``finish``'s closing checks
        would change: a commitment screen (``resolution.screen``, ``resolution.determined``,
        read-only here) or a self-attested claim (a beat of the first ``act`` step citing a
        ``believe`` step, whose verdict is known only after every step ran)."""
        found: set[int] = set()
        attestable = {
            act
            for step in self.steps
            if step.kind == render_steps.BELIEVE
            and (act := render_steps.first_citing_act(self.steps, step.index)) is not None
        }
        found |= {
            b.beat
            for b in self.rendered.beats
            if b.beat <= last_beat and not b.narrator and b.step and b.step in attestable
        }
        if lifecycle.commitment_enabled(self.settings):
            conn, _, _ = await self._open()
            mine = [
                c for c in self.checked if c.claim.beat is not None and c.claim.beat <= last_beat
            ]
            screened, _ = await resolution.screen(
                conn, self.story_id, mine, read_set=self.read_set, registry=self.env.registry
            )
            screened = await resolution.determined(conn, self.story_id, screened)
            found |= {
                int(a.claim.beat or 0) for a, b in zip(mine, screened, strict=True) if a is not b
            }
        return found

    async def finish(self) -> Checked:
        """Phase B (see the class docstring): the extraction, then every beat not yet verified,
        the closing checks and salience."""
        if self._finished:
            raise RuntimeError("the check has finished")
        self._finished = True
        try:
            await self._extract()
            await self._verify([o.detection for o in self.outcomes], through=None)
        finally:
            await self.aclose()
        return await self._checked()

    async def aclose(self) -> None:
        """Close the verification connection, if open."""
        self._conn = None
        await self._stack.aclose()

    async def _extract(self) -> None:
        if self._detecting is None:
            self._detecting = time.perf_counter()
            self.clock.begin("detection")
        for index, group in enumerate(self.groups):
            async with self.db.begin() as conn:
                detector = self._detector(index, conn)
                if index < len(self.detected):
                    found = self.detected[index]
                else:
                    # After an earlier group's extraction, as before the split.
                    found = self._with_fixed(detector.detect(group, (self.read.turn, 0)))
                    self.detected.append(found)
                outcome = await detector.extract(found, operation_id=self.operation_id)
                if self.fixed_states:
                    # #1175: a beat the early call read is reported as read.
                    states = {n: s for n, s in self.fixed_states.items() if n in outcome.extraction}
                    outcome = replace(
                        outcome,
                        extraction={**outcome.extraction, **states},  # type: ignore[dict-item]
                    )
                self.outcomes.append(outcome)
        # Every planned render was detected: what B did not spend goes back (#156).
        if self.release_extraction:
            self.budget.release_named(EXTRACTION)
        for outcome in self.outcomes:
            for detected in outcome.detection.beats:
                if detected.beat is not None:
                    self._mentions[detected.beat] = (
                        *self._mentions.get(detected.beat, ()),
                        *detected.mentions,
                    )
        self.clock.add("detection", time.perf_counter() - self._detecting)
        self._detecting = None

    async def _open(self) -> tuple[AsyncConnection, Verifier, StagedSource]:
        """The verification connection, the turn's verifier and its overlay, made once."""
        if self._conn is not None and self._verifier is not None and self._staged is not None:
            return self._conn, self._verifier, self._staged
        read, rendered = self.read, self.rendered
        conn = await self._stack.enter_async_context(self.db.connect())
        self._conn = conn
        verifier = await story_verifier(
            conn, self.read_set, self.story_id, models=self.models, budget=self.budget
        )
        verifier.introductions = self.introductions
        # #979: the toward-another-character exception reads the turn's present set; the
        # player's character counts when it is the turn actor (even unplaced).
        verifier.present = frozenset(read.present_character_ids) | (
            {read.actor.id} if read.actor.is_player else frozenset()
        )
        # #198 (FR-CLOCK-19): a schedule statement is classified over the story's events.
        verifier.schedules = schedule_statements.Book(conn, self.story_id, read.turn)
        for earlier in self.answers_from:
            if earlier is not None:
                verifier.adopt_answers(earlier)
        staged = StagedSource(verifier.source)
        staged.staged.extend(self.staged_before)
        verifier.source = staged
        if verifier.beliefs is not None:
            # #174: what the character accepted from earlier staged beats (FR-EPI-14 (b)).
            for accepted in self.staged_beliefs:
                verifier.beliefs.stage(
                    accepted.witness,
                    accepted.proposition,
                    accepted.position,
                    f"beat:{accepted.beat}",
                )
        self._verifier, self._staged = verifier, staged
        scopes = {b.beat: b for b in rendered.beats}

        def scope_of(claim: DetectedClaim) -> tuple[str, ...] | None:
            beat = scopes.get(claim.beat or -1)
            if beat is None or beat.kind != LATENT or beat.visibility.scope != "characters":
                return None
            return tuple(beat.visibility.characters or ())

        def intent_of(claim: DetectedClaim) -> str | None:
            beat = scopes.get(claim.beat or -1)
            return None if beat is None or beat.kind != SAY else beat.intent

        def change_of(claim: DetectedClaim) -> bool:
            # #198: the beat's change language, or its declared ``reschedule``.
            beat = scopes.get(claim.beat or -1)
            if beat is None:
                return False
            return schedule_statements.explicit_change(beat.text, declared=bool(beat.reschedules))

        earlier_only = self.earlier_cites

        def cites_of(claim: DetectedClaim) -> tuple[str, ...]:
            # #166: the citations of the speaker's think beats in the render (FR-TURN-8);
            # #1174: only those before the claim's beat, under ``stream``.
            return tuple(
                c
                for b in rendered.beats
                if b.kind == THINK
                and b.character_id == claim.speaker
                and (not earlier_only or b.beat < int(claim.beat or 0))
                for c in b.cites
            )

        reactive_asserter = roles_rt.asserter_of(scopes)

        def asserter_of(claim: DetectedClaim) -> Any:
            beat = scopes.get(claim.beat or -1)
            if beat is not None and authority_rules.is_narrated(beat):
                # #180 (FR-RESP-11): the co_author player's narration of another character;
                # #598: the narrated character is its ``do``'s mover (#518's fluent change).
                return Asserter("co_author", read.actor.id, narrates=beat.character_id)
            # #176 (FR-MULTI-9): a narrated reaction's claims are the reactive exception's.
            found = reactive_asserter(claim)
            return found or extraction.asserter_for(claim, read.player_id)

        self._verify_kwargs = {
            "operation_id": self.operation_id,
            "player_id": read.player_id,
            "narration_viewpoint": read.output_viewpoint,
            "scope_of": scope_of,
            "intent_of": intent_of,
            "cites_of": cites_of,
            "asserter_of": asserter_of,
            "change_of": change_of,
            "licensed": _licensed(read, rendered),
            "unknowable_of": extraction.unknowable_for(self.env),
        }
        self._stepper = _stepper(
            conn,
            self.story_id,
            read,
            verifier,
            self.steps,
            first_beat=rendered.steps_beat,
            operation_id=self.operation_id,
            read_set=self.read_set,
        )
        return conn, verifier, staged

    async def _verify(self, detections: Sequence[Detection], *, through: int | None) -> None:
        """Verify the claims of ``detections`` on the beats after ``verified_through`` up to
        ``through`` (``None``: every beat, then the closing checks), in beat order."""
        verifying = time.perf_counter()
        self.clock.begin("verify")
        entailment_before = 0.0 if self._verifier is None else self._verifier.entailment_s
        conn, verifier, staged = await self._open()
        scopes = {b.beat: b for b in self.rendered.beats}
        done = self.verified_through
        adopted = self.adopted
        if adopted is not None and done < adopted.through:
            # #1177 (ADR-261): the delivered lead's beats were verified by its early check and
            # committed; verifying them again would read State the lead itself committed. Its
            # verdicts, results and canon requests are this check's, as one check would have
            # made them before the commit (ADR-258's lead).
            if self.checked or verifier.results:
                raise RuntimeError("the adopted verification must come first")
            self.checked += list(adopted.checked)
            verifier.results.extend(adopted.results)
            verifier.escalations.extend(adopted.escalations)
            verifier.rendered.update(dict(adopted.rendered))
            for request in verifier.canon_requests():
                staged.stage(request.claim, request.claim_id or f"{request.beat}")
            done = adopted.through
        by_beat: dict[int | None, list[DetectedClaim]] = {}
        for detection in detections:
            for claim in detection.claims:
                if claim.beat is not None and claim.beat <= done:
                    continue  # verified with the prefix
                if through is not None and (claim.beat is None or claim.beat > through):
                    continue  # the rest, after the extraction
                claim = await _cued(conn, self.story_id, claim, scopes, self.env)
                by_beat.setdefault(claim.beat, []).append(claim)
        pinned_reads = external_values.current()
        if isinstance(pinned_reads, PinnedReads):
            # #205: every external State a claim resolves to is pinned before any claim is
            # checked (on demand, at the claim's beat and step), so the attempt's lookups agree.
            await pinned_reads.ensure(
                (
                    claim.proposition,
                    int(claim.beat or 0),
                    int(getattr(scopes.get(claim.beat or -1), "step", 0) or 0),
                )
                for claims in by_beat.values()
                for claim in claims
                if claim.proposition is not None
            )
        stepper = self._stepper
        owners = {b.beat: b.step for b in self.rendered.beats if not b.narrator and b.step}
        for number in sorted(k for k in by_beat if k is not None):
            if stepper is not None and owners.get(number):
                # #168: the steps before this beat's act step, verified before it.
                await stepper.run_before(owners[number])
            outcome = DetectionOutcome(
                self.detected[0].detection.with_claims(by_beat[number]), speakers={}
            )
            before = len(verifier.canon_requests())
            self.checked += await extraction.verify_detected(
                verifier,
                outcome,
                (self.read.turn, number),
                start=self.first_claim + len(self.checked),
                **self._verify_kwargs,
            )
            # The same-turn overlay: what this beat may establish, later beats see.
            for request in verifier.canon_requests()[before:]:
                staged.stage(request.claim, request.claim_id or f"{number}")
        if through is not None:
            self.verified_through = max(done, through)
        else:
            await self._close_checks(conn, verifier)
            await self.aclose()
        entailment_s = verifier.entailment_s - entailment_before
        self.clock.add("verify", time.perf_counter() - verifying - entailment_s)
        self.clock.add("entailment", entailment_s)

    async def _close_checks(self, conn: AsyncConnection, verifier: Verifier) -> None:
        """The checks after every beat: the steps' ``run_all`` and the self-attested claims
        (#168), and the commitment screens (#154, #169)."""
        if self._stepper is not None:
            self._step_verdicts = await self._stepper.run_all()
            self.checked = _self_attested(
                self.checked,
                self.steps,
                self._step_verdicts,
                self.rendered.beats,
                self.env.registry,
            )
        requests = verifier.canon_requests()
        if lifecycle.commitment_enabled(self.settings):
            # #154: a binding of an open thunk that conflicts with recorded history is a
            # contradiction the repair ladder steers away from (never committed).
            self.checked, self._rejected_bindings = await resolution.screen(
                conn,
                self.story_id,
                self.checked,
                read_set=self.read_set,
                registry=self.env.registry,
            )
            # #169: a different value for a reference the world already fixed is contradicted.
            self.checked = await resolution.determined(conn, self.story_id, self.checked)
            # A claim that resolves an open thunk commits through its dependence (#146's
            # ``depend``, reconciled), never as a second, unreconciled canon write; a rejected
            # binding commits nowhere.
            refused = {r.claim_id for r in self._rejected_bindings} | {
                c.claim_id for c in resolution.candidates(self.checked)
            }
            requests = [r for r in requests if r.claim_id is None or r.claim_id not in refused]
        self._requests = requests

    async def _checked(self) -> Checked:
        """``Checked``: the beats with their claims, the degradation and salience (#146)."""
        clock, read, settings, budget = self.clock, self.read, self.settings, self.budget
        rendered, checked, verifier = self.rendered, self.checked, self._verifier
        outcomes, mentions = self.outcomes, self._mentions
        rejected_bindings, step_verdicts = self._rejected_bindings, self._step_verdicts
        steps = self.steps
        detecting = time.perf_counter()
        clock.begin("detection")
        by_claim: dict[int, list[CheckedClaim]] = {}
        for c in checked:
            if c.claim.beat is not None:
                by_claim.setdefault(c.claim.beat, []).append(c)
        beats = [
            replace(b, claims=tuple(_asserted(c) for c in by_claim.get(b.beat, [])))
            for b in rendered.beats
        ]
        latent_ids = {c.claim_id for b in beats if b.kind == LATENT for c in b.claims}
        requests = [r for r in self._requests if r.claim_id not in latent_ids]
        latent = [
            (b, c)
            for b in beats
            if b.kind == LATENT
            for c in b.claims
            if c.proposition is not None and c.verdict != "contradicted"
        ]
        degradation: list[tuple[str, str]] = []
        for outcome in outcomes:
            degradation += [(d, "extraction") for d in outcome.degradation]
        if verifier is not None:
            found_steps = verifier.degradation()
            degradation += [(d, "verification") for d in found_steps]
            if ENTAILMENT_BUDGET in found_steps:
                # NFR-PERF-7 step 4: an entailment question the budget could not pay for took
                # the safe disposition (#156).
                degradation.append((planner.ENTAILMENT_SAFE_DISPOSITION, "budget"))
        if rejected_bindings:
            degradation.append((resolution.BINDING_REJECTED, "commitment"))
        for b in beats:
            if b.kind == LATENT and not any(c.proposition is not None for c in b.claims):
                degradation.append((LATENT_UNNORMALIZED, "latent"))
            if b.kind == LATENT and any(
                c.verdict == "contradicted" and c.proposition is not None for c in b.claims
            ):
                degradation.append((CONTRADICTED_LATENT, "latent"))
        # Salience (#146): every render's observable beats.
        salient: list[tuple[salience.Beat, Any, tuple[int, int] | None]] = []
        salient_characters: list[str] = []
        salience_counts: dict[str, int] = {}
        mode = salience.salience_mode(settings) if self.with_salience else None
        if mode is not None:
            for render_group in (self.narrator_beats, self.character_beats):
                sal_beats = [
                    salience.Beat(
                        b.beat,
                        b.kind,
                        b.text,
                        speaker_entity=b.character_id,
                        speaker_name=read.names.get(b.character_id or ""),
                        declared=b.declared_salient,
                    )
                    for b in render_group
                ]
                if not sal_beats:
                    continue
                index = {b.index: b for b in sal_beats}
                claims = [
                    (index[c.claim.beat], c.claim.sketch)
                    for c in checked
                    if c.claim.beat in index and c.claim.sketch is not None
                ]
                # #146 (#1108: under ``declared``, the render's declarations first and the model
                # a gated backstop): the render's references, merged with ``rules_salient``.
                rendered_salience = await salience.render_salience(
                    sal_beats,
                    claims,
                    self.scene_context,
                    mode=mode,
                    models=self.models,
                    budget=budget,
                    routes=self.routes,
                    bias=salience.salience_bias(settings),
                    characters=[c for b in render_group for c in b.declared_characters],
                )
                degradation += [(d, "salience") for d in rendered_salience.degradation]
                salient_characters.extend(rendered_salience.characters)
                salient.extend(rendered_salience.references)
                if mode == "declared":
                    for key, n in (
                        ("declared", rendered_salience.declared),
                        ("unlocated", rendered_salience.unlocated),
                        ("backstop_beats", rendered_salience.backstop_beats),
                        ("backstop_calls", int(rendered_salience.called)),
                    ):
                        salience_counts[key] = salience_counts.get(key, 0) + n
        if self.settle_salience:
            budget.settle_optional(SALIENCE)
        input_checked = [c for c in checked if c.claim.beat == 1]
        input_mentions = [m.as_payload() for m in mentions.get(1, ())]
        clock.add("detection", time.perf_counter() - detecting)
        staged = self._staged
        return Checked(
            beats=beats,
            input_claims=[_asserted(c) for c in input_checked],
            input_mentions=input_mentions,
            outcomes=outcomes,
            checked=checked,
            requests=requests,
            latent=latent,
            mentions=mentions,
            verifier=verifier,
            salient=salient,
            salient_characters=list(dict.fromkeys(salient_characters)),
            salience_counts=salience_counts,
            # #1108: a share of ``declared`` turns is a shadow sample (drawn from the operation).
            salience_shadow=mode == "declared"
            and extraction.shadow_sampled(
                self.operation_id,
                self.verify_settings.salience_shadow_sample_rate,
                salt="salience",
            ),
            degradation=degradation,
            staged=[] if staged is None else list(staged.staged),
            rejected_bindings=rejected_bindings,
            introductions=self.introductions,
            steps=steps,
            step_verdicts=step_verdicts,
            steps_beat=rendered.steps_beat,
            step_sets=[StepSet(read.character.id, steps, step_verdicts, rendered.steps_beat)]
            if steps
            else [],
        )


# -- the follow-up render ------------------------------------------------------------------------


FOLLOW_UP_SKIPPED_BUDGET = "follow_up_skipped_budget"
"""Degradation: a salient reference was open and the turn's budget could not pay for the
follow-up render, so the minimal commit settles it."""
FOLLOW_UP_FAILED = "follow_up_failed"
"""Degradation: the follow-up render failed (the model, its structure or an output policy), so
the minimal commit settles what it would have."""


def _thunk_line(sketch: ThunkSketch) -> str:
    return " ".join(p for p in (sketch.subject_text, sketch.relation_text, sketch.object_text) if p)


def _settled_by(claims: Sequence[CheckedClaim], sketch: ThunkSketch) -> bool:
    """Whether a beat's surviving claim fills ``sketch``'s open slot (a dependence)."""
    return any(
        c.claim.proposition is not None
        and c.claim.channel in lifecycle.DEPENDENCE_CHANNELS
        and (c.result is None or not c.result.needs_repair)
        and fills(sketch, c.claim.proposition)
        for c in claims
    )


async def owed_references(
    db: AsyncEngine,
    story_id: str,
    read: TurnRead,
    checked: Checked,
    *,
    read_set: StructuredReadSet,
) -> list[ThunkSketch]:
    """The salient references this turn's renders made that would owe a ledger entry at the
    commit (#146's ``record_salience``, without writing): an open argument canon does not
    already settle, each once."""
    if not checked.salient:
        return []
    found: list[ThunkSketch] = []
    del read_set  # advisory: the commit's record_salience reads (and keys) these again
    async with db.connect() as conn:
        registry = await load_registry(conn, story_id)
        lookup = KeyedLookup(conn, StructuredReadSet())
        for beat_, sketch, span in checked.salient:
            speaker = beat_.speaker_entity or NARRATOR
            context = await load_context(
                conn,
                story_id,
                position=(read.turn, 0),
                speaker=speaker,
                lookup=lookup,
                # #546: holder-aware mentions, as ``record_salience`` resolves them.
                identities=await identity_rules.speaker_identities(
                    lookup, story_id, speaker, through_position=(read.turn, 0)
                ),
            )
            opened = open_sketch(
                salience._claim_of(sketch),
                speaker,
                registry=registry,
                context=context,
                span=None if span is None else (beat_.index, span[0], span[1]),
            )
            if not isinstance(opened, ThunkSketch) or opened in found:
                continue
            if await matching.settled(lookup, story_id, opened):
                continue
            found.append(opened)
    return found


async def follow_up(
    db: AsyncEngine,
    models: ModelAccessLayer,
    story_id: str,
    read: TurnRead,
    rendered: Rendered,
    checked: Checked,
    *,
    operation_id: str,
    read_set: StructuredReadSet,
    configuration: StoryProfile,
    budget: TurnBudget,
    sections: prompts.RenderSections,
    context: Any,
    render_ids: Sequence[str],
    clock: StageClock | None = None,
    book: state_effects.Book | None = None,
) -> Checked:
    """FR-COMMIT-7's follow-up (#146's AC, #150's pipeline): when a salient reference this turn
    made is still open after its beats were verified, and the turn's budget can pay for one
    more render, the narrator renders once more, told to settle exactly those references; its
    beats are detected and verified like any render's (over the turn's overlay) and are the
    turn's next beats. What it settles is committed by the dependence at the commit; what is
    left (or every open one, when the budget cannot pay: ``follow_up_skipped_budget``) is
    discharged there by the minimal commit. Before any commit transaction opens."""
    owed = await owed_references(db, story_id, read, checked, read_set=read_set)
    still = [s for s in owed if not _settled_by(checked.checked, s)]
    report: dict[str, Any] = {"owed": len(owed), "open": len(still), "ran": False}
    if not still:
        checked.follow_up = report
        return checked
    # Optional work (#156): the render, its output checks and its extraction, held together.
    cost = regeneration_cost(output_policies(context, render_ids)) + (
        1 if extraction_on(configuration.settings) else 0
    )
    held = budget.held
    if not budget.try_optional(FOLLOW_UP, cost):
        checked.degradation.append((FOLLOW_UP_SKIPPED_BUDGET, "budget"))
        checked.follow_up = {**report, "skipped": "budget"}
        return checked
    try:
        return await _follow_up(
            db,
            models,
            story_id,
            read,
            checked,
            still,
            report,
            operation_id=operation_id,
            read_set=read_set,
            configuration=configuration,
            budget=budget,
            sections=sections,
            context=context,
            render_ids=render_ids,
            clock=clock,
            book=book,
        )
    finally:
        budget.release_to(min(budget.held, held))


async def _follow_up(
    db: AsyncEngine,
    models: ModelAccessLayer,
    story_id: str,
    read: TurnRead,
    checked: Checked,
    still: Sequence[ThunkSketch],
    report: dict[str, Any],
    *,
    operation_id: str,
    read_set: StructuredReadSet,
    configuration: StoryProfile,
    budget: TurnBudget,
    sections: prompts.RenderSections,
    context: Any,
    render_ids: Sequence[str],
    clock: StageClock | None,
    book: state_effects.Book | None = None,
) -> Checked:
    """The follow-up render itself, its budget held (``follow_up``)."""
    start = max((b.beat for b in checked.beats), default=1) + 1
    settings = configuration.settings
    params = render_params(
        ModelParams(temperature=read.resolved.temperature, top_p=read.resolved.top_p),
        read.resolved.max_tokens,
    )
    try:
        with budget.charging(FOLLOW_UP):
            narr, _ = await render_beats(
                models,
                prompts.narrator_inputs(
                    sections,
                    read.actor,
                    say=None,
                    do=None,
                    budget=settings.render.prompt_token_budget,
                    open_references=[_thunk_line(s) for s in still],
                ),
                render_schema(
                    actor_id=None,
                    player_id=read.player_id,
                    cast_ids=list(read.names),
                    cast_names=read.names,
                    max_beats=settings.render.max_beats,
                    states=None if book is None else book.tracked(),
                    states_level=None if book is None else book.level,
                    clock_level=None if book is None else book.clock_level,
                    clock_fixed=False if book is None else book.clock_fixed,
                    items=None if book is None else book.names_item,
                    illustrate=bool(sections.illustrate_instruction),
                    declare_salience=bool(sections.salience_instruction),
                ),
                variant=NARRATOR_VARIANT,
                params=params,
                budget=budget,
            )
        made, sketches = _beats_of(narr, start=start, actor=None, narrator=True)
        passed = await output_passes(
            models, ["\n".join(b.text for b in made)], context, budget=budget, render_ids=render_ids
        )
    except ModelError:
        passed, made, sketches = False, [], {}
    if not passed:
        checked.degradation.append((FOLLOW_UP_FAILED, "follow_up"))
        checked.follow_up = {**report, "ran": True, "failed": True}
        return checked
    extra = await check_turn(
        db,
        models,
        story_id,
        read,
        Rendered(beats=made, sketches=sketches, introductions=[], retrievals=[]),
        say=None,
        do=None,
        operation_id=operation_id,
        read_set=read_set,
        configuration=configuration,
        budget=budget,
        staged_before=checked.staged,
        first_claim=len(checked.checked),
        with_salience=False,
        clock=clock,
        introductions=checked.introductions,
    )
    left = [s for s in still if not _settled_by(extra.checked, s)]
    checked.beats += extra.beats
    checked.checked += extra.checked
    checked.outcomes += extra.outcomes
    checked.requests += extra.requests
    checked.latent += extra.latent
    checked.mentions.update(extra.mentions)
    checked.degradation += extra.degradation
    if narr.latent_holder_repairs and (LATENT_HOLDER_REPAIRED, "latent") not in checked.degradation:
        checked.degradation.append((LATENT_HOLDER_REPAIRED, "latent"))  # #750
    if narr.clock_effects_dropped and (CLOCK_EFFECT_DROPPED, "state") not in checked.degradation:
        checked.degradation.append((CLOCK_EFFECT_DROPPED, "state"))  # #996
    if (
        narr.narrator_kinds_dropped
        and (NARRATOR_KIND_DROPPED, "narrator") not in checked.degradation
    ):
        checked.degradation.append((NARRATOR_KIND_DROPPED, "narrator"))  # #1059
    checked.staged = extra.staged
    checked.follow_up_beats = frozenset(b.beat for b in extra.beats)
    checked.follow_up_verifier = extra.verifier
    checked.follow_up = {
        **report,
        "ran": True,
        "settled": len(still) - len(left),
        "open": len(left),
        "beats": sorted(checked.follow_up_beats),
    }
    log.debug("follow-up render: %d settled, %d left", len(still) - len(left), len(left))
    return checked


async def settle_follow_up(
    conn: AsyncConnection,
    op: Operation,
    checked: Checked,
    *,
    read_set: StructuredReadSet,
    registry: Registry,
) -> int:
    """At the commit, after the turn's salient references are recorded: each surviving claim of
    the follow-up render that fills one of their (now introduced) thunks is the dependence
    that settles it (``lifecycle.depend``); answers how many. A claim that already matched an
    open thunk at detection (``matched_thunk_id``, an earlier turn's) was settled by
    ``extraction.apply_dependences`` and is not looked up again (#516: the second lookup of
    the same key would answer differently within the attempt)."""
    if not checked.follow_up_beats:
        return 0
    lookup = KeyedLookup(conn, read_set)
    settled = 0
    for c in checked.checked:
        proposition = c.claim.proposition
        if (
            c.claim.beat not in checked.follow_up_beats
            or c.claim.matched_thunk_id is not None
            or proposition is None
            or c.claim.channel not in lifecycle.DEPENDENCE_CHANNELS
            or (c.result is not None and c.result.needs_repair)
        ):
            continue
        target = await matching.dependence_target(lookup, str(op.story_id), proposition)
        if target is None:
            continue
        await lifecycle.depend(
            conn,
            op,
            target.id,
            proposition,
            beat=c.claim.beat,
            channel=cast(lifecycle.Channel, c.claim.channel),
            provenance=RecordProvenance.DIRECTOR,
            registry=registry,
        )
        settled += 1
    return settled


async def detail_claims(
    conn: AsyncConnection, story_id: str, claims: Sequence[CheckedClaim]
) -> list[tuple[CheckedClaim, str]]:
    """The turn's claims that are a consequential fact's incidental detail (FR-COMMIT-9,
    ``core.commit.boundary.detail_parent``), each with that fact's id: a novel, permitted
    ``think``/``do`` claim no open thunk matches and no repair takes. A ``say`` mentions; a claim
    the verifier contradicted stays its contradiction."""
    found: list[tuple[CheckedClaim, str]] = []
    for c in claims:
        proposition, result = c.claim.proposition, c.result
        if (
            proposition is None
            or result is None
            or c.claim.matched_thunk_id is not None
            or result.needs_repair
            or result.kind is not VerdictKind.NOVEL
            or result.denied is not None
        ):
            continue
        parent = await boundary.detail_parent(conn, story_id, proposition, channel=c.claim.channel)
        if parent is not None:
            found.append((c, parent))
    return found


async def resolve_details(
    conn: AsyncConnection,
    op: Operation,
    details: Sequence[tuple[CheckedClaim, str]],
    *,
    registry: Registry,
) -> list[lifecycle.Dependence]:
    """At the commit, each detail claim (``detail_claims``) resolves its detail once, through
    ``boundary.depend_on_detail`` (reconciled, at ``incidental``); answers the dependences."""
    found: list[lifecycle.Dependence] = []
    for c, parent in details:
        if c.claim.proposition is None:  # pragma: no cover - detail_claims keeps normalized
            continue
        detail = await boundary.depend_on_detail(
            conn,
            op,
            parent,
            c.claim.proposition,
            beat=c.claim.beat,
            channel=c.claim.channel,
            registry=registry,
        )
        if isinstance(detail.dependence, lifecycle.Dependence):
            found.append(detail.dependence)
    if found:
        log.debug("details: %d resolved in story %s", len(found), op.story_id)
    return found


def _close_path(follow: Mapping[str, Any], minimal: int) -> str:
    """Which way the turn's salient references were settled: ``none`` owed, ``follow_up``,
    ``follow_up_and_minimal``, or ``minimal`` (budget exhaustion or a failed follow-up)."""
    if not follow.get("owed") and not minimal:
        return "none"
    if follow.get("ran") and not follow.get("failed"):
        return "follow_up_and_minimal" if minimal else "follow_up"
    return "minimal" if minimal else "none"


# -- the repair ladder (#151) --------------------------------------------------------------------


DECLARED_LEVEL = "declared"
"""The verification level a repair's deterministic re-check detects at (no model backstop)."""
UNREPAIRED_INTENTS = frozenset({"deceptive", "joking"})
"""A ``say`` declared deceptive or joking is not meant as true: its claims are labelled, never
repaired."""


def repair_on(configuration: StoryProfile) -> bool:
    """Whether the story's profile runs the repair ladder: its ``repair`` module is on
    (``repair.max_attempts`` of 1 or more; ``Structured (M4)`` sets 1, the schema's default 0
    leaves a contradicted beat standing, labelled, as #150 did)."""
    return module_on(configuration.settings, REPAIR_MODULE)


def _licensed(read: TurnRead, rendered: Rendered) -> Callable[[DetectedClaim], bool]:
    """#1060: whether a claim of ``rendered`` is the actor's own and either restates the turn's
    input (``licensed.echoes``) or bears on a directive the turn carries (``licensed.directed``,
    under the story's ``directive_support``). Only a rendered beat's claim (beat 2 on), never
    the input's, a narrated one (#180) or another character's."""
    texts = {
        b.beat: b.text
        for b in rendered.beats
        if b.beat > 1 and not b.narrator and not authority_rules.is_narrated(b)
    }
    steers = [text for _, text in read.steers]
    actor = read.actor
    actor_words = set(licensed_claims.words(actor.name))

    def about_actor(claim: DetectedClaim) -> bool:
        if claim.proposition is not None:
            return str(claim.proposition.subject_id) == actor.id
        sketch = claim.sketch
        if sketch is None:
            return False
        if sketch.subject_id is not None:
            return sketch.subject_id == actor.id
        said = set(licensed_claims.words(sketch.subject_text))
        return bool(said) and said <= actor_words

    def licensed(claim: DetectedClaim) -> bool:
        text = texts.get(claim.beat or -1)
        if text is None or claim.speaker != actor.id:
            return False
        span = text[claim.span[1] : claim.span[2]]
        if licensed_claims.echoes(span, read.input_lines, names=read.name_words):
            return True
        return bool(steers) and licensed_claims.directed(
            span,
            steers,
            mode=read.directive_support,
            about_actor=about_actor(claim),
            names=read.name_words,
        )

    return licensed


def _hallucinated(checked: Checked, beat: TurnBeat) -> bool:
    """#166: a claim of ``beat`` has no legitimate basis, whatever the beat declared (a
    declared lie with no underlying belief is repaired, FR-VERIFY-10)."""
    return any(
        c.claim.beat == beat.beat and c.result is not None and c.result.hallucinated
        for c in checked.checked
    )


def _violations(checked: Checked, beat: TurnBeat) -> list[CheckedClaim]:
    return [
        c
        for c in checked.checked
        if c.claim.beat == beat.beat and c.result is not None and c.result.needs_repair
    ]


def _unrendered(beat: TurnBeat | None) -> TurnBeat | None:
    """#1177: ``beat`` without the render-level fields the whole render gives it after its beats
    (``declared_characters``, ``illustrate``): what a streamed beat holds when it completes."""
    if beat is None:
        return None
    return replace(beat, declared_characters=(), illustrate=None)


@dataclass(frozen=True, slots=True)
class Adopted:
    """#1177 (ADR-261): a streamed lead's early check's verification of the beats up to
    ``through`` (the input's and the lead's), for the whole render's check (``TurnCheck.adopted``):
    its checked claims (with their claim ids), the verifier's results, escalations and rendered
    claims. Holds no text beyond the claims themselves; nothing of it is logged (invariant 3)."""

    through: int
    checked: tuple[CheckedClaim, ...]
    results: tuple[tuple[Any, Any], ...]
    escalations: tuple[Any, ...]
    rendered: tuple[tuple[int, str | None], ...]

    @classmethod
    def of(cls, check: TurnCheck, through: int) -> Adopted:
        """``check``'s verification of the beats up to ``through`` (``verify_to`` ran)."""
        verifier = check.verifier
        checked = tuple(
            c for c in check.checked if c.claim.beat is not None and c.claim.beat <= through
        )
        if verifier is None:
            return cls(through, checked, (), (), ())
        results = tuple(
            (ref, r) for ref, r in verifier.results if ref.beat is not None and ref.beat <= through
        )
        ids = {ref.claim_id for ref, _ in results if ref.claim_id}
        return cls(
            through,
            checked,
            results,
            tuple(e for e in verifier.escalations if e.claim_id in ids),
            tuple(
                (id(r), verifier.rendered[id(r)]) for _, r in results if id(r) in verifier.rendered
            ),
        )


class _TailGated(Exception):
    """#1176: the output gate asked for a regeneration of a render whose streamed lead was
    delivered: the render is not regenerated; its violating tail beats are repaired."""


class _TailInvalid(Exception):
    """#1176: a streamed render whose lead was delivered is about to be retried (its reply
    failed validation): the retry is not made; its tail is validated beat by beat."""


def gate_flags(
    beats: Sequence[TurnBeat],
    fixed: frozenset[int],
    policies: Sequence[Any],
    operation_id: str,
) -> dict[int, list[CheckedClaim]]:
    """#1176 (ADR-261 decision 3): the beats of a draft the output gate rejected after a
    streamed delivery that its deterministic output policies reject (``fixed``, the delivered
    ones, are never among them; a streamed render has no model-assisted policy), each with its
    violating sentences as claims for the repair ladder (verdict ``uncertain``, no proposition:
    the ladder's narrowing drops them, a regeneration is told not to assert what the beat could
    not support, and every candidate passes the output gate). A beat that violates only as a
    whole is flagged whole; when no beat violates on its own (the joined draft did), every one
    after the delivered beats is. Codes and spans only (invariant 3)."""
    found: dict[int, list[CheckedClaim]] = {}
    rest = [b for b in beats if b.beat > 1 and b.beat not in fixed and b.text]  # not the input
    for b in rest:
        if not deterministic_check(b.text, policies).violations:
            continue
        spans = [
            (start, end)
            for start, end in sentence_spans(b.text)
            if deterministic_check(b.text[start:end], policies).violations
        ] or [(0, len(b.text))]
        found[b.beat] = _gate_claims(b, spans, operation_id)
    if not found:
        found = {b.beat: _gate_claims(b, [(0, len(b.text))], operation_id) for b in rest}
    return found


def _gate_claims(
    beat: TurnBeat, spans: Sequence[tuple[int, int]], operation_id: str
) -> list[CheckedClaim]:
    return [
        CheckedClaim(
            claim=DetectedClaim(
                span=(beat.beat, start, end),
                layer="detector",
                category="extracted",
                channel=beat.kind,
                speaker=str(beat.character_id),
            ),
            result=VerifyResult(
                claim=None,
                verdict=Verdict(VerdictKind.UNCERTAIN),
                kind=VerdictKind.UNCERTAIN,
            ),
            claim_id=f"{operation_id}:gated:{beat.beat}:{n}",
        )
        for n, (start, end) in enumerate(spans)
    ]


async def repair_turn(
    db: AsyncEngine,
    models: ModelAccessLayer,
    story_id: str,
    read: TurnRead,
    rendered: Rendered,
    checked: Checked,
    *,
    operation_id: str,
    read_set: StructuredReadSet,
    configuration: StoryProfile,
    budget: TurnBudget,
    context: Any,
    render_ids: Sequence[str],
    fallback: FallbackLines,
    narrator_inputs: GenerationInputs,
    only: frozenset[int] | None = None,
    book: state_effects.Book | None = None,
    stage: TurnStage | None = None,
    follow_up_render: bool = False,
    before: Checked | None = None,
    copies: copy_check.Scope | None = None,
    copy_before: Checked | None = None,
    candidate_findings: Callable[[TurnBeat], list[CheckedClaim]] | None = None,
    fixed: frozenset[int] = frozenset(),
    flagged: Mapping[int, Sequence[CheckedClaim]] | None = None,
) -> Checked:
    """FR-REPAIR-1..4 and FR-VERIFY-12 over the turn's verified beats (#151): every rendered
    beat with a claim that ``needs_repair`` goes to ``orchestrator.repair.ladder``, in beat
    order, and what it accepts replaces the beat at its position (a dropped ``think`` or
    ``latent`` leaves the turn). The corrected beat's claims, canon requests, latent canon and
    mentions replace the rejected beat's (nothing from a rejected render canonizes); its
    salient spans are not read again. After the follow-up render, before any commit
    transaction; a story whose profile has the repair module off (``repair_on``), or a turn
    released as the safe fallback, is left as it is. ``only`` (#174): the beats to look at (a
    sequential turn's earlier primaries were repaired before the next rendered). #187: a
    candidate's State effects are dry-run again with the turn's other beats (``book``,
    ``stage``). #1014 (FR-REPAIR-5): each render has its own ``repair.max_attempts``: the
    narrator's beats are one render, the follow-up's another when ``follow_up_render`` (a turn
    with several primaries; with one, the follow-up's narration shares the narrator's, #1043),
    the rest the calling primary's (with the reactions it narrates);
    then the drop rule runs over the whole of ``checked`` (``drop_fallbacks``), counting
    ``before``'s beats (a staged turn's intent, for its outcome step). #1013 (FR-MULTI-8,11):
    with ``copies`` (a turn with several primaries) each beat, in beat order and just before
    its own repair, is also checked for a sentence another speaker already said
    (``copies.find`` over ``copy_before``'s beats, the earlier renders', and ``checked``'s
    beats before it, as repaired so far), and so is every repair candidate; a copied beat goes
    to the ladder with its other violations (a deceptive or joking ``say`` too), or, with the
    repair module off, is dropped (``ladder.copy_dropped``). #1035: ``candidate_findings`` (a
    staged turn's outcome step: its sentences asserting an unsettled change) is checked again
    over every repair candidate, so a regeneration repeating the claim is rejected. ``fixed``
    (#1112; ADR-243): a progressive turn's delivered beats, which the drop rule never drops.
    ``flagged`` (#1176): beats the output gate rejected after a streamed delivery
    (``gate_flags``), each with its violating sentences as claims: they go to the ladder with
    their other violations, whatever the beat's intent."""
    if rendered.finish_reason == "fallback":
        return checked
    repairing = repair_on(configuration)
    if not repairing and copies is None:
        return checked

    def copy_claims(beat: TurnBeat) -> list[CheckedClaim]:
        """#1013: ``beat``'s copied sentences, as checked claims."""
        if copies is None:
            return []
        earlier = [] if copy_before is None else [*copy_before.beats]
        results = [*checked.repairs, *(() if copy_before is None else copy_before.repairs)]
        exempt = {*copies.exempt, *(r.original.beat for r in results if r.fallback)}
        pool = {b.beat: b for b in (*earlier, *checked.beats)}
        found = copy_check.find(beat, pool.values(), player=copies.player, exempt=exempt)
        return copy_check.claims_of(found, beat, operation_id)

    def violations_of(beat: TurnBeat) -> list[CheckedClaim]:
        copied = [*copy_claims(beat), *(() if flagged is None else flagged.get(beat.beat, ()))]
        if not repairing:
            return copied
        if (
            beat.kind == SAY
            and beat.intent in UNREPAIRED_INTENTS
            and not _hallucinated(checked, beat)
        ):
            return copied  # #1013: a deceptive or joking say is still checked for a copy
        return [*_violations(checked, beat), *copied]

    numbers = sorted(
        b.beat
        for b in checked.beats
        if b.beat > 1
        and (only is None or b.beat in only)
        # #180: the co_author player's narration is checked by its own rules, never repaired.
        and not authority_rules.is_narrated(b)
    )
    if not repairing:
        # #1013: the repair module off: a copied beat is dropped, every other one stands.
        for number in numbers:
            current = next((b for b in checked.beats if b.beat == number), None)
            copied = [] if current is None else copy_claims(current)
            if current is not None and copied:
                dropped = repair_ladder.copy_dropped(current, copied)
                _merge_repair(checked, dropped)
                checked.degradation += dropped.degradation
        return checked
    settings = configuration.settings
    sketches = dict(rendered.sketches)
    claims_made = [len(checked.checked)]

    async def recheck(
        beat: TurnBeat, chosen: Sequence[PropositionSketch], backstop: bool, rung: int
    ) -> Any:
        own = {
            f"staged:{r.claim_id}" for r in checked.requests if r.beat == beat.beat and r.claim_id
        }
        found = await check_turn(
            db,
            models,
            story_id,
            read,
            Rendered(
                beats=[beat], sketches={beat.beat: list(chosen)}, introductions=[], retrievals=[]
            ),
            say=None,
            do=None,
            operation_id=operation_id,
            read_set=read_set,
            configuration=configuration,
            budget=budget,
            staged_before=[r for r in checked.staged if r.fact_id not in own],
            first_claim=claims_made[0],
            with_salience=False,
            backstop=backstop,
            answers_from=(checked.verifier, checked.follow_up_verifier),
            introductions=checked.introductions,
        )
        claims_made[0] += len(found.checked)
        if found.verifier is not None:
            checked.repair_verifiers.append((rung, found.verifier))
        (made,) = found.beats
        # #1013: a candidate that copies another speaker's line is rejected like any failure.
        found.checked += copy_claims(made)
        if candidate_findings is not None:
            found.checked += candidate_findings(made)
        if book is not None and book.on:
            # #187: the candidate's effects, folded with the turn's other beats'; #188: an
            # effect a repair adds stays under the turn's caps too (rewritten down to them).
            others = [b for b in checked.beats if b.beat != made.beat]
            made = next(
                b for b in state_effects.cap(book, [*others, made], stage)[0] if b.beat == made.beat
            )
            extra = state_effects.findings(
                book, [*others, made], stage, only=frozenset({made.beat}), claims=found.checked
            )
            found.checked += state_effects.claims_of(extra, [made], operation_id)
            found.checked = state_effects.covered(found.checked, [made], book)
            found.checked = state_effects.folded(found.checked, [*others, made], book, stage)
        return Recheck(
            beat=made,
            claims=found.checked,
            degradation=[step for step, _ in found.degradation],
            value=found,
        )

    def inputs_of(beat: TurnBeat) -> GenerationInputs | None:
        if beat.narrator or beat.kind == NARRATION:
            return rendered.narrator_inputs or narrator_inputs
        return rendered.character_inputs

    def render_of(beat: TurnBeat) -> str:
        return render_key(beat, checked.follow_up_beats if follow_up_render else frozenset())

    async def output_ok(text: str) -> bool:
        return await output_passes(models, [text], context, budget=budget, render_ids=render_ids)

    policies = output_policies(context, render_ids)
    ladder: RepairLadder | None = None
    for number in numbers:
        beat = next((b for b in checked.beats if b.beat == number), None)
        violations = [] if beat is None else violations_of(beat)
        if beat is None or not violations:
            continue
        if ladder is None:
            async with db.connect() as conn:
                detection = DetectionConfig.of(settings, await read_section(conn, VerifySettings))
            ladder = RepairLadder(
                db,
                models,
                story_id,
                turn=read.turn,
                read_set=read_set,
                max_attempts=settings.repair.max_attempts,
                recheck=recheck,
                output_ok=output_ok,
                fallback=fallback,
                inputs_of=inputs_of,
                sketches_of=sketches,
                params=render_params(
                    ModelParams(temperature=read.resolved.temperature, top_p=read.resolved.top_p),
                    read.resolved.max_tokens,
                ),
                extraction_calls=1 if detection.extraction_on else 0,
                check_calls=regeneration_cost(policies) - 1,
                render_of=render_of,
                cast_names=read.names,
                name_words=read.name_words,
                introduced=checked.introductions.names,
            )
        result = await ladder.run(beat, violations, budget)
        _merge_repair(checked, result)
        checked.degradation += result.degradation
    if ladder is None:
        drop_fallbacks(checked, stage, before, fixed)
        return checked
    regenerated = set(ladder.regenerated)
    for render in ladder.renders:
        checked.repair_renders.append(render in regenerated)
        count_repair_render(render in regenerated)
    drop_fallbacks(checked, stage, before, fixed)
    return checked


CHARACTER_RENDER = "character"
FOLLOW_UP_RENDER = "follow_up"
"""#1014: the render keys ``repair_turn`` gives the ladder (with ``ladder.NARRATOR_RENDER``)."""


def render_key(beat: TurnBeat, follow_up: frozenset[int] = frozenset()) -> str:
    """#1014 (FR-REPAIR-5): the render a beat came from within one ``repair_turn`` call, each
    with its own ``repair.max_attempts``: ``follow_up`` for a beat of ``follow_up`` (the
    follow-up render's beats, given only when it is its own render), the narrator's for a
    narrator beat, else the calling primary's (with the reactions it narrates)."""
    if beat.beat in follow_up:
        return FOLLOW_UP_RENDER
    if beat.narrator or beat.kind == NARRATION:
        return NARRATOR_REPAIR
    return CHARACTER_RENDER


def drop_fallbacks(
    checked: Checked,
    stage: TurnStage | None = None,
    before: Checked | None = None,
    fixed: frozenset[int] = frozenset(),
) -> None:
    """#1014 (FR-REPAIR-5): the drop rule over ``checked`` (``ladder.drop_plan``; ``before``'s
    beats and repairs counted, never dropped): each fallback line whose speaker has a real line
    in the turn, or already keeps one fallback line, leaves the turn (and the turn's stage, when
    it was staged), reported ``repair_dropped``. The flat ``degradation`` keeps
    ``safe_fallback`` only while a repair still reports it. ``fixed`` (#1112, ADR-236; ADR-243):
    a progressive turn's delivered beats in ``checked`` (its committed speaker stages'),
    counted like ``before``'s, never dropped; a settled part held back for its fallback line
    (``holds_fallback``) is not delivered, so a later line of the same speaker drops it."""
    earlier = [] if before is None else [*before.beats]
    earlier_results = [] if before is None else [*before.repairs]
    beats, results = list(checked.beats), list(checked.repairs)
    if fixed:
        earlier += [b for b in beats if b.beat in fixed]
        earlier_results += [r for r in results if r.original.beat in fixed]
        beats = [b for b in beats if b.beat not in fixed]
        results = [r for r in results if r.original.beat not in fixed]
    plan = drop_plan(beats, results, earlier=earlier, earlier_results=earlier_results)
    for result, cause in plan:
        result.drop(cause)
    _remove_dropped(checked, stage, {r.original.beat: cause for r, cause in plan})


def _remove_dropped(checked: Checked, stage: TurnStage | None, causes: Mapping[int, str]) -> None:
    """#1014: the beats ``causes`` names (fallback lines the drop rule removed, each with its
    cause) leave ``checked`` and ``stage``, each cause reported ``repair_dropped`` once; the
    flat ``safe_fallback`` stays only while a repair still reports it."""
    if not causes:
        return
    for number, cause in causes.items():
        _drop_beats(checked, {number})
        if stage is not None and stage.get(number) is not None:
            stage.drop(number)
        if (REPAIR_DROPPED, cause) not in checked.degradation:
            checked.degradation.append((REPAIR_DROPPED, cause))
    fallback = (REPAIR_FALLBACK, REPAIR)
    if not any(fallback in r.degradation for r in checked.repairs):
        checked.degradation = [d for d in checked.degradation if d != fallback]


def holds_fallback(checked: Checked, delivered: Iterable[int]) -> bool:
    """ADR-243 (FR-REPAIR-5 in a progressive turn): whether ``checked`` keeps a safe fallback
    line outside ``delivered`` (the beats its committed speaker stages hold), which a later
    line of the same speaker would still drop: the settled part that holds it is not
    committed or delivered until that is decided."""
    done = set(delivered)
    present = {b.beat for b in checked.beats}
    return any(
        r.fallback and r.drop_cause is None and r.original.beat in present - done
        for r in checked.repairs
    )


def without_dropped(checked: Checked, stage: TurnStage | None, live: Iterable[int]) -> None:
    """ADR-243: a held part's kept state (``checked``, ``stage``: as it settled) without the
    fallback lines the drop rule removed from the turn since (its beats not in ``live``, the
    turn's beats now), so a regeneration from the stage it commits as starts from what was
    committed. The repairs are the turn's own (``drop`` already marked them)."""
    now = set(live)
    causes = {r.original.beat: r.drop_cause for r in checked.repairs if r.drop_cause is not None}
    _remove_dropped(
        checked,
        stage,
        {b.beat: causes[b.beat] for b in checked.beats if b.beat not in now and b.beat in causes},
    )


async def _restamped(
    conn: AsyncConnection,
    op: Operation,
    requests: Sequence[CanonRequest],
    timing: TurnTiming,
    registry: Registry,
) -> list[CanonRequest]:
    """#194 (FR-CLOCK-17): each request's claim restamped at its beat's step's start
    (``core.world_clock.timing.restamp``), a fluent's held to the next step's start; in the
    commit, inside the turn's time scope (``world_clock.turn_scope``)."""
    assert op.story_id is not None  # noqa: S101 - a structured turn's operation
    assert op.narrative_turn is not None  # noqa: S101 - placed by the commit
    turn, variant = int(op.narrative_turn), int(op.turn_variant or 0)
    basis = await world_clock.time_basis(conn, op.story_id)
    now = basis.at(Position(turn, variant))
    found = []
    for request in requests:
        if request.beat is None or request.anchors_clock:
            found.append(request)
            continue
        step = step_of(request.beat, op.operation_id)
        start = basis.at(Position(turn, variant, 0, request.beat, step))
        following = timing.next_start(request.beat, step)
        predicate = registry.get(request.claim.predicate_id)
        stamped = restamp(
            request.claim.valid_time,
            now=now,
            start=start,
            next_start=None if following is None else now + following - timing.turn_start,
            durative=predicate is not None and predicate.temporal_kind is TemporalKind.FLUENT,
        )
        if stamped == request.claim.valid_time:
            found.append(request)
        else:
            found.append(
                replace(request, claim=request.claim.model_copy(update={"valid_time": stamped}))
            )
    return found


def canon_requests(checked: Checked, requests: Sequence[CanonRequest]) -> list[CanonRequest]:
    """The turn's canon requests, each with the minted places and objects its claim names
    (#479: ``introduces``; ``core.canon.canonize`` creates each at its first canonized
    mention). A minted id no request names is never created."""
    return [
        replace(r, introduces=checked.introductions.introduces(r.claim)) if not r.introduces else r
        for r in requests
    ]


def _drop_beats(checked: Checked, numbers: set[int]) -> None:
    """#196 (FR-CLOCK-16): ``numbers`` leave the turn with everything they carried (their
    claims, canon requests, latent canon, mentions and salience): beats a due event's stop
    placed past the cutoff."""
    checked.beats = [b for b in checked.beats if b.beat not in numbers]
    checked.checked = [c for c in checked.checked if c.claim.beat not in numbers]
    checked.requests = [r for r in checked.requests if r.beat not in numbers]
    checked.latent = [(b, c) for b, c in checked.latent if b.beat not in numbers]
    for number in numbers:
        checked.mentions.pop(number, None)
    checked.salient = [x for x in checked.salient if x[0].index not in numbers]


def _merge_repair(checked: Checked, result: RepairResult) -> None:
    """Lay ``result`` over ``checked``: the accepted beat at the original's position with its
    claims, canon requests, latent canon and mentions; the rejected beat's gone."""
    number = result.original.beat
    found: Checked | None = None if result.recheck is None else result.recheck.value
    accepted = result.beat
    if accepted is not None and found is not None:
        (made,) = found.beats
        accepted = replace(made, repaired_from=accepted.repaired_from)
    if accepted is not None and accepted.illustrate is None:
        # #265: a repaired beat keeps the illustration point its render marked.
        accepted = replace(accepted, illustrate=result.original.illustrate)
    beats: list[TurnBeat] = []
    for b in checked.beats:
        if b.beat != number:
            beats.append(b)
        elif accepted is not None:
            beats.append(accepted)
    checked.beats = beats
    checked.checked = [c for c in checked.checked if c.claim.beat != number]
    checked.requests = [r for r in checked.requests if r.beat != number]
    checked.latent = [(b, c) for b, c in checked.latent if b.beat != number]
    checked.mentions.pop(number, None)
    checked.salient = [s for s in checked.salient if s[0].index != number]
    if found is not None and accepted is not None:
        checked.checked += found.checked
        checked.requests += [r for r in found.requests if not result.restates(r.claim)]
        checked.latent += [(accepted, c) for _, c in found.latent]
        if number in found.mentions:
            checked.mentions[number] = found.mentions[number]
        checked.degradation += [d for d in found.degradation if d not in checked.degradation]
    checked.repairs.append(result)


def _repair_events(checked: Checked) -> list[tuple[str, Any]]:
    """The audit records of the turn's repairs (FR-REPAIR-3, FR-STORE-25): for each repaired
    beat, its ``verify_verdict`` (the verdicts that sent it to the ladder) and a
    ``render_rejected`` per rejected text, in beat order."""
    found: list[tuple[str, Any]] = []
    for result in checked.repairs:
        found.append(
            (
                "verify_verdict",
                VerifyVerdict(
                    beat=result.original.beat,
                    verdicts=tuple(
                        r.as_payload(c.claim_id) for c in result.violations if (r := c.result)
                    ),
                ),
            )
        )
        found += [("render_rejected", r.event()) for r in result.rejected]
    return found


def repair_totals(checked: Checked) -> dict[str, int]:
    """#1014: ``turn_report.repair``: the renders that ran the ladder, those that ran a
    regeneration, the regenerations, the fallback lines committed (after the drop rule) and
    the fallback lines it dropped."""
    return {
        "renders": len(checked.repair_renders),
        "renders_regenerated": sum(checked.repair_renders),
        "regenerations": sum(r.attempts for r in checked.repairs),
        "fallbacks": sum(1 for r in checked.repairs if r.fallback and r.drop_cause is None),
        "dropped": sum(1 for r in checked.repairs if r.drop_cause is not None),
    }


def count_repairs(checked: Checked) -> None:
    """``epistrel_repairs_total``: one count per repaired claim of the turn, at its report
    (``write_report``, or a failed settlement's ``unsettled_report``, #1147)."""
    for repaired in checked.repairs:
        count_repair(
            repaired.rung, repaired.repair_class.value, dropped=repaired.drop_cause is not None
        )


def repairs_report(checked: Checked) -> list[dict[str, Any]]:
    """``turn_report.repairs``: one entry per repaired claim (ids, codes and counts)."""
    return [entry for result in checked.repairs for entry in result.report()]


# -- perception routing (#161) ------------------------------------------------------------------

QUALIFIER_REPAIR = "perception_qualifier"
"""The ``render_rejected`` constraint kind of a dropped perception qualifier (#161)."""


async def _place_ids(conn: AsyncConnection, story_id: str) -> dict[str, str]:
    """The story's places by case-folded name (a narration's ``location`` may name one)."""
    found = await conn.execute(
        select(entities.c.id, entities.c.canonical_name).where(
            entities.c.story_id == story_id, entities.c.kind == "place"
        )
    )
    return {str(r.canonical_name).casefold(): str(r.id) for r in found}


def _route_beat(
    beat: TurnBeat, qualifiers: perception.Qualifiers | None = None
) -> perception.RouteBeat:
    return perception.RouteBeat(
        kind=beat.kind,
        beat=beat.beat,
        actor=None if beat.kind == NARRATION else beat.character_id,
        qualifiers=beat.qualifiers if qualifiers is None else qualifiers,
        # #164: what a ``do`` or a narration states, observed by its content perceivers.
        claims=tuple(c.proposition for c in beat.claims if c.proposition is not None)
        if beat.kind in (DO, NARRATION)
        else (),
    )


async def validate_perception(
    db: AsyncEngine,
    story_id: str,
    read: TurnRead,
    checked: Checked,
    settings: ProfileSettings,
    *,
    earlier: Sequence[TurnBeat] = (),
    fixed: frozenset[int] = frozenset(),
) -> Checked:
    """The rendered beats' perception qualifiers validated before staging (FR-TURN-13; #161):
    at perception ``full``, each beat's qualifiers against the scene at the turn's start
    (``core.epistemic.perception.validate_qualifiers``; a narration's ``location`` named by a
    place's name is resolved to its id). A qualifier that cannot be honored is dropped (#151's
    rung 1: the beat stands with ``repaired_from`` ``(1, cosmetic)``, its text unchanged, and
    the beat as rendered is staged as ``render_rejected``); below ``full`` the qualifiers are
    ignored and kept as declared. #1112 (ADR-236): a progressive turn validates each primary's
    beats at its settle, after the topology ``earlier`` (the settled beats before them)
    declares, and leaves its settled beats (``fixed``) as they settled."""
    if scene_loader.level_of(settings) != perception.FULL:
        return checked
    if all(b.qualifiers.empty or b.beat in fixed for b in checked.beats):
        return checked
    async with db.connect() as conn:
        state = await scene_loader.load_scene_state(conn, story_id, read.turn)
        places = await _place_ids(conn, story_id)
    for beat in sorted(earlier, key=lambda b: b.beat):
        state = _declared_topology(state, beat)
    beats: list[TurnBeat] = []
    for beat in sorted(checked.beats, key=lambda b: b.beat):
        q = beat.qualifiers
        if q.empty or beat.beat in fixed:
            beats.append(beat)
        else:
            if q.location is not None and q.location not in state.places:
                q = replace(q, location=places.get(q.location.casefold(), q.location))
            valid, repairs = perception.validate_qualifiers(_route_beat(beat, q), state)
            if repairs:
                checked.qualifier_rejected.append((beat, repairs))
                checked.perception_repairs.extend(repairs)
                beats.append(
                    replace(
                        beat, qualifiers=valid, repaired_from=beat.repaired_from or (1, "cosmetic")
                    )
                )
            else:
                beats.append(replace(beat, qualifiers=q))
        state = _declared_topology(state, beat)
    order = {b.beat: n for n, b in enumerate(checked.beats)}
    checked.beats = sorted(beats, key=lambda b: order[b.beat])
    return checked


def _declared_topology(state: perception.SceneState, beat: TurnBeat) -> perception.SceneState:
    """``state`` with the channels and barriers ``beat`` declares, its uncontradicted claims
    only (``core.epistemic.perception.with_declared``; #161)."""
    return perception.with_declared(
        state, [c.proposition for c in beat.declared if c.verdict != "contradicted"]
    )


def _qualifier_events(checked: Checked) -> list[tuple[str, Any]]:
    """The ``render_rejected`` audit record of each beat whose qualifiers were repaired (#161):
    the beat as rendered (attempt 0, rung 1), with one constraint per dropped qualifier."""
    return [
        (
            "render_rejected",
            RenderRejected(
                beat=beat.beat,
                attempt=0,
                rung=1,
                text=beat.text,
                constraints=tuple(
                    {
                        **{k: v for k, v in repair.report().items() if k != "kind"},
                        "kind": QUALIFIER_REPAIR,
                        "qualifier": repair.kind,
                    }
                    for repair in repairs
                ),
            ),
        )
        for beat, repairs in checked.qualifier_rejected
    ]


def observes_input_acts(settings: ProfileSettings) -> bool:
    """#523: whether a turn reads the player's ``do`` for what it shows its witnesses: under
    per-character partitions (only partitions observe) with extraction run on every beat
    (``verification.extraction_mode = always`` at ``extraction`` or above)."""
    return (
        settings.pipeline == "structured"
        and module_on(settings, belief_transitions.PARTITIONS_MODULE)
        and settings.verification.level in ("extraction", "entailment")
        and settings.verification.extraction_mode == "always"
    )


async def read_input_acts(
    db: AsyncEngine,
    models: ModelAccessLayer,
    story_id: str,
    read: TurnRead,
    *,
    do: str | None,
    settings: ProfileSettings,
    budget: TurnBudget,
) -> list[Any]:
    """#523: what the player's ``do`` shows its witnesses, read by one extraction call
    (``observes_input_acts``): the propositions about the actor, routed to observation with the
    input's ``do``, never verified or canonized (the player's own act, FR-RESP-11). Optional
    work (``INPUT_ACTS``), after the modeling and testimony; unfunded, nothing is read."""
    if not do or not observes_input_acts(settings):
        return []
    held = budget.held
    if not budget.try_optional(INPUT_ACTS, 1):
        return []
    try:
        async with db.begin() as conn:
            config = DetectionConfig.of(settings, await read_section(conn, VerifySettings))
            speaker = PLAYER if read.actor.id == read.player_id else read.actor.id
            env = await extraction.load_env(
                conn,
                story_id,
                StructuredReadSet(),
                position=(read.turn, 0),
                speakers=[speaker],
                config=config,
                addressed=read.actor.id,
            )
            detector = ClaimDetector(
                config,
                env,
                models=models,
                budget=budget,
                routes=routes_of(settings),
                scene_context=SceneContext(
                    present_entities=list(read.present)[:100], last_beats=list(read.last_beats)
                ),
                conn=conn,
                story_id=story_id,
            )
            acts = await detector.input_acts(
                DetectBeat(1, DO, do, speaker, input=True), (read.turn, 0)
            )
    finally:
        budget.release_to(held)
    return [
        c.proposition
        for c in acts
        if c.proposition is not None and c.proposition.subject_id == read.actor.id
    ]


def input_act_claims(checked: Checked, actor: str) -> tuple[Any, ...]:
    """#523: the propositions the player's ``do`` states about the actor: what detection found
    on the input's ``do`` and what extraction read there (``Checked.input_acts``)."""
    detected = [
        c.claim.proposition
        for c in checked.checked
        if c.claim.beat == 1
        and c.claim.channel == DO
        and c.claim.proposition is not None
        and c.claim.proposition.subject_id == actor
    ]
    found: list[Any] = []
    seen: set[tuple[Any, ...]] = set()
    for proposition in (*detected, *checked.input_acts):
        key = (*proposition.normalized_key(), proposition.polarity.value)
        if key not in seen:
            seen.add(key)
            found.append(proposition)
    return tuple(found)


def _routed_beats(
    checked: Checked,
    read: TurnRead,
    *,
    say: str | None,
    do: str | None,
    ids: Mapping[int, str],
    moves: scene_loader.Moves,
    participants: Mapping[int, tuple[str, ...]] | None = None,
    input_qualifiers: perception.Qualifiers | None = None,
) -> list[perception.RouteBeat]:
    """The turn's beats as routing takes them (#161): the player's ``say`` and ``do`` (beat 1)
    and every rendered beat, each with the episodic writer's beat as its ``source`` (a ``latent``
    has none: it goes to canon) and its sound (an audible ``do``); each beat number's committed
    moves ride on its last beat."""
    found: list[perception.RouteBeat] = []
    input_id = ids.get(1)
    mentions = checked.mentions.get(1, ())
    extra = participants or {}
    for kind, text in ((SAY, say), (DO, do)):
        if text and input_id is not None:
            event_type, found_parts = beat_occasion(text, mentions)
            found.append(
                perception.RouteBeat(
                    kind=cast(perception.RouteKind, kind),
                    beat=1,
                    actor=read.actor.id,
                    # #523: the player's act, observed by its content perceivers.
                    claims=input_act_claims(checked, read.actor.id) if kind == DO else (),
                    # #177: the player's whisper qualifies the input's ``say``.
                    qualifiers=input_qualifiers
                    if kind == SAY and input_qualifiers is not None
                    else perception.Qualifiers(),
                    sound=perception.sound_of(text) if kind == DO else None,
                    source=records.Beat(
                        cast(records.BeatKind, kind),
                        text,
                        input_id,
                        beat=1,
                        character_id=read.actor.id,
                        provenance=RecordProvenance.PLAYER,
                        event_type=event_type,
                        participants=_participants(
                            (*found_parts, *extra.get(1, ())), read.actor.id
                        ),
                    ),
                )
            )
    for beat in checked.beats:
        event_id = ids.get(beat.beat)
        if event_id is None:
            continue
        routed = _route_beat(beat)
        if beat.kind == LATENT:
            found.append(replace(routed, actor=None if beat.narrator else beat.character_id))
            continue
        event_type, found_parts = beat_occasion(beat.text, checked.mentions.get(beat.beat, ()))
        found_parts = (*found_parts, *extra.get(beat.beat, ()))
        actor = routed.actor
        found.append(
            replace(
                routed,
                sound=perception.sound_of(beat.text) if beat.kind == DO else None,
                source=records.Beat(
                    beat.kind,
                    beat.text,
                    event_id,
                    beat=beat.beat,
                    character_id=actor,
                    provenance=RecordProvenance.DIRECTOR
                    if beat.kind == NARRATION
                    else RecordProvenance.RENDER,
                    event_type=event_type,
                    participants=_participants(found_parts, beat.character_id),
                    narrated=beat.narrated_by is not None,
                ),
            )
        )
    for index, routed in enumerate(found):
        last = index == len(found) - 1 or found[index + 1].beat != routed.beat
        if last and moves.get(routed.beat):
            found[index] = replace(routed, moves=moves[routed.beat])
    return found


async def model_committed(
    conn: AsyncConnection,
    op: Operation,
    read: TurnRead,
    rendered: Rendered,
    checked: Checked,
    *,
    level: perception.Level,
    settings: ProfileSettings,
    fixed: dict[str, Any],
) -> tuple[list[tuple[str, str]], dict[int, tuple[str, ...]]]:
    """The turn's modeling in its commit step (#163; ``core.epistemic.modeling``), before
    routing: every planned entity modeled (``model_all``: its row, entity, events) with its age
    and its place in the scene (``write_character_facts``), and every character the renders
    introduced recorded as modeled (salience). Answers the characters joining the routed scene
    (with its location) and, by beat, the new characters each triggering beat involves; sets
    ``fixed["modeling"]`` (``turn_report.modeling``) and counts
    ``epistrel_characters_modeled_total{trigger}``."""
    plan = checked.modeling
    if plan is None or not char_modeling.modeling_on(settings):
        return [], {}
    introduced = await char_modeling.record_introduced(
        conn, op, [(i.character_id, i.beat) for i in rendered.introductions]
    )
    made = await char_modeling.model_all(
        conn,
        op,
        plan.ready,
        allow_new_arrivals=read.allow_new_arrivals,
        base_revision=op.base_revision,
    )
    everyone = [*introduced, *made]
    location: str | None = None
    if everyone and level != perception.NONE and op.story_id is not None:
        state, _ = await scene_loader.load_scene(conn, op.story_id, read.turn)
        location = state.location
    await write_character_facts(
        conn,
        op,
        [
            *((m.character_id, None, m.beat) for m in introduced),
            *((m.character_id, m.age, m.beat) for m in made),
        ],
        location=location,
    )
    for m in everyone:
        CHARACTERS_MODELED.labels(trigger=m.trigger).inc()
    fixed["modeling"] = plan.report(everyone)
    joined = [(m.character_id, location) for m in everyone] if location is not None else []
    participants: dict[int, tuple[str, ...]] = {}
    for m in everyone:
        participants[m.beat] = (*participants.get(m.beat, ()), m.character_id)
    return joined, participants


async def route_committed(
    conn: AsyncConnection,
    op: Operation,
    checked: Checked,
    read: TurnRead,
    *,
    say: str | None,
    do: str | None,
    ids: Mapping[int, str],
    level: perception.Level,
    settings: ProfileSettings,
    routed: list[perception.PerceptionResult] | None = None,
    joined: Sequence[tuple[str, str]] = (),
    participants: Mapping[int, tuple[str, ...]] | None = None,
    mode: str = perception.SEQUENTIAL,
    input_qualifiers: perception.Qualifiers | None = None,
) -> dict[str, Any]:
    """Route the committed turn (#161), in its commit step after canon (so the moves the turn
    committed are in #137's placement projection): every beat through
    ``core.epistemic.perception.route_turn`` against the scene at the turn's start under
    ``level``, the results handed to ``PERCEPTION_SINKS`` (the memory sink writes one memory
    per perceiver). A ``latent`` that declared nothing normalizable keeps its shared
    ``objective`` memory. Answers ``turn_report.perception``: the level, the beats routed and
    every qualifier repaired (before staging, and any the commit-time scene no longer
    supports), each counted in ``epistrel_perception_repairs_total``. ``mode`` (#175): a
    ``simultaneous`` turn's beats all route against the starting placements."""
    story_id = op.story_id
    assert story_id is not None  # noqa: S101 - a turn belongs to a story
    state, moves = await scene_loader.load_scene(conn, story_id, read.turn)
    if joined:
        # #163: a character the turn modeled joins the scene from the turn's start.
        state = replace(state.moved(joined), characters=state.characters | {c for c, _ in joined})
    results = perception.route_turn(
        _routed_beats(
            checked,
            read,
            say=say,
            do=do,
            ids=ids,
            moves=moves,
            participants=participants or {},
            input_qualifiers=input_qualifiers,
        ),
        state,
        level,
        mode=mode,
    )
    await perception.deliver(conn, op, results)
    if routed is not None:
        routed.extend(results)
    leftovers = [
        b
        for b in _episodic(checked, read, say=None, do=None, ids=ids)
        if b.kind == NARRATION and b.character_id is None and _is_latent(checked, b.beat)
    ]
    if leftovers:
        await records.write_episodic(conn, op, leftovers, settings=settings)
    repairs = [*checked.perception_repairs, *(r for res in results for r in res.repairs)]
    for repair in repairs:
        count_perception_repair(repair.reason)
    return {
        "level": level,
        "routed": len(results),
        "qualifiers_repaired": [r.report() for r in repairs],
        # #607: what each beat's routing decided, as applied now (no beat text).
        "trace": _perception_trace(results, state.characters),
    }


def _perception_trace(
    results: Sequence[perception.PerceptionResult], present: Iterable[str]
) -> list[dict[str, Any]]:
    """#607: each routed beat's perceivers (fidelity, channel, envelope kind) and the scene's
    other characters (``unperceived``: fidelity ``none``)."""
    everyone = sorted(set(present))
    found: list[dict[str, Any]] = []
    for result in results:
        perceivers = [
            {
                "character_id": p.character_id,
                "fidelity": p.fidelity,
                "channel": p.channel,
                **({} if p.envelope is None else {"envelope": p.envelope.kind}),
            }
            for p in result.perceived
        ]
        seen = result.perceivers
        found.append(
            {
                "beat": result.beat.beat,
                "kind": result.beat.kind,
                "location": result.location,
                "perceivers": perceivers,
                "unperceived": [c for c in everyone if c not in seen],
            }
        )
    return found


def _hidden_latent(beat: TurnBeat) -> bool:
    """#169: a ``latent`` that commits a hidden fact: one declaring ``hidden``, or scoped to
    characters."""
    return beat.kind == LATENT and (
        beat.hidden is not None or beat.visibility.scope == "characters"
    )


async def hidden_committed(
    conn: AsyncConnection,
    op: Operation,
    checked: Checked,
    read: TurnRead,
    *,
    ids: Mapping[int, str],
    level: perception.Level,
    settings: ProfileSettings,
    registry: Any,
) -> list[hidden.HiddenCommit]:
    """The turn's hidden latents (#169, FR-COMMIT-4), in its commit under partitions: each
    normalized, uncontradicted proposition through ``core.commit.hidden.commit_hidden``, its
    noticers the declared ones (the scope's characters, else the rendering character) that
    perceive the beat (``perception.noticers`` over the scene at the turn's start)."""
    beats = {b.beat: b for b in checked.beats if _hidden_latent(b)}
    wanted = [(beats[b.beat], c) for b, c in checked.latent if b.beat in beats]
    if not wanted:
        return []
    story_id = str(op.story_id)
    state, _ = await scene_loader.load_scene(conn, story_id, read.turn)
    found: list[hidden.HiddenCommit] = []
    for beat, claim in wanted:
        if claim.proposition is None:  # pragma: no cover - checked.latent keeps normalized ones
            continue
        actor = None if beat.narrator else beat.character_id
        scoped = beat.visibility.characters or () if beat.visibility.scope == "characters" else ()
        candidates = tuple(beat.hidden or ()) or tuple(scoped) or ((actor,) if actor else ())
        routed = perception.RouteBeat(kind="latent", beat=beat.beat, actor=actor)
        found.append(
            await hidden.commit_hidden(
                conn,
                op,
                claim.proposition,
                noticers=perception.noticers(routed, state, candidates, level),
                observed="signal" if beat.observed == "signal" else "fact",
                event_id=ids.get(beat.beat),
                beat=beat.beat,
                provenance=RecordProvenance.DIRECTOR if beat.narrator else RecordProvenance.RENDER,
                recorded=beat.visibility,
                settings=settings,
                registry=registry,
            )
        )
    return found


async def identity_requests_of(
    conn: AsyncConnection,
    story_id: str,
    checked: Checked,
    kept: Sequence[CanonRequest],
    latent: Sequence[CanonRequest],
    *,
    partitioned: bool,
) -> tuple[list[CanonRequest], list[CanonRequest], list[CanonRequest], list[str]]:
    """#171 (FR-PROP-7): the turn's canon requests without its identity claims that commit
    elsewhere. A ``same_as`` between two of the story's characters is not committed (merging
    them is M7's amendment): an identity proposal is filed (``characters``) and its id
    reported. Under partitions a narration's ``same_as`` is set aside for
    ``identities_committed``. Answers the kept requests, the kept latent requests, the
    narrated identities and the refused proposals' ids."""
    pairs = {
        id(r): pair
        for r in (*kept, *latent)
        if (pair := identity_rules.pair_of(r.claim)) is not None
    }
    if not pairs:
        return list(kept), list(latent), [], []
    cast = await canon_facts.characters_among(
        conn, story_id, {e for pair in pairs.values() for e in pair}
    )
    narrated = {b.beat for b in checked.beats if b.kind == NARRATION}
    refused: list[str] = []
    narrated_requests: list[CanonRequest] = []

    def keep(requests: Sequence[CanonRequest]) -> list[CanonRequest]:
        out: list[CanonRequest] = []
        for request in requests:
            pair = pairs.get(id(request))
            if pair is not None and set(pair) <= cast:
                refused.append(pair[0] + ":" + pair[1])
                continue
            if pair is not None and partitioned and request.beat in narrated:
                narrated_requests.append(request)
                continue
            out.append(request)
        return out

    kept_out, latent_out = keep(kept), keep(latent)
    proposals: list[str] = []
    for key in dict.fromkeys(refused):
        a, b = key.split(":")
        proposals.append(await file_identity_proposal(conn, story_id, (a, b), reason="characters"))
    return kept_out, latent_out, narrated_requests, proposals


async def identities_committed(
    conn: AsyncConnection,
    op: Operation,
    checked: Checked,
    read: TurnRead,
    requests: Sequence[CanonRequest],
    *,
    ids: Mapping[int, str],
    level: perception.Level,
    settings: ProfileSettings,
    registry: Any,
) -> list[hidden.HiddenCommit]:
    """#171: each narrated ``same_as`` through ``core.commit.hidden.commit_identity``: its
    perceivers the characters where the narration happens (``perception.noticers`` over the
    scene at the turn's start: its declared ``location``, else the scene's; everyone at
    perception ``none``), its selves the characters it names."""
    if not requests:
        return []
    story_id = str(op.story_id)
    state, _ = await scene_loader.load_scene(conn, story_id, read.turn)
    beats = {b.beat: b for b in checked.beats if b.kind == NARRATION}
    found: list[hidden.HiddenCommit] = []
    for request in requests:
        beat = beats.get(request.beat or -1)
        pair = identity_rules.pair_of(request.claim)
        if beat is None or pair is None:  # pragma: no cover - identity_requests_of kept them
            continue
        routed = perception.RouteBeat(
            kind="narration", beat=beat.beat, actor=None, qualifiers=beat.qualifiers
        )
        found.append(
            await hidden.commit_identity(
                conn,
                op,
                request.claim,
                perceivers=perception.noticers(routed, state, state.characters, level),
                selves=sorted(set(pair) & set(state.characters)),
                event_id=ids.get(beat.beat),
                beat=beat.beat,
                provenance=request.provenance,
                settings=settings,
                registry=registry,
            )
        )
    return found


def _content_perceivers(results: Sequence[perception.PerceptionResult]) -> dict[int, set[str]]:
    """Each routed beat's content-fidelity perceivers (a partial eavesdrop is not content)."""
    found: dict[int, set[str]] = {}
    for result in results:
        found.setdefault(result.beat.beat, set()).update(
            p.character_id
            for p in result.perceived
            if p.fidelity == perception.CONTENT and p.partial_text is None
        )
    return found


async def reveals_committed(
    conn: AsyncConnection,
    op: Operation,
    checked: Checked,
    read: TurnRead,
    results: Sequence[perception.PerceptionResult],
    *,
    ids: Mapping[int, str],
    level: perception.Level,
    registry: Any,
) -> list[hidden.Reveal]:
    """The turn's reveals (#169): every rendered ``say`` (never a deceptive one) or ``do`` whose
    supported claims assert a hidden fact its actor reads, widened to the beat's content
    perceivers (``core.commit.hidden.reveal``; at perception ``none`` everyone in the scene).
    A narration's supported claims too (#546 for ``same_as``, #171 AC4; #566 for any
    predicate), the narrator reading every scope: a hidden fact a narration states where others
    perceive it widens like a say or a do reveal (scope only, ADR-167)."""
    content = _content_perceivers(results)
    everyone: frozenset[str] | None = None
    found: list[hidden.Reveal] = []
    for beat in checked.beats:
        narrated = beat.kind == NARRATION
        if not narrated and (
            beat.kind not in (SAY, DO) or beat.character_id is None or beat.narrator
        ):
            continue
        claims = [
            c.proposition
            for c in beat.claims
            if c.proposition is not None and c.verdict == "supported" and not c.attributed
        ]
        if not claims:
            continue
        perceivers: Sequence[str] | frozenset[str]
        if level == perception.NONE:
            if everyone is None:
                state, _ = await scene_loader.load_scene(conn, str(op.story_id), read.turn)
                everyone = state.characters
            perceivers = everyone
        else:
            perceivers = sorted(content.get(beat.beat, ()))
        found += await hidden.reveal(
            conn,
            op,
            claims,
            speaker=None if narrated else beat.character_id,
            perceivers=perceivers,
            beat=beat.beat,
            event_id=ids.get(beat.beat),
            intent=beat.intent if beat.kind == SAY else "unspecified",
            registry=registry,
        )
    return found


def agent_scope(
    results: Sequence[perception.PerceptionResult],
) -> Callable[[CheckedClaim], Visibility | None]:
    """#169 (FR-COMMIT-6,13): under partitions, a modeled character's ``do`` resolving a thunk
    about itself ("I knock") commits on its side: scoped to it and the beat's content
    perceivers (``None``: any other dependence, which stays ``objective``)."""
    content = _content_perceivers(results)

    def of(c: CheckedClaim) -> Visibility | None:
        claim = c.claim
        speaker = claim.speaker
        if claim.channel != DO or claim.beat is None or claim.beat not in content:
            return None
        if speaker in (None, PLAYER, NARRATOR) or claim.proposition is None:
            return None
        if claim.proposition.subject_id != speaker:
            return None
        return Visibility(
            scope="characters", characters=tuple({str(speaker), *content[claim.beat]})
        )

    return of


def _is_latent(checked: Checked, number: int | None) -> bool:
    return any(b.beat == number and b.kind == LATENT for b in checked.beats)


def _verify_passes(checked: Checked) -> list[yields.VerifyPass]:
    """The turn's verifiers as #155's verification passes: the renders' (the follow-up's
    included) and each repair re-check's."""
    found = [
        yields.VerifyPass(v, yields.RENDER)
        for v in (checked.verifier, *checked.more_verifiers, checked.follow_up_verifier)
        if v is not None
    ]
    found += [
        yields.VerifyPass(v, yields.repair_pass(rung)) for rung, v in checked.repair_verifiers
    ]
    return found


async def _raw_render_ids(
    conn: AsyncConnection, operation_id: str, ids: Mapping[int, str], checked: Checked
) -> list[str]:
    """``eval_hooks.raw_render_event_ids`` (#155): each rendered beat's event, and for a
    repaired beat its original text's ``render_rejected`` event (attempt 0)."""
    repaired = {r.original.beat for r in checked.repairs}
    found = [ids[b] for b in sorted(ids) if b > 1 and b not in repaired]
    if repaired:
        rejected = await conn.execute(
            select(events.c.id, events.c.payload).where(
                events.c.operation_id == operation_id, events.c.type == "render_rejected"
            )
        )
        found += sorted(
            str(r.id)
            for r in rejected
            if isinstance(r.payload, dict)
            and r.payload.get("attempt") == 0
            and r.payload.get("beat") in repaired
        )
    return found


# -- composition (#152) -----------------------------------------------------------------------


COMPOSITION_CAUSE = "composition"
POLISH_BUDGET_CAUSE = "budget"


def composition_detection_calls(
    configuration: StoryProfile, config: DetectionConfig, *, polish: bool = True
) -> int:
    """C: the composed message's detection calls, one when the polish pass is on and the
    story's verification runs the model layer (a deterministic assembly adds no new text, so
    the call is only ever spent on a polished message). ``polish=False`` (#1112: a progressive
    turn, never polished): none."""
    polishing = polish and configuration.settings.repair.polish.enabled
    return 1 if polishing and config.extraction_on else 0


def _composition_speaker(viewpoint: str, player_id: str | None) -> str:
    """Who the composed message is detected as: the viewpoint's character (``player`` for the
    player's own), ``narrator`` for ``omniscient``."""
    if is_omniscient(viewpoint):
        return NARRATOR
    character = viewpoint.split(":", 1)[1] if ":" in viewpoint else viewpoint
    return PLAYER if character == player_id else character


async def compose_turn(
    db: AsyncEngine,
    models: ModelAccessLayer,
    story_id: str,
    read: TurnRead,
    checked: Checked,
    *,
    viewpoint: str,
    operation_id: str,
    configuration: StoryProfile,
    budget: TurnBudget,
    context: Any,
    render_ids: Sequence[str],
    fallback: FallbackLines,
    reserved: bool,
    heard: Heard | None = None,
    outcome_check: Callable[[str], Sequence[tuple[int, int]]] | None = None,
    polish: bool = True,
) -> composing.Composition:
    """The turn's message for ``viewpoint`` (``orchestrator.compose.compose``) from its
    post-repair beats: the polish under #68's output gate and the final check, or the
    deterministic assembly (see the module docstring). ``heard`` (#177): the beats the
    viewpoint receives and those the audience filter withheld (``audience_of``). ``polish``
    (#1112, ADR-236): ``False`` for a progressive turn, whose message is the deterministic
    assembly of its delivered parts."""
    settings = configuration.settings
    routes = routes_of(settings)
    policies = output_policies(context, render_ids)
    plain = [p for p in policies if not isinstance(p.rule, ModelAssistedRule)]
    assisted = len(policies) - len(plain)
    speaker = _composition_speaker(viewpoint, read.player_id)
    async with db.connect() as conn:
        base_config = DetectionConfig.of(settings, await read_section(conn, VerifySettings))
    scene_context = SceneContext(
        present_entities=list(read.present)[:100], last_beats=list(read.last_beats)
    )

    async def detect(text: str, with_model: bool) -> tuple[DetectionOutcome, Registry]:
        # Under ``gated`` extraction the composed message still spends its reserved call; the
        # deterministic assembly is checked by layers (a) and (b) only.
        config = (
            replace(base_config, extraction_mode="always")
            if with_model
            else replace(base_config, level=DECLARED_LEVEL)
        )
        async with db.begin() as conn:
            env = await extraction.load_env(
                conn,
                story_id,
                StructuredReadSet(),
                position=(read.turn, 0),
                speakers=[speaker],
                config=config,
                addressed=read.actor.id,
            )
            # The message names the turn's places and objects by the beats' minted ids (#479),
            # and is scanned for the turn's private thoughts too (#172).
            env = replace(env, introductions=checked.introductions).with_private(
                _turn_thoughts(checked.beats)
            )
            if speaker == NARRATOR:
                # #484 (owner's option (a)): the turn's render characters are not the narrator's
                # "other character" on the composition path.
                env = replace(env, context_for=_composing(env.context_for, render_ids))
            detector = ClaimDetector(
                config,
                env,
                models=models,
                budget=budget,
                routes=routes,
                scene_context=scene_context,
                conn=conn,
                story_id=story_id,
            )
            outcome = await detector.message(
                text, (read.turn, 0), operation_id=operation_id, speaker=speaker
            )
            return outcome, detector.env.registry

    async def output_ok(text: str) -> bool:
        return await output_passes(models, [text], context, budget=budget, render_ids=render_ids)

    def deterministic_ok(text: str) -> bool:
        return not evaluate(text, plain, Target.TEXT_OUTPUT)

    safe = next(
        (t for _, t in fallback.candidates() if deterministic_ok(t)), fallback.candidates()[-1][1]
    )
    turn_beats_ = [b for b in checked.beats if b.beat > 1]
    shown = turn_beats_ if heard is None else heard.shown
    hidden = [] if is_omniscient(viewpoint) else [b for b in turn_beats_ if b.kind in PRIVATE_KINDS]
    composer = composing.Composer(
        models=models,
        inputs=GenerationInputs(
            rating_guidance=read.inputs.guidance,
            custom_instructions=read.inputs.instructions,
            player_input=PromptPlayer(name=read.actor.name),
        ),
        params=ModelParams(temperature=read.resolved.temperature, top_p=read.resolved.top_p),
        names=read.names,
        detect=detect,
        output_ok=output_ok,
        deterministic_ok=deterministic_ok,
        fallback_text=safe,
        polish_on=polish and settings.repair.polish.enabled,
        assisted_checks=assisted,
        detection_calls=composition_detection_calls(configuration, base_config, polish=polish),
        hidden=hidden,
        max_chars=length_chars(read.resolved.max_tokens),
        withheld=[] if heard is None else heard.withheld,
        outcome_check=outcome_check,
    )
    return await composing.compose(shown, viewpoint, budget, composer=composer, reserved=reserved)


def _composing(
    context_for: Callable[[str], Any], render_ids: Sequence[str]
) -> Callable[[str], Any]:
    """``context_for`` with the composed renders' characters on every context (#484)."""
    composed = frozenset(render_ids)

    def found(speaker: str) -> Any:
        return replace(context_for(speaker), composing=composed)

    return found


def _composition_degradation(composition: composing.Composition) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for step in composition.degradation:
        if step == composing.POLISH_SKIPPED_BUDGET:
            # NFR-PERF-7 step 1 (#156), beside #152's own label.
            found.append((planner.SKIP_POLISH, POLISH_BUDGET_CAUSE))
            found.append((step, POLISH_BUDGET_CAUSE))
        else:
            found.append((step, COMPOSITION_CAUSE))
    return found


def undetected_beats(checked: Checked) -> list[int]:
    """The turn's beats (the player's input included) with no detection record: none, ever
    (#156: a gated-off or level-off record counts; the pipeline refuses to commit otherwise)."""
    recorded = {
        b.beat
        for outcome in checked.outcomes
        for b in outcome.detection.beats
        if b.beat is not None
    }
    return sorted(b.beat for b in checked.beats if b.beat > 1 and b.beat not in recorded)


def _replaced_render(
    read: TurnRead, fallback: FallbackLines, policies: Sequence[Any], *, start: int = 2
) -> Rendered:
    """The render(s) a deadline left without their reserved extraction, replaced by one
    ``say`` of the rendering character: the first safe-fallback line the deterministic output
    policies pass (#68's lines; ``think``/``latent`` beats and introductions are dropped)."""
    plain = [p for p in policies if not isinstance(p.rule, ModelAssistedRule)]
    candidates = fallback.candidates()
    line = next(
        (t for _, t in candidates if not evaluate(t, plain, Target.TEXT_OUTPUT)), candidates[-1][1]
    )
    return Rendered(
        beats=[TurnBeat(kind="say", beat=start, text=line, character_id=read.character.id)],
        sketches={},
        introductions=[],
        retrievals=[],
        finish_reason="fallback",
    )


# -- a sequential turn's renders (#174) ----------------------------------------------------------


def _restaged(before: Sequence[Record], checked: Checked) -> list[Record]:
    """The same-turn overlay after a primary's own repair: what the earlier primaries staged and
    this primary's surviving permitted claims (a repaired-away claim never reaches a later
    render's verification)."""
    return [
        *before,
        *(Record(r.claim, f"staged:{r.claim_id or r.beat}") for r in checked.requests),
    ]


def _simultaneous_of(multis: Sequence[multi.MultiReport]) -> str | None:
    """``simultaneous`` for a turn whose several primaries rendered simultaneously (#175)."""
    if multis and multis[0].mode == multi.SIMULTANEOUS and len(multis[0].order) > 1:
        return multi.SIMULTANEOUS
    return None


def _starting_overlay(rendered: Rendered, checked: Checked) -> list[Record]:
    """#175: the same-turn overlay of a ``simultaneous`` turn's starting state, from its first
    primary's check: the player's input's and the narration's permitted claims, never the
    primary's own (a later primary is verified alone); #180: the ``co_author`` player's narrated
    beats are part of it."""
    own = {b.beat for b in rendered.beats if not b.narrator and not authority_rules.is_narrated(b)}
    mine = {f"staged:{r.claim_id or r.beat}" for r in checked.requests if r.beat in own}
    return [r for r in checked.staged if r.proposition_id not in mine]


async def _entity_names(conn: AsyncConnection, story_id: str, ids: Sequence[str]) -> dict[str, str]:
    """The canonical names of the entities ``ids``."""
    if not ids:
        return {}
    found = await conn.execute(
        select(entities.c.id, entities.c.canonical_name).where(
            entities.c.story_id == story_id, entities.c.id.in_(list(ids))
        )
    )
    return {str(r.id): str(r.canonical_name) for r in found}


# -- reconciliation and the audience filter (#177) -----------------------------------------------


def _render_index(beats: Sequence[TurnBeat], firsts: Sequence[int]) -> dict[int, int]:
    """Each beat's render (its place in render order), from each render's first beat."""
    found: dict[int, int] = {}
    for b in beats:
        index = 0
        for k, first in enumerate(firsts):
            if first <= b.beat:
                index = k
        found[b.beat] = index
    return found


async def reconcile_checked(
    db: AsyncEngine,
    story_id: str,
    read: TurnRead,
    checked: Checked,
    *,
    mode: str,
    order: Sequence[str],
    firsts: Sequence[int],
    settled: Sequence[tuple[int, int]] = (),
    earlier: Checked | None = None,
    fixed: frozenset[int] = frozenset(),
) -> reconcile_rules.Reconciliation:
    """The turn's concurrent commitments reconciled (``orchestrator.structured.reconcile``)
    and the losers rewritten in ``checked``: a losing ``do`` as an attempt (#151's rung 2, its
    claims, canon requests and mentions gone, a ``render_rejected`` record), a losing
    ``latent``'s canon write dropped, any other loser's canon request dropped. #1112
    (ADR-236): a progressive turn's settled beats are a fixed overlay, never a loser: those of
    ``fixed`` in ``checked``, and every beat of ``earlier`` (the primaries settled before
    ``checked``'s, at its settle)."""
    prior = [] if earlier is None else list(earlier.beats)
    beats = [*prior, *checked.beats]
    renders = _render_index(beats, firsts)
    commitments = reconcile_rules.commitments_of(
        [*(() if earlier is None else earlier.requests), *checked.requests],
        [*(() if earlier is None else earlier.latent), *checked.latent],
        beats,
        render_of=renders,
    )
    if len(commitments) < 2:
        return reconcile_rules.Reconciliation()
    async with db.connect() as conn:
        registry = await load_registry(conn, story_id)
    saw = (
        {(a, b) for a in renders for b in renders if renders[a] < renders[b]}
        if mode == multi.SEQUENTIAL
        else set()
    )
    found = reconcile_rules.reconcile_turn(
        commitments,
        mode=mode,
        registry=registry,
        order=order,
        saw=saw,
        settled=settled,
        fixed=fixed | {b.beat for b in prior},
    )
    if not found.pairs:
        return found
    if found.attempts:
        async with db.connect() as conn:
            object_names = await _entity_names(conn, story_id, list(found.contested.values()))
        by_beat = {b.beat: b for b in checked.beats}
        for number in found.attempts:
            beat = by_beat.get(number)
            if beat is None or beat.kind != DO:
                continue
            losing = [c for c in checked.checked if c.claim.beat == number and c.claim.proposition]
            _merge_repair(
                checked,
                simultaneous_rules.attempt_repair(
                    beat,
                    losing,
                    actor=read.names.get(beat.character_id or "", "Someone"),
                    obj=object_names.get(found.contested.get(number, ""), "it"),
                ),
            )
    dropped = found.dropped_latents | found.dropped_requests
    if dropped:
        checked.latent = [(b, c) for b, c in checked.latent if (b.beat, c.claim_id) not in dropped]
        checked.requests = [r for r in checked.requests if (r.beat, r.claim_id) not in dropped]
    log.debug("reconciled turn: %d pairs", len(found.pairs))
    return found


def _joined_reconciliations(
    found: Sequence[reconcile_rules.Reconciliation],
) -> reconcile_rules.Reconciliation:
    """#1112: a progressive turn's reconciliations (each primary's at its settle, then the
    follow-up's) as the turn's one."""
    return reconcile_rules.Reconciliation(
        pairs=tuple(p for r in found for p in r.pairs),
        attempts=tuple(sorted({n for r in found for n in r.attempts})),
        dropped_latents=frozenset(x for r in found for x in r.dropped_latents),
        dropped_requests=frozenset(x for r in found for x in r.dropped_requests),
        contested={n: o for r in found for n, o in r.contested.items()},
    )


@dataclass(frozen=True, slots=True)
class Heard:
    """What the output viewpoint receives of the turn's beats (#177; ``audience_of``): the
    beats the composition takes (an envelope as a ``do`` of its envelope text, an eavesdropper's
    part as that part), the beats it withheld, the ``audience_filter`` and the level."""

    shown: list[TurnBeat]
    withheld: list[TurnBeat]
    audience_filter: str
    level: perception.Level


async def _staged_moves(
    conn: AsyncConnection, story_id: str, checked: Checked
) -> dict[int, tuple[tuple[str, str | None], ...]]:
    """The moves the turn's canon writes stage, by beat (#177): each ``located_at`` of a
    character's entity a canon request or a ``latent`` commits (negated: an exit, unplaced), so
    the output is routed as the commit will route the memories."""
    located = CORE_BY_NAME["located_at"].id
    claims = [(r.beat, r.claim) for r in checked.requests] + [
        (b.beat, c.proposition) for b, c in checked.latent
    ]
    wanted = [(n, p) for n, p in claims if n and p is not None and p.predicate_id == located]
    if not wanted:
        return {}
    found = await conn.execute(
        select(entities.c.id, entities.c.character_id).where(
            entities.c.story_id == story_id, entities.c.character_id.is_not(None)
        )
    )
    character_of = {str(r.id): str(r.character_id) for r in found}
    moves: dict[int, list[tuple[str, str | None]]] = {}
    for number, p in wanted:
        who = character_of.get(str(p.subject_id))
        if who is None:
            continue
        affirmed = p.polarity is Polarity.AFFIRMED
        to = str(p.object_id) if affirmed and p.object_id is not None else None
        if to is None and any(w == who for w, _ in moves.get(int(number), [])):
            continue
        moves.setdefault(int(number), []).append((who, to))
    return {n: tuple(m) for n, m in moves.items()}


_DRAFT_RELATIONS = frozenset({"located_at", "on_channel", "adjacent_to"})


def _draft_relation(relation: str) -> str | None:
    """The topology predicate (#582) a sketch's relation names, as ``predicate_for`` reads
    it: by exact name, then ``RELATION_ALIASES``."""
    try:
        name = auto_name(relation)
    except InvalidRequest:
        return None
    found = RELATION_ALIASES.get(name, name)
    return found if found in _DRAFT_RELATIONS else None


def _draft_topology(
    beats: Sequence[TurnBeat],
    sketches: Mapping[int, Sequence[PropositionSketch]],
    names: Mapping[str, str],
    places: Mapping[str, str],
) -> tuple[list[Proposition], dict[int, tuple[tuple[str, str | None], ...]], bool]:
    """The draft's ``remote_channel`` beats and topology sketches (asserted, or a factive
    attribution) as ``perception.draft_topology`` reads them for the minors guard (#582)."""
    channels = [
        (b.character_id, b.qualifiers.remote_channel.channel_id)
        for b in beats
        if b.kind != NARRATION and b.character_id and b.qualifiers.remote_channel is not None
    ]
    found = [
        perception.DraftSketch(
            beat=b.beat,
            actor=None if b.kind == NARRATION else b.character_id,
            predicate=relation,
            subject=sketch.subject,
            object=sketch.object,
            negated=sketch.negated,
            qualifiers=dict(sketch.qualifiers),
        )
        for b in beats
        for sketch in sketches.get(b.beat, ())
        if (relation := _draft_relation(sketch.relation)) is not None
        and (sketch.attribution is None or sketch.attribution.factive)
    ]
    return perception.draft_topology(channels, found, names, places)


async def turn_guard(
    db: AsyncEngine,
    story_id: str,
    read: TurnRead,
    primaries: Sequence[str],
    checked: Checked | None = None,
    beats: Sequence[TurnBeat] = (),
    sketches: Mapping[int, Sequence[PropositionSketch]] | None = None,
) -> Any:
    """The guard context of a structured turn's output checks (#541, FR-GUARD-11): an
    age-conditioned policy's ``present`` set is the union over the turn's beats of routing's
    co-located set, for the input's actor and ``primaries`` across the moves ``checked``'s
    canon stages (``_staged_moves``; none before anything is checked), and (#571) everyone
    routing delivers ``checked``'s beats and the draft's ``beats`` to: a narration's
    ``location`` (a place's name resolved to its id, as ``validate_perception`` does) reaches
    whoever is there, so the set is never smaller than routing's delivered set. #582: the
    draft's ``beats`` are routed over the channels, barriers and moves its ``sketches`` declare
    (``_draft_topology``), since nothing of the draft is checked yet."""
    moves: scene_loader.Moves | None = None
    turn_beats = [*(checked.beats if checked is not None else ()), *beats]
    if checked is not None or turn_beats:
        async with db.connect() as conn:
            if checked is not None:
                moves = await _staged_moves(conn, story_id, checked)
            places = await _place_ids(conn, story_id) if turn_beats else {}
    routed: list[perception.RouteBeat] = []
    for beat in turn_beats:
        q = beat.qualifiers
        if q.location is not None:
            q = replace(q, location=places.get(q.location.casefold(), q.location))
        routed.append(_route_beat(beat, q))
    declared: list[Any] = [
        c.proposition for b in turn_beats for c in b.declared if c.verdict != "contradicted"
    ]
    if beats:
        drafted, drafted_moves, unread = _draft_topology(beats, sketches or {}, read.names, places)
        if unread:
            return await guard_context(db, story_id, everyone=True)
        declared += drafted
        combined = dict(moves or {})
        for number, step in drafted_moves.items():
            combined[number] = (*combined.get(number, ()), *step)
        moves = combined
    return await guard_context(
        db,
        story_id,
        actors=(read.actor.id, *primaries),
        moves=moves or None,
        beats=routed,
        declared=declared,
    )


async def audience_of(
    db: AsyncEngine,
    story_id: str,
    read: TurnRead,
    checked: Checked,
    *,
    viewpoint: str,
    player_view: audience_rules.PlayerView,
    settings: ProfileSettings,
    say: str | None,
    do: str | None,
    input_qualifiers: perception.Qualifiers,
    mode: str = perception.SEQUENTIAL,
    bounds: Sequence[int] = (),
) -> Heard:
    """The turn's beats as ``viewpoint`` receives them, before the commit (FR-RESP-13;
    ``core.epistemic.audience.filter_for_viewpoint``): routed over the scene at the turn's
    start, the channels and barriers its beats declare and the moves its canon writes stage.
    ``bounds`` (#1112, ADR-236): a progressive turn's settled parts (each one's last beat), each
    filtered forward-only (``progressive.forward_filter``): a later beat's channel or barrier
    never re-filters an earlier part."""
    level = scene_loader.level_of(settings)
    beats = [b for b in checked.beats if b.beat > 1]
    stated = audience_rules.audience_filter_of(viewpoint, level, player_view)
    if stated == "none":
        return Heard(beats, [], stated, level)
    async with db.connect() as conn:
        state, _ = await scene_loader.load_scene(conn, story_id, read.turn)
        moves = await _staged_moves(conn, story_id, checked)
        names, places = await records.places_and_names(conn, story_id)
    start = state
    state = perception.with_declared(
        state,
        [c.proposition for b in checked.beats for c in b.declared if c.verdict != "contradicted"],
    )
    heard: list[audience_rules.AudienceBeat] = []
    for kind, text in ((SAY, say), (DO, do)):
        if text:
            heard.append(
                audience_rules.AudienceBeat(
                    kind=kind,
                    beat=1,
                    character_id=read.actor.id,
                    text=text,
                    qualifiers=input_qualifiers if kind == SAY else perception.Qualifiers(),
                )
            )
    heard += [
        audience_rules.AudienceBeat(
            kind=b.kind,
            beat=b.beat,
            character_id=None if b.kind == NARRATION else b.character_id,
            text=b.text,
            qualifiers=b.qualifiers,
            source=b,
        )
        for b in sorted(checked.beats, key=lambda b: b.beat)
    ]
    for index, item in enumerate(heard):
        last = index == len(heard) - 1 or heard[index + 1].beat != item.beat
        if last and moves.get(item.beat):
            heard[index] = replace(item, moves=moves[item.beat])
    if bounds:
        filtered = progressive.forward_filter(
            heard,
            viewpoint,
            scene=start,
            declared={
                b.beat: [c.proposition for c in b.declared if c.verdict != "contradicted"]
                for b in checked.beats
            },
            bounds=bounds,
            level=level,
            names=names,
            places=places,
            player_view=player_view,
            mode=mode,
        )
    else:
        filtered = audience_rules.filter_for_viewpoint(
            heard,
            viewpoint,
            scene=state,
            level=level,
            names=names,
            places=places,
            player_view=player_view,
            mode=mode,
        )
    shown: list[TurnBeat] = []
    for seen in filtered.seen:
        source = seen.beat.source
        if not isinstance(source, TurnBeat):
            continue
        if seen.envelope:
            shown.append(
                replace(
                    source,
                    kind="do",
                    text=seen.text,
                    claims=(),
                    mentions=(),
                    qualifiers=perception.Qualifiers(),
                )
            )
        elif seen.partial:
            shown.append(replace(source, text=seen.text, claims=()))
        else:
            shown.append(source)
    withheld = [b.source for b in filtered.withheld if isinstance(b.source, TurnBeat)]
    return Heard(shown, withheld, filtered.audience_filter, level)


def _filtered_level(heard: Sequence[Heard]) -> str | None:
    """The level a message was audience-filtered at (``None``: perception ``none``)."""
    if not heard or heard[0].level == perception.NONE:
        return None
    return heard[0].level


def _copy_checked(found: Checked) -> Checked:
    """``found`` with its own lists, so a merge over it leaves ``found`` as it was (#212: a
    staged turn's composition over its intent and outcome step)."""
    return replace(
        found,
        beats=list(found.beats),
        checked=list(found.checked),
        outcomes=list(found.outcomes),
        requests=list(found.requests),
        latent=list(found.latent),
        mentions=dict(found.mentions),
        degradation=list(found.degradation),
        salient=list(found.salient),
        salient_characters=list(found.salient_characters),
        repairs=list(found.repairs),
        repair_renders=list(found.repair_renders),
        rejected_bindings=list(found.rejected_bindings),
        repair_verifiers=list(found.repair_verifiers),
        step_sets=list(found.step_sets),
        more_verifiers=list(found.more_verifiers),
    )


def _kept_checked(found: Checked) -> Checked:
    """#1113: ``found`` with its own lists, the in-place merges' too (``perception_repairs``,
    ``qualifier_rejected``), so a progressive turn's kept state survives the attempt."""
    return replace(
        _copy_checked(found),
        perception_repairs=list(found.perception_repairs),
        qualifier_rejected=list(found.qualifier_rejected),
        input_acts=list(found.input_acts),
        steps=list(found.steps),
        step_verdicts=dict(found.step_verdicts),
        staged=list(found.staged),
    )


def _merge_checked(into: Checked, extra: Checked) -> Checked:
    """Lay a later primary's check over the turn's so far (its beats after the earlier ones)."""
    into.beats += extra.beats
    into.checked += extra.checked
    into.outcomes += extra.outcomes
    into.requests += extra.requests
    into.latent += extra.latent
    into.mentions.update(extra.mentions)
    into.degradation += [d for d in extra.degradation if d not in into.degradation]
    into.staged = extra.staged
    into.salient += extra.salient
    for key, n in extra.salience_counts.items():
        into.salience_counts[key] = into.salience_counts.get(key, 0) + n
    into.salience_shadow = into.salience_shadow or extra.salience_shadow
    into.salient_characters = list(
        dict.fromkeys([*into.salient_characters, *extra.salient_characters])
    )
    into.repairs += extra.repairs
    into.repair_renders += extra.repair_renders
    into.rejected_bindings += extra.rejected_bindings
    into.repair_verifiers += extra.repair_verifiers
    into.step_sets += extra.step_sets
    if extra.verifier is not None:
        into.more_verifiers.append(extra.verifier)
    into.more_verifiers += extra.more_verifiers
    return into


def _merged_rendered(renders: Sequence[Rendered]) -> Rendered:
    """A sequential turn's renders as one (the first primary's inputs and steps kept; every
    primary's context in ``contexts``)."""
    first = renders[0]
    return Rendered(
        beats=[b for r in renders for b in r.beats],
        sketches={n: v for r in renders for n, v in r.sketches.items()},
        introductions=[i for r in renders for i in r.introductions],
        retrievals=[x for r in renders for x in r.retrievals],
        attempts=sum(r.attempts for r in renders),
        structure_retries=sum(r.structure_retries for r in renders),
        age_repairs=sum(r.age_repairs for r in renders),
        denied_introductions=sum(r.denied_introductions for r in renders),
        latent_holder_repairs=sum(r.latent_holder_repairs for r in renders),
        clock_effects_dropped=sum(r.clock_effects_dropped for r in renders),
        narrator_kinds_dropped=sum(r.narrator_kinds_dropped for r in renders),
        foreign_beats_dropped=sum(r.foreign_beats_dropped for r in renders),
        narrator=any(r.narrator for r in renders),
        model=renders[-1].model or first.model,
        prompt_hash=renders[-1].prompt_hash or first.prompt_hash,
        finish_reason="fallback" if all(r.finish_reason == "fallback" for r in renders) else "stop",
        character_inputs=first.character_inputs,
        narrator_inputs=first.narrator_inputs,
        steps=first.steps,
        steps_beat=first.steps_beat,
        context=first.context,
        contexts=[c for r in renders for c in r.contexts],
    )


def _merged_gated(outcomes: Sequence[Gated]) -> Gated:
    """A sequential turn's output-gate outcomes as one."""
    used = [o for o in outcomes if o.fallback_used]
    return replace(
        outcomes[-1],
        violations=tuple(v for o in outcomes for v in o.violations),
        fallback_used=bool(used),
        fallback_source=used[0].fallback_source if used else None,
        rejected=tuple(r for o in outcomes for r in o.rejected),
        attempts=sum(o.attempts for o in outcomes),
        fallback_cause=next((o.fallback_cause for o in outcomes if o.fallback_cause), None),
        quarantined=tuple(q for o in outcomes for q in o.quarantined),
        pins_quarantined=tuple(q for o in outcomes for q in o.pins_quarantined),
    )


# -- the turn ------------------------------------------------------------------------------------


async def play(
    db: AsyncEngine,
    models: ModelAccessLayer,
    story_id: str,
    request: RespondRequest,
    cast_: ResolvedCast,
    viewpoint: str,
    op: Operation,
    budget: TurnBudget,
    calls: CallLog,
    *,
    story: StoryCast,
    configuration: StoryProfile,
    timing: lite.TurnTiming | None = None,
    lexical: LexicalSearch | None = None,
    providers: InProcessRegistry | None = None,
    regenerating: RecordedTurn | None = None,
    plan: planner.TurnPlan | None = None,
    corrected_from: str | None = None,
) -> RespondResult:
    """The structured turn itself (see the module docstring), under ``configuration``.
    ``regenerating``: the head turn this one replaces (#154; ``regenerate``). ``plan``: the
    turn's plan (#156; ``planner.plan_structured``), whose reservations ``budget`` holds.
    ``corrected_from`` (#598, ``correct``): the operation of the replaced turn, whose
    replacement input this turn plays (FR-RESP-14)."""
    timing = timing if timing is not None else lite.TurnTiming(front=budget.started)
    say, do = request.player_input.say_text, request.player_input.do_text
    settings = configuration.settings
    captured = configuration.configuration()
    read_set = StructuredReadSet()
    # #265 (FR-IMG-6): automatic illustration as the story's settings stand at the start.
    illustration = await auto_images.illustration_of(models, story.settings)
    stamped: list[Stamp] = []
    gated: list[Gated] = []
    released: list[Rendered] = []
    found: list[Checked] = []
    composed: list[composing.Composition] = []
    fixed: dict[str, Any] = {}
    rounds: list[int] = []
    clock = StageClock()
    narrating: list[bool] = []
    """Whether the narrator renders (#156: its render and extraction reserved), once decided."""
    planned: list[tuple[str, str]] = []
    """The plan's own degradation (``narrator_skipped``, ``beat_replaced_safe_fallback``)."""
    structure_failures: list[dict[str, Any]] = []
    """#1092: the attempt's renders that never validated and degraded to their safe fallback
    (``render.failure_record``; ``turn_report.structure_failures``)."""
    rendering: list[str] = []
    """#1092: the render being made (a character id, ``narrator``), for a failure's record."""
    staging: list[TurnStage] = []
    """#174: the turn's staged beats (a ``sequential`` turn's earlier primaries)."""
    multis: list[multi.MultiReport] = []
    """#174: ``turn_report.multi``."""
    roles_state: list[roles_rt.TurnRoles] = []
    """#176: the turn's participation roles and reactive narration (per-character renders)."""
    present_state: list[tuple[str, ...]] = []
    """#1019: the response's ``present_character_ids`` (the turn's present set, sorted, without
    the player's character and the actor)."""
    view: audience_rules.PlayerView = request.player_view or story.settings.player_view
    """#177: the player view the output is produced under (the request's, else the story's)."""
    input_qualifiers: list[perception.Qualifiers] = [perception.Qualifiers()]
    """#177: the player's ``say``'s validated ``whisper_to`` (#572: validated before any render,
    so each character's context routes the input with it)."""
    input_repairs: list[perception.Repair] = []
    """#177: the repairs validating ``input_qualifiers`` made (``qualifiers_repaired``)."""
    reconciled: list[reconcile_rules.Reconciliation] = []
    """#177: the turn's reconciliation (``turn_report.reconcile``)."""
    settled_pairs: list[tuple[int, int]] = []
    """#175's adjudicated ``(winner, loser)`` beats, which reconciliation skips."""
    heard_state: list[Heard] = []
    """#177: what the output viewpoint receives of the turn."""
    authority: list[authority_rules.Split] = []
    """#180 (FR-RESP-11): what the story's ``player_authority`` made of the input (its requests,
    narrated beats and dropped spans); ``say``/``do`` become the player's own remainder."""
    typed_say, typed_do = say, do
    books: list[state_effects.Book] = [state_effects.Book(story_id)]
    timings: list[TurnTiming | None] = [None]
    """#194: the turn's pacing and in-turn timing (``None``: the story does not run the clock)."""
    schedules: list[stopping.Schedule | None] = [None]
    """#196: the turn's scheduled events as its attempt starts (``None``: no clock)."""
    stop_marks: dict[int, stopping.StopMark] = {}
    """#196: the beats regenerated under a due event's cutoff (FR-CLOCK-16), by beat."""
    surfacing: list[Any] = []
    """#196: the events a pacing clamp surfaced to the turn's later renders (sequential)."""
    paused_mid_turn: list[bool] = [False]
    """#646: a sequential render paused for a ``possibly_due`` event: the turn's later renders
    are steered to establish the time (``prompts.TIME_STEERING``)."""
    cuts: list[Any] = [None]
    """#196: the turn's final cut (``stops.Cut``) and its renders, once timed."""
    lifecycle_plan: list[stopping.Planned] = []
    """#196: the scheduled events' lifecycle steps the commit writes."""
    skip_seen: set[int] = set()
    """#199: the beats whose skips the turn has decided."""
    skip_text: dict[int, str] = {}
    """#638: each decided beat's text as it was decided (a repair that rewrites it re-scans)."""
    skip_keys: set[tuple[Any, ...]] = set()
    """#638: the skips the turn has decided, so a re-scanned beat decides only new ones."""
    skip_decisions: list[skipping.Decision] = []
    """#199: what the turn decided for each skip (``turn_report.clock.skips``)."""
    refused_skips: set[int] = set()
    """#199: the beats whose model-initiated skip was refused (repaired to stay in the
    present)."""
    fluents: list[tuple[str, ...] | None] = [None]
    """#199: the activities the scene's fluent facts establish, read once per attempt."""
    """#187: the attempt's States (``effects.load``)."""
    pins = PinnedReads(db, story_id, in_process=providers or InProcessRegistry())
    """#205: the turn's pinned external reads, shared by every primary; each attempt's read
    phase resets them, so a regenerated turn reads live again and a rebased one keeps them."""
    state_settled: list[Any] = []
    """#187: the State findings settled without the ladder (``settle_states``)."""
    state_capped: dict[tuple[int, int], Any] = {}
    """#188: the effects a cap repaired down (``state_effects.cap``), by ``(beat, effect)``."""
    simultaneous_turn = [False]
    """#188: whether the turn's primaries render ``simultaneous``: each one's effects are then
    folded alone, and a shared State they break together is a conflict (#175)."""
    staged_turn = [False]
    """#212 (FR-EXT-15,16): whether the attempt's surviving effects make the turn a staged turn
    (one is on a ``synchronous`` write-capable provider), decided before the commit."""
    staged_ctx: list[SimpleNamespace] = []
    """#212: what the completion stage needs of the attempt whose intent committed."""
    kept: list[SimpleNamespace] = []
    """#1113 (ADR-236): a progressive turn's committed speaker stages, each with the render
    loop's state after it (``snapshot``): a regeneration while a later stage runs starts from
    the next primary and never re-renders these. #1164 (ADR-258): each names its primary
    (``primary``); the first primary's lead is an entry of its own (``lead``), the loop's state
    with its delivered lead as its whole part, filled once its second stage commits."""
    lead_state: list[progressive.Lead] = []
    """#1164: the first speaker's lead, once decided (``turn_report.multi.lead``)."""
    lead_counted: list[bool] = []
    """#1164: ``epistrel_progressive_lead_total`` counted for the turn (once, its first
    attempt's decision: a regeneration decides again but is not counted again)."""

    first_beat_observed: list[bool] = []
    """#1177: ``epistrel_turn_first_beat_seconds`` observed for the turn (once)."""

    def count_lead(outcome: str) -> None:
        if not lead_counted:
            lead_counted.append(True)
            progressive.count_lead(outcome)

    def kept_primaries() -> int:
        """#1164: how many primaries the committed speaker stages settled (a regeneration
        starts after them)."""
        return 0 if not kept else int(kept[-1].primary) + 1

    committed_beats: set[int] = set()
    """#1113: the beats a progressive turn's speaker stages committed."""
    committed_intros: set[str] = set()
    """#1113: the characters a progressive turn's speaker stages introduced."""
    settling_ctx: list[SimpleNamespace] = []
    """#1114 (ADR-241): what the settlement steps run over (the turn's read, its checked beats
    and the render sections), once every render is verified."""
    unsettled_before: list[bool] = []
    """#1114: whether the turn before this one (progressive) ended ``settlement_incomplete``,
    read once."""

    async def settlement_calls(
        read: TurnRead,
        checked: Checked,
        sections: prompts.RenderSections,
        *,
        modeling: bool = False,
    ) -> None:
        """The settlement's model-call steps over the verified beats, in today's order: who the
        turn models (``modeling``: #1114, a progressive turn's, deferred with the rest; a
        ``whole`` turn plans it before validating perception), the salient witnesses'
        testimony (#162) and what the player's ``do`` shows its witnesses (#523)."""
        if modeling:
            # #163: who the turn models (after verify/repair, before routing).
            checked.modeling = await plan_modeling(
                db,
                models,
                story_id,
                read,
                checked,
                say=say,
                do=do,
                settings=settings,
                budget=budget,
                sections=sections,
            )
        # #162: salient witnesses' testimony, adjudicated as optional work before the polish.
        checked.adjudications = await adjudicate.adjudicate_turn(
            db,
            models,
            story_id,
            turn=read.turn,
            actor=read.actor.id,
            primary=read.character.id,
            cast=list(read.names),
            names=read.names,
            checked=checked,
            say=say,
            settings=settings,
            budget=budget,
            read_set=read_set,
        )
        checked.degradation += checked.adjudications.degradation
        # #523: what the player's ``do`` shows its witnesses, read once the turn's other work
        # is funded.
        checked.input_acts = await read_input_acts(
            db, models, story_id, read, do=do, settings=settings, budget=budget
        )

    def release_after_settlement() -> None:
        """The named slots the settlement's optional work never sees, given back once it ran
        (#1114: a progressive turn's after its deferred settlement, so it is funded from the
        pool a ``whole`` turn's would be)."""
        if not staged_turn[0]:
            # #214: the turn's last render finished without a synchronous effect, so the
            # outcome step's reservation (O) goes back to the pool; the polish may use it.
            planner.release_outcome(budget)
        # #636: every render and its repairs are done: an unused stop regeneration goes back.
        budget.release_named(STOP)

    def check_states(
        target: Checked, stage_: TurnStage | None, only: frozenset[int] | None = None
    ) -> None:
        """#187: ``target``'s State findings, recomputed (the dry-run over the snapshot and
        the turn's earlier effects, and the narrated changes), as claims of their beats; #188:
        an effect above a cap is first rewritten down to it. ``only`` (#1112): the beats whose
        findings are recomputed (a progressive turn's settled beats are final)."""
        target.beats, capped = state_effects.cap(
            books[0], target.beats, stage_, simultaneous=simultaneous_turn[0], only=only
        )
        for f in capped:
            state_capped[(f.beat, f.effect or 0)] = f
        target.checked = [c for c in target.checked if not state_effects.is_state_claim(c)]
        found = state_effects.findings(
            books[0],
            target.beats,
            stage_,
            only=only,
            simultaneous=simultaneous_turn[0],
            claims=target.checked,
        )
        target.checked += state_effects.claims_of(found, target.beats, op.operation_id)
        target.checked = state_effects.covered(target.checked, target.beats, books[0])
        target.checked = state_effects.folded(target.checked, target.beats, books[0], stage_)

    async def read_states(target: Checked, stage_: TurnStage | None, turn: int) -> None:
        """#189 (FR-STATE-11): the canon the action preconditions of ``target``'s effects read
        (each a keyed lookup of the turn's read set), before ``check_states`` checks them."""
        async with db.connect() as conn:
            await state_effects.read_preconditions(
                conn, read_set, books[0], target.beats, stage_, turn=turn
            )

    def settle_states(
        target: Checked, stage_: TurnStage | None, only: frozenset[int] | None = None
    ) -> None:
        """#187: what the ladder left (an attempt's effects, a beat it could not run for) is
        settled deterministically, as the deterministic rung's repair (``ladder.settled``): an
        attempt carries no effect, a refused effect is narrated as refused, an unresolved or
        undeclared change is removed; whatever still does not fit loses its effects. ``only``
        (#1112): the beats settled (a progressive turn's earlier ones settled already)."""
        target.beats = [
            replace(b, effects=())
            if b.attempt and b.effects and (only is None or b.beat in only)
            else b
            for b in target.beats
        ]
        for _ in range(3):
            check_states(target, stage_, only)
            open_: dict[int, list[CheckedClaim]] = {}
            for c in target.checked:
                if state_effects.is_state_claim(c):
                    open_.setdefault(c.claim.beat or 0, []).append(c)
            if not open_:
                return
            for b in [b for b in target.beats if b.beat in open_]:
                result = repair_ladder.settled(b, open_[b.beat])
                state_settled.extend(
                    f for v in result.violations if v.result and (f := v.result.state_finding)
                )
                _merge_repair(target, result)
        # Never commit an effect that still does not fit.
        check_states(target, stage_, only)
        stuck = {c.claim.beat for c in target.checked if state_effects.is_state_claim(c)}
        target.beats = [replace(b, effects=()) if b.beat in stuck else b for b in target.beats]
        target.checked = [c for c in target.checked if not state_effects.is_state_claim(c)]

    def due_for(character_id: str | None) -> tuple[str, ...]:
        """#196: the lines of the events surfaced to a render (a previous turn's stops and this
        turn's pacing clamps): every one for the narrator, a participant's own for a
        character."""
        schedule = schedules[0]
        if schedule is None:
            return ()
        return stopping.due_lines(
            [*schedule.due, *surfacing], schedule, books[0].clock, character_id=character_id
        )

    def time_stops(
        target: Checked,
        before: Sequence[TurnBeat],
        *,
        mode: str,
        steps: Mapping[int, Sequence[int]],
        player_last: int,
        stage_: TurnStage | None,
        only: frozenset[int] | None = None,
    ) -> set[int]:
        """#196 (FR-CLOCK-9,16,17): the turn's cut over the beats so far (``before``, then
        ``target``'s). A stop inside a skip of one of ``target``'s renders marks its first beat
        past the cutoff for the ladder (``time_stop``) and drops its later ones; a pacing clamp
        surfaces the event to the later renders. Answers the beats to repair. ``only`` (#1112):
        the beats of ``target`` it may mark or drop (a progressive turn's settled beats are
        final)."""
        schedule, read_clock = schedules[0], books[0].clock
        if schedule is None or read_clock is None:
            return set()
        numbers = {b.beat for b in target.beats}
        mine = numbers if only is None else numbers & only
        beats = [*(b for b in before if b.beat not in numbers), *target.beats]
        created = (
            stopping.created_events(
                target.requests, schedule.minute_zero, [c.id for c in story.cast], schedule.grace
            )
            if mode == SIMULTANEOUS_MODE
            else []
        )
        found, timed = stopping.cut(
            read_clock,
            schedule,
            beats,
            say=say or "",
            do=do or "",
            player_last=player_last,
            steps=steps,
            mode=mode,
            created=created,
        )
        for stopped in found.stops:
            # #197: a possibly_due pause surfaces nothing (no line calls the event due).
            if stopped.pause:
                if mode == SEQUENTIAL_MODE:
                    paused_mid_turn[0] = True  # #646: the later renders are steered
                continue
            if not stopped.skip and all(e.event_id != stopped.event.event_id for e in surfacing):
                surfacing.append(stopped.event)
        marks, drops = stopping.marks_of(found, timed)
        marks = [m for m in marks if m.beat in mine and m.beat not in stop_marks]
        drops = {d for d in drops if d in mine}
        if drops:
            _drop_beats(target, drops)
            if stage_ is not None:
                for number in drops:
                    stage_.drop(number)
        by_number = {b.beat: b for b in target.beats}
        findings = []
        for mark in marks:
            stop_marks[mark.beat] = mark
            findings.append(
                stopping.finding_of(mark, stopping.stop_line(mark, read_clock, schedule))
            )
        target.checked += state_effects.claims_of(
            findings, [by_number[f.beat] for f in findings], f"{op.operation_id}:stop"
        )
        return {m.beat for m in marks}

    def reach_stops(target: Checked, only: frozenset[int] | None = None) -> None:
        """#196: each beat repaired under a cutoff reaches it exactly (``stopping.reach``); one
        the ladder could not run for (its repair module off) is settled: dropped, its text past
        the cutoff never committed. ``only`` (#1112): the beats it may change."""
        stuck: dict[int, list[CheckedClaim]] = {}
        for c in target.checked:
            finding = None if c.result is None else c.result.state_finding
            if (
                finding is not None
                and finding.tag == TIME_STOP
                and c.claim.beat is not None
                and (only is None or c.claim.beat in only)
            ):
                stuck.setdefault(c.claim.beat, []).append(c)
        for b in [b for b in target.beats if b.beat in stuck]:
            _merge_repair(target, repair_ladder.settled(b, stuck[b.beat]))
        target.beats = [
            stopping.reach(b, stop_marks[b.beat])
            if b.beat in stop_marks and (only is None or b.beat in only)
            else b
            for b in target.beats
        ]

    def scene_times(read_: TurnRead, before: Sequence[TurnBeat]) -> list[str]:
        """#199: the times the scene established, for a ``time_estimation`` request: the scene's
        earlier ``do`` beats and this turn's earlier beats that state a time or an amount (the
        clock as the turn starts is the request's own ``clock``, #201)."""
        found: list[str] = []
        read_clock = books[0].clock
        stating = [
            *read_.scene_doings,
            *((typed_do,) if typed_do else ()),
            *(b.text for b in before if b.kind in ("do", "narration")),
        ]
        for text in stating:
            if skip_rules.stated_minutes(text) is not None or (
                read_clock is not None and timing_rules.narrated_minutes(text)
            ):
                found.append(text)
        return found

    async def time_skips(read_: TurnRead, target: Checked, before: Sequence[TurnBeat]) -> None:
        """#199 (FR-CLOCK-7,8; NFR-PERF-7 (5)): ``target``'s skips not yet decided, declared and
        undeclared, classified and authorized (``time_estimation``): an accepted one stays on
        (or joins) its beat with ``initiated_by``, an undeclared one estimated by one
        ``time_estimation`` call each (optional work, pre-allocated); a refused one is a
        ``unprompted_skip`` finding the turn's next repair fixes; an unestimated one is removed
        at once by the deterministic rung (``unestimated_skip_removed``). Runs before the
        due-event check (``time_stops``), which every accepted skip then meets."""
        read_clock = books[0].clock
        if read_clock is None or read_clock.level != ON_LEVEL:
            # #663: at ``prompt_only`` a skip is neither estimated nor refused.
            budget.settle_optional(skipping.TIME_ESTIMATION_KIND)
            return
        # #638: a beat a repair rewrote since its skips were decided is scanned again, for the
        # skips its new text brings (each skip is decided once).
        fresh = [
            b
            for b in target.beats
            if b.beat not in skip_seen or skip_text.get(b.beat, b.text) != b.text
        ]
        skip_seen.update(b.beat for b in fresh)
        scanned = {b.beat for b in fresh}
        found = [c for c in skipping.candidates(fresh, read_clock) if _skip_key(c) not in skip_keys]
        skip_keys.update(_skip_key(c) for c in found)
        if not found:
            skip_text.update({b.beat: b.text for b in target.beats if b.beat in scanned})
            budget.settle_optional(skipping.TIME_ESTIMATION_KIND)
            return
        player = " ".join(t for t in (typed_say, typed_do) if t)
        directives = [read_.director] if read_.director else []
        if fluents[0] is None:
            async with db.connect() as conn:
                registry = await load_registry(conn, story_id)
                lookup = KeyedLookup(conn, read_set)
                fluents[0] = tuple(
                    await skipping.fluent_texts(
                        lookup,
                        story_id,
                        registry,
                        subjects=[c.id for c in story.cast],
                        story_time=read_clock.start,
                    )
                )
        everything = [*before, *target.beats]
        route = routes_of(settings).get(skipping.TIME_ESTIMATION_PURPOSE)
        decided: list[skipping.Decision] = []
        for candidate in found:
            earlier = [
                *read_.scene_doings,
                *((typed_do,) if typed_do else ()),
                *(b.text for b in everything if b.kind == DO and 1 < b.beat < candidate.beat),
            ]
            known = skipping.established_activities(earlier, fluents[0] or ())
            decision = skipping.decide(
                candidate,
                player_input=player,
                directives=directives,
                cap=read_clock.max_unprompted,
                established=known,
            )
            if decision.outcome == "estimate":
                held = budget.held
                cause = "budget"
                estimate: skipping.Estimate | None = None
                if budget.try_optional(skipping.TIME_ESTIMATION_KIND, 1):
                    cause = "time_estimation"
                    try:
                        mine = skip_rules.activities(candidate.text)
                        estimate = await skipping.estimate(
                            models,
                            narrated_text=candidate.text,
                            activity_context=" ".join(
                                t for t in earlier if skip_rules.activities(t) & mine
                            ),
                            established_times=scene_times(
                                read_, [b for b in everything if b.beat < candidate.beat]
                            ),
                            clock_minute=read_clock.minute,
                            day_minutes=read_clock.clockwork.day_minutes,
                            budget=budget,
                            route=route,
                        )
                    finally:
                        budget.release_to(min(budget.held, held))
                if estimate is None:
                    decision = skipping.unestimated(candidate, decision.classified)
                    target.degradation.append((skipping.UNESTIMATED_SKIP_REMOVED, cause))
                else:
                    decision = skipping.decide(
                        candidate,
                        player_input=player,
                        directives=directives,
                        cap=read_clock.max_unprompted,
                        established=known,
                        estimated=estimate,
                    )
            decided.append(decision)
        budget.settle_optional(skipping.TIME_ESTIMATION_KIND)
        skip_decisions.extend(decided)
        target.beats = [skipping.applied(b, decided) for b in target.beats]
        by_number = {b.beat: b for b in target.beats}
        refused = [skipping.finding_of(d) for d in decided if d.outcome == "refuse"]
        refused_skips.update(f.beat for f in refused)
        target.checked += state_effects.claims_of(
            refused, [by_number[f.beat] for f in refused], f"{op.operation_id}:skip"
        )
        gone = [skipping.finding_of(d) for d in decided if d.outcome == "unestimated"]
        for number in sorted({f.beat for f in gone}):
            mine_ = [f for f in gone if f.beat == number]
            beat = next(b for b in target.beats if b.beat == number)
            claims = state_effects.claims_of(mine_, [beat], f"{op.operation_id}:unestimated")
            _merge_repair(target, repair_ladder.settled(beat, claims))
        skip_text.update({b.beat: b.text for b in target.beats if b.beat in scanned})

    def settle_skips(target: Checked, only: frozenset[int] | None = None) -> None:
        """#199: each beat whose skip was refused stays in the present: one the ladder could
        not run for (its repair module off) is settled by the deterministic rung (its skip's
        sentence removed), and every such beat keeps no skip of its own. ``only`` (#1112): the
        beats it may change."""
        stuck: dict[int, list[CheckedClaim]] = {}
        for c in target.checked:
            finding = None if c.result is None else c.result.state_finding
            if (
                finding is not None
                and finding.tag == UNPROMPTED_SKIP
                and c.claim.beat is not None
                and (only is None or c.claim.beat in only)
            ):
                stuck.setdefault(c.claim.beat, []).append(c)
        for b in [b for b in target.beats if b.beat in stuck]:
            _merge_repair(target, repair_ladder.settled(b, stuck[b.beat]))
        target.beats = [
            skipping.stripped(b)
            if b.beat in refused_skips and (only is None or b.beat in only)
            else b
            for b in target.beats
        ]

    async def stage_render(
        turn_stage: TurnStage,
        read_k: TurnRead,
        checked_k: Checked,
        later: Sequence[CastEntry],
    ) -> None:
        """#174 (FR-MULTI-5,11, FR-EPI-14 (b)): primary ``read_k.character``'s verified and
        repaired beats join the stage, each with the propositions its claims verified
        (``supported``, or permitted and canonized at the commit); under per-character
        partitions, each later primary that perceived a ``say``'s content forms its testimony
        acceptance now (#162's default over its records), which joins its belief record set
        for its own render's verification."""
        canonized = {r.claim_id for r in checked_k.requests if r.claim_id}
        verified: dict[int, list[Proposition]] = {}
        for c in checked_k.checked:
            proposition = c.claim.proposition
            if proposition is None or c.claim.beat is None or c.claim.beat <= 1:
                continue
            if c.verdict == "supported" or (c.claim_id is not None and c.claim_id in canonized):
                verified.setdefault(c.claim.beat, []).append(proposition)
        for b in checked_k.beats:
            if b.beat <= 1:
                continue
            turn_stage.stage(
                StagedBeat(
                    beat=b.beat,
                    kind=b.kind,
                    character_id=b.character_id,
                    text=b.text,
                    qualifiers=b.qualifiers,
                    narrator=b.narrator,
                    step=b.step,
                    effects=b.effects,
                ),
                verified.get(b.beat, ()),
            )
        if not later or not module_on(settings, belief_transitions.PARTITIONS_MODULE):
            return
        level = scene_loader.level_of(settings)
        async with db.connect() as conn:
            scene = (
                None
                if level == perception.NONE
                else (await scene_loader.load_scene(conn, story_id, read_k.turn))[0]
            )
            names, places = await records.places_and_names(conn, story_id)
            registry = await load_registry(conn, story_id)
            lookup = KeyedLookup(conn, read_set)
            for witness in later:
                # #559: only a verified staged beat the witness perceived in full is its
                # antecedent (#174 AC1).
                heard = {
                    b.beat
                    for b in turn_stage.perceived_antecedents(
                        witness.id, level=level, scene=scene, names=names, places=places
                    )
                }
                for b in checked_k.beats:
                    props = verified.get(b.beat, [])
                    if (
                        b.kind != SAY
                        or b.character_id in (None, witness.id)
                        or b.beat not in heard
                        or not props
                    ):
                        continue
                    speaker = str(b.character_id)
                    act = testimony_rules.SpeechAct(
                        speaker=speaker, beat=b.beat, propositions=tuple(props), text=b.text
                    )
                    consistency = await testimony_rules.consistency_of(
                        lookup, story_id, witness.id, props, registry=registry
                    )
                    trust = await testimony_rules.trust(conn, story_id, witness.id, speaker)
                    for outcome in testimony_rules.testimony(
                        witness.id,
                        act,
                        testimony_rules.perceived(b.intent),
                        consistency=consistency,
                        trust=trust,
                    ):
                        if (
                            outcome.transition is belief_transitions.Kind.TESTIMONY
                            and outcome.proposition is not None
                        ):
                            turn_stage.accept(
                                witness.id,
                                b.beat,
                                outcome.proposition,
                                testimony_rules.witness_position(read_k.turn, 0, b.beat),
                            )

    async def adjudicate_conflicts(
        read: TurnRead,
        checked: Checked,
        order: Sequence[CastEntry],
        report_multi: multi.MultiReport,
        turn_stage: TurnStage,
    ) -> None:
        """#175 (FR-MULTI-8; ``orchestrator.structured.simultaneous``): the simultaneous turn's
        conflicts, detected over its verified effects, settled by the story's tie-break; each
        losing beat repaired in character as an attempt (its effect dropped) and restaged.
        #188: conflicting effects on a shared State are conflicts too, and a ``state:<name>``
        tie-break settles them by that State's values at the turn's start."""
        async with db.connect() as conn:
            valued = await state_effects.tie_break_book(conn, story_id, books[0])
            rule, warning = multi.tie_break_of(
                story.settings,
                request,
                [n for n, d in valued.definitions.items() if d.type is StateType.NUMBER],
            )
            report_multi.tie_break = rule
            report_multi.tie_break_warning = warning
            registry = await load_registry(conn, story_id)
            conflicts = await simultaneous_rules.conflicts_of(
                checked.checked,
                checked.beats,
                [p.id for p in order],
                actor_id=read.actor.id,
                registry=registry,
                lookup=KeyedLookup(conn, read_set),
                story_id=story_id,
            )
            object_names = await _entity_names(conn, story_id, [c.object_id for c in conflicts])
        shared = state_effects.state_conflicts(books[0], checked.beats, [p.id for p in order])
        conflicts = sorted([*conflicts, *shared], key=lambda c: (c.effects[0].key(), c.object_id))
        if not conflicts:
            return
        winners: dict[str, str] | None = None
        rule_name = simultaneous_rules.DIRECTOR
        designated = state_tie_break_name(rule)
        if designated is not None:
            rule_name = STATE_CONFLICT  # the response's rule: ``state``
            winners = simultaneous_rules.state_winners(
                conflicts,
                state_effects.tie_break_values(
                    valued, designated, sorted({c for x in conflicts for c in x.characters})
                ),
            )
        elif rule == simultaneous_rules.DIRECTOR:
            judged = [c for c in conflicts if not any(e.player for e in c.effects)]
            if judged:
                winners, cause = await simultaneous_rules.director_winners(
                    models,
                    judged,
                    {b.beat: b for b in checked.beats},
                    names=read.names,
                    object_names=object_names,
                    actor=read.actor,
                    say=say,
                    do=do,
                    guidance=read.inputs.guidance,
                    instructions=read.inputs.instructions,
                    scenario_text=read.inputs.scenario_text,
                    director_notes=read.director,
                    scene=read.scene,
                    recent=read.narrator_memory,
                    budget=budget,
                    params=ModelParams(
                        temperature=read.resolved.temperature, top_p=read.resolved.top_p
                    ),
                )
                if cause is not None:
                    checked.degradation.append(
                        (simultaneous_rules.DIRECTOR_TIEBREAK_SKIPPED, cause)
                    )
        settled = simultaneous_rules.settle(conflicts, winners, rule_name=rule_name)
        report_multi.adjudications = [a.report() for a in settled]
        by_object = {c.object_id: c for c in conflicts}
        settled_pairs[:] = [(a.winner_beat, a.loser_beat) for a in settled]
        losing = simultaneous_rules.losing_claims(checked.checked, settled)
        by_beat = {b.beat: b for b in checked.beats}
        for adjudication in sorted(
            {a.loser_beat: a for a in settled}.values(), key=lambda a: a.loser_beat
        ):
            beat = by_beat.get(adjudication.loser_beat)
            if beat is None:
                continue
            actor = read.names.get(adjudication.loser, "Someone")
            conflict = by_object[adjudication.object_id]
            result = simultaneous_rules.attempt_repair(
                beat,
                losing.get(beat.beat, []),
                actor=actor,
                obj=object_names.get(adjudication.object_id, "it"),
                text=state_effects.refusal_of(books[0], checked.beats, beat, actor, conflict)
                if conflict.rules == (STATE_CONFLICT,)
                else None,
            )
            _merge_repair(checked, result)
            staged = turn_stage.get(beat.beat)
            if staged is not None and result.beat is not None:
                turn_stage.replace(beat.beat, replace(staged, text=result.beat.text, verified=()))
        log.debug("simultaneous turn: %d conflicts, %d adjudicated", len(conflicts), len(settled))

    async def begin(conn: AsyncConnection) -> TurnRead:
        nonlocal settings, configuration, cast_
        if op.attempts:
            forget_registries()  # #621: a restart reads the registry as it now stands
            turn_memo.clear()  # #615: and the story-constant reads
        if op.attempts:
            # #659 (FR-CONC-16): a rebase re-check failed, so this attempt runs under every
            # interpretive setting as it stands now (prospective ones as captured).
            now = (await effective_configuration(conn, story_id, validate=False)).settings
            settings = merge_interpretive(settings, now)
            configuration = replace(configuration, settings=settings)
            mode = authority_rules.captured_mode(op, story.settings)
            if mode != authority_rules.mode_of(story.settings):
                # #660: the cast follows a ``player_authority`` changed mid-turn (an
                # ``own_character`` request now renders the character it addresses).
                moved = story.settings.model_copy(update={"player_authority": mode})
                recast = resolve_structured_cast(
                    replace(story, settings=moved), request, settings, story_id
                )
                cast_ = recast if plan is None else _planned_cast(recast, plan)
        clock.reset()
        pins.reset()  # #205: a new attempt reads every external value live again
        reading = time.perf_counter()
        clock.begin("plan")
        read = await read_turn(
            conn,
            story_id,
            cast_,
            request,
            configuration=configuration,
            read_set=read_set,
            story=story,
            # #1113: a progressive turn regenerating after a committed stage reads the story as
            # of its own turn (its stages advanced the turn index), never its own beats.
            regenerating=regenerating.turn
            if regenerating is not None
            else (op.narrative_turn if kept else None),
        )
        timing.assemble_s += time.perf_counter() - reading
        clock.add("plan", time.perf_counter() - reading)
        present_state[:] = [
            tuple(
                c for c in read.present_character_ids if c != read.actor.id and c != read.player_id
            )
        ]
        facts = await runtime_facts(conn)
        stamped[:] = [captured.stamp(facts)]
        op.config_revisions = {
            **(op.config_revisions or {}),
            "generation_settings": read.resolved.model_dump(mode="json"),
            **stamped[0].record(captured.profile_id, captured.version),
            "overrides_revision": configuration.overrides_revision,
        }
        return replace(read, output_viewpoint=viewpoint)

    async def retrieve_for(actor: str, viewpoint_: str, text: str) -> RetrievalResult:
        embeddings = models.embeddings
        async with db.begin() as conn:
            found = await retrieve(
                conn,
                story_id,
                RetrievalQuery(text=text[:2_000] or ".", actor=actor),
                viewpoint=viewpoint_,
                embed=counted_embedder(embeddings.query_embedder(), budget),
                embed_batch=counted_embedder(embeddings.batch_embedder(), budget),
                read_set=read_set,
                lexical=lexical,
                settings=settings,
                lapse_objects=True,  # FR-VERIFY-16 (#1160)
            )
        # NFR-PERF-1's span: the pipeline's own total, the query embedding left out (#153).
        stages.observe("retrieve", found.timings.get("total", 0.0) / 1000)
        return found

    adjudicated: dict[str, tuple[Any, float] | None] = {}
    """#170: the needed exposures the model adjudicated this turn, by id (once per turn)."""
    adjudicating: dict[str, asyncio.Lock] = {}
    """#1117: one lock per exposure id, so two tasks needing it adjudicate it once."""
    context_degradation: list[tuple[str, str]] = []
    adjudicator = adjudicate.ExposureAdjudicator(models, settings, budget, context_degradation)

    async def adjudicate_needed(
        conn: AsyncConnection, item: Any, outcome: Any
    ) -> tuple[Any, float] | None:
        if item.id not in adjudicated:
            # #1117: task-safe; the second task to need an exposure waits for the first's call.
            async with adjudicating.setdefault(item.id, asyncio.Lock()):
                if item.id not in adjudicated:
                    adjudicated[item.id] = await adjudicator(conn, item, outcome)
        return adjudicated[item.id]

    async def adjudicated_only(
        conn: AsyncConnection, item: Any, outcome: Any
    ) -> tuple[Any, float] | None:
        """#1117: a speculative context reads the memo and never adjudicates (a model call,
        a testimony charge and a degradation entry the settled path makes): an exposure not
        adjudicated yet stops the speculation."""
        del conn, outcome
        if item.id in adjudicated:
            return adjudicated[item.id]
        raise speculation.Unsettled("exposure_adjudication")

    async def context_for(
        read: TurnRead,
        narration: Sequence[TurnBeat],
        staged: TurnStage | None = None,
        *,
        scratch: StructuredReadSet | None = None,
        preview: records.Preview | None = None,
    ) -> CharacterContext:
        """The rendering character's context (#170's ``build_context``): this turn's input and
        narration routed like history, retrieval under its viewpoint (the turn's read set,
        embedders counted); #174: in a ``sequential`` turn, the earlier primaries' staged beats
        as it perceived them (``## Just now``). ``scratch`` (#1117): a speculation's own read
        set, its exposures read from the memo only (``adjudicated_only``); ``preview`` (#1117):
        under progressive delivery, its earlier primary's stage as that stage's commit will
        leave the working memory (``speculation.committed_preview``)."""
        embeddings = models.embeddings
        pending = [
            # #572: the player's input with its validated qualifiers (a whisper's non-targets
            # get its envelope), which also fills the render's player-input section.
            *(
                [
                    character_context.PendingBeat(
                        "say", read.actor.id, say, input_qualifiers[0], player=True
                    )
                ]
                if say
                else []
            ),
            *([character_context.PendingBeat("do", read.actor.id, do, player=True)] if do else []),
            # #180: the co_author player's narrated beats, as they happened.
            *(
                character_context.PendingBeat(
                    "say" if n.kind == "say" else "do", n.character_id, n.text
                )
                for n in (authority[0].narrated if authority else ())
            ),
            *(
                character_context.PendingBeat("narration", None, b.text, b.qualifiers)
                for b in narration
            ),
        ]
        state = character_context.TurnState(
            story_id=story_id,
            turn=read.turn,
            settings=settings,
            pending=tuple(pending),
            location_name=read.location_name,
            present=read.present_ids,
            scene_text=read.scene,
            read_set=read_set if scratch is None else scratch,
            embed=counted_embedder(embeddings.query_embedder(), budget),
            embed_batch=counted_embedder(embeddings.batch_embedder(), budget),
            lexical=lexical,
            adjudicate=(adjudicate_needed if scratch is None else adjudicated_only)
            if planner.adjudicates(settings)
            else None,
            stage=staged if staged is not None and staged.beats else None,
            preview=preview,
        )
        building = time.perf_counter()
        async with db.begin() as conn:
            found = await character_context.build_context(conn, read.character.id, state)
        # #182: one render's context, as P-04's multi variant reports it (``context_ms``).
        stages.observe("context", time.perf_counter() - building)
        if found.retrieval is not None:
            # NFR-PERF-1's span: the pipeline's own total, the query embedding left out (#153).
            stages.observe("retrieve", found.retrieval.timings.get("total", 0.0) / 1000)
        return found

    async def generate(op: Operation, read: TurnRead) -> None:
        nonlocal say, do, settings
        budget.resume()  # #1114: a regenerated completion runs on the turn's clock
        captured_level = (op.config_revisions or {}).get("perception_level")
        if captured_level is not None and captured_level != scene_loader.level_of(settings):
            # #214 (S-CONFIG-RACE (g), FR-CONC-16): a perception change re-checked the turn and
            # regenerates it, so its renders route what they hear under the new rules (the
            # interpretive perception settings, as captured again; nothing prospective moves).
            async with db.connect() as conn:
                now = (await effective_configuration(conn, story_id, validate=False)).settings
            settings = settings.model_copy(
                update={
                    "perception": now.perception,
                    "character_knowledge": now.character_knowledge,
                }
            )
        # #180 (FR-RESP-11): the input's spans about other characters, per the story's
        # ``player_authority``, out of the player's own text before anything renders.
        split = authority_rules.split(
            typed_say,
            typed_do,
            # #214: the mode the attempt captured (a regeneration runs under a changed one).
            mode=authority_rules.captured_mode(op, story.settings),
            cast_=story.cast,
            actor_id=read.actor.id,
            present=authority_rules.present_of(story.cast, read.present),
            roles=roles_rt.stored_of(story.cast, story.settings)
            if multi.per_character(settings)
            else None,
        )
        # #598 (FR-RESP-14): how its narration is held to what the narrated character knows,
        # as the attempt captured it (a regeneration after a change runs under the new value).
        captured_knowledge = (op.config_revisions or {}).get("co_author_knowledge")
        split.knowledge = (
            str(captured_knowledge)
            if captured_knowledge in authority_rules.KNOWLEDGE
            else authority_rules.knowledge_of(story.settings)
        )
        split.corrected = corrected_from is not None
        authority[:] = [split]
        # #214: the mode the attempt split its input under, for the rebase re-check.
        authority_rules.remember_mode(read_set, split)
        say, do = split.say, split.do
        input_qualifiers[:] = [perception.Qualifiers()]
        input_repairs.clear()
        if say and request.player_input.whisper_to:
            # #177 (from #161): the player's whisper; a target not in the room is dropped
            # silently (``qualifiers_repaired``), every target dropped leaves an aside. #572:
            # validated here, before any render, so the renders' contexts route the input with it.
            asked = perception.Qualifiers(whisper_to=tuple(request.player_input.whisper_to))
            if scene_loader.level_of(settings) == perception.FULL:
                async with db.connect() as conn:
                    scene_state = await scene_loader.load_scene_state(conn, story_id, read.turn)
                asked, repairs = perception.validate_qualifiers(
                    perception.RouteBeat("say", 1, read.actor.id, asked), scene_state
                )
                input_repairs[:] = list(repairs)
            input_qualifiers[:] = [asked]
        # #541: ``present`` for the output gate is the turn's routing audience, the input's
        # actor and the primaries' co-located sets (``turn_guard``).
        context = await turn_guard(
            db, story_id, read, [p.id for p in (read.characters or (read.character,))]
        )
        policies = output_policies(context, cast_.render_ids)
        rounds.append(1)
        planned.clear()
        structure_failures.clear()
        if not narrating:
            narrating.append(
                bool(read.triggers) and (plan is None or planner.reserve_narrator(budget, plan))
            )
        if read.triggers and not narrating[0]:
            planned.append((planner.NARRATOR_SKIPPED, "budget"))
        narrate = narrating[0] and bool(read.triggers)
        primaries = list(read.characters or (read.character,))
        output_checks = regeneration_cost(policies) - 1
        if len(rounds) > 1:
            # A rebase re-renders: the renders and their extractions again (#156).
            renders = len(primaries) + (1 if narrate else 0)
            if kept:
                # #1113: a progressive turn regenerates from its first uncommitted primary.
                renders = max(1, len(kept[-1].order) - kept_primaries())
            extractions = renders if plan is not None and plan.reservation.extraction else 0
            cost = (
                regeneration_cost(policies)
                + (renders - 1) * (1 + output_checks if len(primaries) > 1 else 1)
                + extractions
            )
            if budget.expired() or not budget.can_afford_unreserved(cost):
                raise RevisionConflict(
                    "the story changed under the turn and its model budget cannot pay to "
                    "generate again",
                    {
                        "current_revision": int(op.base_revision or 0),
                        "attempts": len(op.attempts),
                        "reason": "budget",
                    },
                )
            budget.hold(cost - extractions)
            budget.reserve(EXTRACTION, extractions)
        # #187: the attempt's States (their declarations and values at its start).
        async with db.connect() as conn:
            books[:] = [await state_effects.load(conn, story_id, settings)]
            if books[0].on:
                # #630: an effect's ``consideration`` is validated against the story's entities.
                books[0].index = await load_index(conn, story_id)
            # #194: the world clock as the attempt starts (its renders' time advances, pacing).
            books[0].clock = await clocking.read_clock(conn, story_id)
            # #196: its scheduled events, who is present and whether stops apply.
            schedules[:] = [
                None
                if books[0].clock is None
                else await stopping.read_schedule(conn, story_id, read.turn)
            ]
            # #209: the changes the last turns asked of the consumer with no outcome yet, for
            # the narrator alone (FR-EXT-21 (e)).
            pending_lines = await state_effects.pending_outcomes(
                conn, story_id, read.turn, books[0].names or dict(read.names)
            )
        if books[0].synchronous and progressive.is_progressive(
            story.settings,
            simultaneous=len(primaries) > 1
            and multi.mode_of(story.settings, request) == multi.SIMULTANEOUS,
        ):
            # #1113 (ADR-239): a progressive turn does not take a synchronous provider's staged
            # effects (FR-EXT-16), before anything renders.
            raise progressive.effects_conflict(sorted(books[0].synchronous))
        # #636: a due-event stop's regeneration is planned work: one is reserved (inside the
        # cap, from the remainder) while stops apply and an open event could be crossed.
        budget.release_named(STOP)
        schedule_now = schedules[0]
        if (
            schedule_now is not None
            and schedule_now.stops
            and any(e.status in CROSSABLE for e in schedule_now.events)
        ):
            extraction = 1 if plan is not None and plan.reservation.extraction else 0
            stop_cost = 1 + extraction + output_checks
            if not budget.expired() and budget.can_afford_unreserved(stop_cost):
                budget.reserve(STOP, stop_cost)
        stop_marks.clear()
        surfacing.clear()
        paused_mid_turn[0] = False
        skip_seen.clear()
        skip_text.clear()
        skip_keys.clear()
        skip_decisions.clear()
        refused_skips.clear()
        fluents[0] = None
        clocking.attempt(story_id, books[0].clock)
        book = books[0]
        # #205: the attempt's external reads at the turn's input (every player-visible external
        # State in the actor's scope), outside any transaction; the narrator's tracked values
        # list only what is pinned, and the dry-run reads an external State's pinned value.
        await pins.start(read.turn, read.actor.id)
        book.pin(pins.by_name())
        if book.clock is not None and book.clock.external:
            # #209 (FR-CLOCK-5): an external clock is the value pinned for the turn.
            async with db.connect() as conn:
                book.clock = await clocking.read_clock(conn, story_id)
            clocking.attempt(story_id, book.clock)
        tracked, tracked_syntax = book.narrator_section()
        by_draft: dict[int, Rendered] = {}
        joined = joined_input(say, do)
        base = prompts.RenderSections(
            guidance=read.inputs.guidance,
            instructions=read.inputs.instructions,
            # #173: a partitioned story's seeds are in the partitions, so a character render
            # gets the scenario text without them; the narrator (omniscient) keeps them all.
            scenario_text=read.inputs.shared_scenario_text
            if module_on(settings, belief_transitions.PARTITIONS_MODULE)
            else read.inputs.scenario_text,
            pins=read.inputs.pins,
            segments=read.inputs.segments,
            scene=read.scene,
            # #832 (FR-MULTI-14): who is there but never speaks.
            present_benched=read.present_benched,
            resolution_steering=_steering(read),
            length_target=length_line(read.resolved.max_tokens),
            # #168: the step contract, for a character that keeps its own beliefs.
            belief_steps=module_on(settings, belief_transitions.PARTITIONS_MODULE),
            # #265 (FR-IMG-6): the illustrate hints, asked of every beat render when auto.
            illustrate_instruction=auto_images.STRUCTURED_ILLUSTRATE_INSTRUCTION
            if illustration.instructs
            else "",
            # #1108: under ``commitment.salience = declared`` the render declares its salience.
            salience_instruction=SALIENCE_INSTRUCTION
            if salience.salience_mode(settings) == "declared"
            else "",
        )
        budget_tokens = settings.render.prompt_token_budget
        max_beats = settings.render.max_beats
        cast_ids = list(read.names)
        # #464 (FR-RESP-3): the renders are held to the requested length, counted over the
        # beats the output viewpoint receives.
        max_chars = length_chars(read.resolved.max_tokens)
        hidden = frozenset() if is_omniscient(viewpoint) else PRIVATE_KINDS
        narrator_sections = replace(
            base,
            scenario_text=read.inputs.scenario_text,
            director_notes=read.director,
            working_memory=read.narrator_memory,
            tracked=tracked,
            tracked_syntax=tracked_syntax,
            # #208: the pinned provider values, fenced data for the narrator alone.
            external=pins.blocks() if book.on else (),
            # #209: the requests with no outcome yet, a hint for the narrator alone.
            pending_outcomes=pending_lines,
            # #194: the time contract, when the story runs the world clock.
            clock_contract=books[0].clock is not None,
            # #200 (FR-CLOCK-11): the objective time, the narrator's alone.
            clock_now=clocking.now_text(books[0].clock),
            # #197 (FR-CLOCK-18): after a possibly_due pause, the narrator alone is steered to
            # establish the current time (never a character's context).
            # #1059: the author direction framed for the narrator.
            resolution_steering=_steering(
                read, narrator=True, establish_time=_establish_time(schedules[0])
            ),
        )
        if _steers_cut(read, establish_time=_establish_time(schedules[0])):
            # #1122: steers that fit one at a time but not together were cut, not a 500.
            planned.append((STEERS_CUT, "steering"))
        # #174 (FR-MULTI-6): the primaries' order, the request's or the director's.
        ordered = multi.Ordered(tuple(p.id for p in primaries), multi.REQUEST)
        if kept:
            # #1113: a progressive regeneration keeps the order its committed stages followed.
            ordered = kept[-1].ordered
        elif len(primaries) > 1 and multi.order_of(story.settings, request) == multi.DIRECTOR:
            ordered = await multi.director_order(
                models,
                primaries,
                actor=read.actor,
                say=say,
                do=do,
                guidance=read.inputs.guidance,
                instructions=read.inputs.instructions,
                scenario_text=read.inputs.scenario_text,
                director_notes=read.director,
                scene=read.scene,
                recent=read.narrator_memory,
                budget=budget,
                params=ModelParams(
                    temperature=read.resolved.temperature, top_p=read.resolved.top_p
                ),
            )
            planned.extend(ordered.degradation)
        by_id = {p.id: p for p in primaries}
        order = [by_id[i] for i in ordered.order]
        mode = multi.mode_of(story.settings, request)
        # #175 (FR-MULTI-5,8): several primaries in ``simultaneous`` mode render against the
        # turn's starting state, verified alone, then adjudicated.
        simultaneous = len(order) > 1 and mode == multi.SIMULTANEOUS
        simultaneous_turn[0] = simultaneous
        turn_stage = TurnStage(
            op.operation_id,
            read.turn,
            mode=multi.SIMULTANEOUS if simultaneous else multi.SEQUENTIAL,
        )
        staging[:] = [turn_stage]
        # #1112 (ADR-236): under ``delivery = progressive`` each primary's beats are final when
        # it settles (``orchestrator.structured.progressive``); never in a simultaneous turn.
        progressive_turn = progressive.is_progressive(story.settings, simultaneous=simultaneous)
        early = (
            progressive.early_delivery_of(story.settings, configuration.profile_id)
            if progressive_turn
            else progressive.OFF
        )
        """#1164 (ADR-258): ``lead`` when the first speaker's clean leading beats commit early;
        #1174 (ADR-261): ``stream`` when its render streams and its lead commits beat by beat."""
        stream_lead = progressive.StreamState()
        """#1174: the first render's stream under ``stream`` (this attempt's)."""
        parts: list[progressive.Part] = []
        """#1112: each primary's beats as it settled, in settle order (ADR-243: as it commits,
        without the fallback lines dropped while it was held)."""
        held: list[SimpleNamespace] = []
        """ADR-243: the settled primaries not committed yet, in order: from the first whose part
        keeps a safe fallback line a later line of its speaker could still drop
        (``holds_fallback``), each with its settled beats and the loop's state at its settle."""
        reconciliations: list[reconcile_rules.Reconciliation] = []
        """#1112: each primary's reconciliation against the beats settled before it."""
        if progressive_turn:
            state_settled.clear()
            if not unsettled_before:
                async with db.connect() as conn:
                    unsettled_before.append(await _unsettled_before(conn, story_id, read.turn))
            if unsettled_before[0] and not kept:
                # #1114 (ADR-241): the turn before ended ``settlement_incomplete``: this one
                # read the story without its epistemic records.
                planned.append((PRIOR_SETTLEMENT_INCOMPLETE, "settlement"))

        async def settle_primary(
            k: int, checked_k: Checked, earlier: Checked | None, fixed: frozenset[int] = frozenset()
        ) -> Checked:
            """#1112 (ADR-236): the steps that run over the whole turn under ``whole`` delivery,
            run over primary ``k``'s beats at its settle: its reconciliation against the beats
            settled before it (a fixed overlay: its own beat is the one rewritten), its State
            settlement and its perception validation. ``fixed`` (#1164, ADR-258): its delivered
            lead, a fixed overlay inside its own render."""
            firsts_k = [
                f for f in (turn_stage.render_of(p.id) for p in order[: k + 1]) if f is not None
            ]
            reconciliations.append(
                await reconcile_checked(
                    db,
                    story_id,
                    read,
                    checked_k,
                    mode=multi.SEQUENTIAL,
                    order=[p.id for p in order],
                    firsts=firsts_k or [2],
                    earlier=earlier,
                    fixed=fixed,
                )
            )
            if book.on:
                settle_states(
                    checked_k,
                    turn_stage,
                    frozenset(b.beat for b in checked_k.beats if b.beat not in fixed)
                    if fixed
                    else None,
                )
            return await validate_perception(
                db,
                story_id,
                read,
                checked_k,
                settings,
                earlier=() if earlier is None else earlier.beats,
                fixed=fixed,
            )

        turn_narration: list[TurnBeat] = []
        """#175: the narrator's narration, part of the starting state every primary sees."""
        report_multi = multi.MultiReport(
            mode=mode,
            order=[p.id for p in order],
            order_source=ordered.source,
            deferred=list(plan.deferred) if plan is not None else [],
            # #1110: the story's primary selection, when it selects.
            selected=None if cast_.selected is None else list(cast_.selected),
            demoted=list(cast_.demoted),
        )
        multis[:] = [report_multi]
        if plan is not None and plan.reduced:
            planned.append((planner.PRIMARIES_REDUCED, "budget"))
        if report_multi.deferred:
            planned.append((planner.PRIMARIES_DEFERRED, "budget"))
        if plan is not None and plan.deferred_fixed:
            planned.append((planner.PRIMARY_DEFERRED, "budget"))
        sequential = len(order) > 1
        # #176 (FR-MULTI-7): every present character's role for the turn.
        turn_roles: roles_rt.TurnRoles | None = None
        if multi.per_character(settings):
            turn_roles = roles_rt.resolve(
                story.cast,
                present_ids=read.present_character_ids,
                present_names=read.present,
                rendering=[p.id for p in order],
                actor_id=read.actor.id,
                request=request,
                story=story.settings,
                settings=settings,
                reduced=() if plan is None else plan.reduced,
                deferred=() if plan is None else plan.deferred,
                deferred_fixed=() if plan is None else plan.deferred_fixed,
            )
        if turn_roles is not None and book.on:
            # #187 (FR-MULTI-9): a reaction naming a tracked State escalates.
            turn_roles.state_terms = book.state_words()
        roles_state[:] = [] if turn_roles is None else [turn_roles]
        cast_by_id = {c.id: c for c in story.cast}
        extraction_each = 1 if plan is not None and plan.reservation.extraction else 0

        def afford_escalation() -> bool:
            """#176 (FR-MULTI-10): one more primary render, its first output check and its
            extraction, from what no reservation holds (held now when they fit)."""
            cost = 1 + output_checks + extraction_each
            if budget.expired() or not budget.can_afford_unreserved(cost):
                return False
            budget.hold(1 + output_checks)
            budget.reserve(EXTRACTION, extraction_each)
            return True

        def character_prompt(
            read_k: TurnRead, constraints: tuple[str, ...], first: bool
        ) -> tuple[Any, dict[str, Any]]:
            """A character render's prompt sections and ``character_inputs``'s further arguments
            (#1117: a speculative render's prompt, rebuilt once the earlier primary settles, is
            built the same way). The caller calls ``prompts.character_inputs`` itself, so the
            character-context gate sees the render's inputs built in the same function
            (NFR-PRIV-4, #170)."""
            steer = (prompts.TIME_STEERING,) if paused_mid_turn[0] and not first else ()
            sections = replace(
                base,
                constraints=(*constraints, *due_for(read_k.character.id), *steer),
                # #1167 (ADR-259): the opener steer, only where a lead can be delivered early.
                opener_instruction=opener_for(first, early),
            )
            extra: dict[str, Any] = {
                "budget": budget_tokens,
                "others_present": () if turn_roles is None else turn_roles.others_present(),
                "interjections": turn_roles is not None and turn_roles.interjections,
                "player_requests": split.requests_for(read_k.character.id),
            }
            return sections, extra

        def schema_basis() -> tuple[Any, ...]:
            """#1117: what a character render's schema is built from beyond the turn's fixed
            inputs (compared before a speculative render is adopted)."""
            return (
                book.tracked(),
                book.level,
                book.clock_level,
                book.clock_fixed,
                id(book.index),
                dict(read.names),
            )

        def replace_unextractable(
            read_k: TurnRead, rendered: Rendered, start: int
        ) -> tuple[Rendered, bool]:
            """NFR-PERF-7 step 7 (#156): the renders' reserved extraction cannot start before
            the deadline, so nothing they said is released: the safe fallback replaces them
            before detection (its own record is layers a and b)."""
            replaced = (
                plan is not None
                and plan.reservation.extraction > 0
                and rendered.finish_reason != "fallback"
                and not budget.can_start(EXTRACTION)
            )
            if replaced:
                fallback_k = lite._fallback_lines(
                    read.inputs, ResolvedCast(actor=read.actor, render=(read_k.character,))
                )
                rendered = _replaced_render(read_k, fallback_k, policies, start=start)
                planned.append((planner.BEAT_REPLACED, "deadline"))
            return rendered, replaced

        async def streams_first(schema_: type[RenderedBeats]) -> bool:
            """#1174 (ADR-261): whether the first render streams its lead (the turn's first
            attempt at its first primary under ``stream``); otherwise the turn behaves as
            ``lead``: the narrator renders first, the co-author player narrates, a primary is
            committed or held, a model-assisted output policy reads the whole render (FR-GUARD-9),
            or the endpoint does not stream (``stream_mode``). #1177: a schema declaring salience
            or illustration hints streams too: those render-level fields come after the beats,
            and only the render's end reads them (``stream_reconciled``)."""
            if early != progressive.STREAM or kept or held or merged is not None:
                return False
            if narrate or split.narrated:
                return False
            if any(isinstance(p.rule, ModelAssistedRule) for p in policies):
                return False
            found = await models.stream_mode("generation")
            if found != "used":
                # #1177: the render is sent whole, as one the endpoint or adapter cannot stream.
                stream_lead.outcome = found
                count_stream(found)
            return found == "used"

        def stream_timing() -> dict[str, Any]:
            """#1177 (ADR-261): ``multi.lead``'s ``stream``, ``first_beat_ms`` and ``ttft_ms``
            for this attempt's first render (the times only when it streamed), from the
            request's acceptance; the first beat is observed once per turn
            (``epistrel_turn_first_beat_seconds``)."""
            marks = stream_lead.marks
            streamed = stream_lead.outcome == "used"
            first_beat = (
                timing.acceptance_ms_at(marks.first_beat)
                if streamed and marks.first_beat is not None
                else None
            )
            ttft = (
                timing.acceptance_ms_at(marks.first_token)
                if streamed and marks.first_token is not None
                else None
            )
            if first_beat is not None and not first_beat_observed:
                first_beat_observed.append(True)
                stages.observe_first_beat(first_beat / 1000)
            return {"stream": stream_lead.outcome, "first_beat_ms": first_beat, "ttft_ms": ttft}

        async def stream_lead_restart() -> None:
            """#1174: a structured retry of the streamed render. Before a delivery, no lead
            streams from the retry (the render's end decides it, as under ``lead``). #1176:
            after one, the retry is not made: the tail is validated beat by beat
            (``stream_tail``)."""
            if stream_lead.lead is not None:
                raise _TailInvalid
            stream_lead.stop()

        def stream_tail(schema_: type[RenderedBeats], exc: Exception) -> tuple[RenderedBeats, int]:
            """#1176 (ADR-261 decision 3): the streamed render after its delivered lead, when
            its stream was cut or its reply failed validation: the delivered beats and every
            complete beat received after them that validates on its own; the others are
            dropped (``stream_tail_dropped``, cause ``invalid_structure``, for a reply that
            failed validation). A cut after the deadline passed ends the turn ``incomplete``
            (ADR-239). Answers the render and its structural retries (one for a failed
            reply)."""
            invalid = isinstance(exc, _TailInvalid) or (
                isinstance(exc, ModelUnavailable) and exc.reason == INVALID_STRUCTURE
            )
            if not invalid and budget.expired():
                raise progressive.Stopped(progressive.DEADLINE) from exc
            taken = list(stream_lead.decls)
            dropped = 0
            for index, raw in enumerate(stream_lead.received[len(taken) :], start=len(taken)):
                decl = stream_beat(raw, index, schema_)
                if decl is None:
                    dropped += 1
                else:
                    taken.append(decl)
            cause = progressive.TAIL_INVALID_STRUCTURE if invalid else progressive.TAIL_STREAM_CUT
            if invalid and dropped:
                planned.append((progressive.STREAM_TAIL_DROPPED, cause))
            stream_lead.tail = (dropped, cause)
            if lead_state:
                lead_state[0] = replace(
                    lead_state[0],
                    tail=stream_lead.tail,
                    stop=lead_state[0].stop if invalid else progressive.STOP_STREAM_CUT,
                )
            return schema_.model_construct(beats=taken), int(invalid)

        async def stream_lead_beat(
            raw: Any,
            n: int,
            *,
            read_k: TurnRead,
            schema_: type[RenderedBeats],
            start_: int,
            used_: int,
            base_: Rendered,
        ) -> None:
            """#1174 (ADR-261): one complete beat of the streamed first render (``n`` from 0):
            validated (``stream_beat``, ``hold_length``), stopped by the lead rule's static
            checks and ADR-261's waits, and once the run holds a ``say`` or ``do`` of the
            speaker, gated by the deterministic output policies, checked (phase A over the
            beats so far, ``find_lead``) and committed as the first speaker stage, while the
            render streams. A beat that ends the run stops the streamed lead: the render's end
            decides the lead, as under ``lead``. A malformed beat does too (#1176:
            ``malformed``). #1175: a first beat the extraction reads is extracted at once, on
            its own, from a slot reserved for it (``budget`` when the budget cannot fund it);
            its claims, and the delivered beats', are the whole render's check's
            (``StreamState.fixed``)."""
            if stream_lead.stopped or stream_lead.lead is not None:
                return
            decl = stream_beat(raw, n, schema_)
            if decl is None:
                stream_lead.stop(progressive.STOP_MALFORMED)
                return
            stream_lead.decls.append(decl)
            partial_render = schema_.model_construct(beats=list(stream_lead.decls))
            held_render, _, dropped = hold_length(
                partial_render, max_chars, hidden=hidden, used=used_
            )
            if dropped:
                stream_lead.stop()  # past the requested length: the render drops it
                return
            made, made_sketches = _beats_of(
                held_render, start=start_, actor=read_k.character.id, narrator=False
            )
            newest = made[-1]
            if (
                lead_static(newest) is not None
                or lead_skips(newest) is not None
                or progressive.stream_waits(newest)
            ):
                stream_lead.stop()
                return
            speaker = read_k.character.id
            if not (newest.kind in (SAY, DO) and newest.character_id == speaker):
                return  # the run goes on: a lead holds a say or a do
            if roles_state and roles_rt.narrates_reaction(newest, speaker, roles_state[0]):
                # #1195 (ADR-270): a reaction narrated in the lead is the reaction rules' to
                # decide (FR-MULTI-9), at the render's end, as under ``lead``.
                stream_lead.stop()
                return
            if deterministic_check("\n".join(b.text for b in made), policies).violations:
                stream_lead.stop()  # the output gate would reject the run (FR-GUARD-2)
                return
            prefix_rendered = replace(base_, beats=made, sketches=made_sketches)
            # #1194: one turn's minted names, shared by every early check and the whole render's
            # check, so a fixed claim's minted id always has its name.
            minted = stream_lead.introductions or Introductions()
            async with turn_check(
                db,
                models,
                story_id,
                read_k,
                prefix_rendered,
                say=say,
                do=do,
                operation_id=op.operation_id,
                read_set=read_set,
                configuration=configuration,
                budget=budget,
                clock=StageClock(),
                introductions=minted,
                release_extraction=False,
                settle_salience=False,
                staged_beliefs=turn_stage.accepted(speaker),
                earlier_cites=True,
            ) as check:
                if check.unknown_names(newest.beat):
                    stream_lead.stop()  # a person the render may introduce after its beats
                    return
                if not check.prefix_ok(newest.beat):
                    # #1175 (ADR-261 decision 1): the extraction reads the run. Only the
                    # render's first beat, alone, is extracted early; otherwise the render's
                    # end decides, as under ``lead``.
                    if len(made) != 1 or newest.beat != start_:
                        stream_lead.stop()
                        return
                    if budget.expired() or not budget.can_afford_unreserved(1):
                        stream_lead.stop(progressive.STOP_BUDGET)
                        return
                    budget.reserve(EXTRACTION, 1)
                    states = await check.extract_ahead()
                    if not states or any(v != "ran" for v in states.values()):
                        stream_lead.stop()  # it failed: the whole check extracts the beat
                        return
                    stream_lead.extracted.update(states)
                    stream_lead.fixed.update(check.claims_of([newest.beat]))
                    stream_lead.fixed_beats[newest.beat] = newest
                    # #1194: its claims are the whole render's, so are the names they minted,
                    # whether or not the lead commits.
                    stream_lead.introductions = minted
                lead, lead_checked = await find_lead(check, speaker, read_k, prefix_rendered, False)
                if check.verifier is not None:
                    stream_lead.verifiers.append(check.verifier)
                if lead_checked is None or lead.numbers != {b.beat for b in made}:
                    stream_lead.stop()
                    return
                lead = replace(lead, stop=progressive.STOP_NONE, mode=progressive.STREAM)
                lead_state[:] = [lead]
                count_lead(lead.outcome())
                lead_rendered = replace(prefix_rendered, beats=list(lead.beats))
                part = progressive.Part(0, speaker, lead.beats)
                parts.append(part)
                progressive.settled(op.operation_id, part)
                await commit_part(op, read, 0, speaker, lead_rendered, lead.beats, lead_checked)
                kept.append(SimpleNamespace(primary=0, lead=True))
                stream_lead.lead = lead
                stream_lead.raw = tuple(made)
                stream_lead.introductions = minted
                # #1176: the delivered beats' claims are the whole render's check's.
                stream_lead.fixed.update(check.claims_of(lead.numbers))
                stream_lead.fixed_beats.update({b.beat: b for b in made})
                # #1177: and so is their verification, never made again after the commit.
                stream_lead.adopted = Adopted.of(check, lead.last)

        prefetch_for: list[TurnRead] = []
        """#1137: the render whose check environment is read once its model call starts."""
        prefetching: list[asyncio.Task[Prefetched]] = []
        """#1137: that environment, being read."""

        async def render_primary(
            k: int,
            read_k: TurnRead,
            start: int,
            *,
            prebuilt: CharacterContext | None = None,
            spec: speculation.Speculation | None = None,
        ) -> tuple[Rendered, Gated, bool]:
            """Primary ``k``'s render (the narrator's first, when it renders, before the first
            primary), gated by #68's output check; ``True`` when the deadline replaced it.
            ``prebuilt`` (#1117): its first attempt's context, already built. ``spec`` (#1117):
            a speculative render against ``spec``'s provisional stage and read set, which
            raises instead of releasing a fallback and leaves the deadline's replacement to its
            adoption."""
            first = k == 0
            fallback_k = lite._fallback_lines(
                read.inputs, ResolvedCast(actor=read.actor, render=(read_k.character,))
            )

            async def draft_guard(draft: Draft) -> Any:
                # #571: the draft's own beats are routed too, so a narration located in a
                # minor's room makes her present for it; earlier primaries' beats as at k > 0.
                drafted = by_draft.get(id(draft))
                if spec is not None:
                    # #1117: the earlier primary's beats are unchecked yet: routed as drafted.
                    found = await turn_guard(
                        db,
                        story_id,
                        read,
                        list(spec.order),
                        spec.before,
                        [*spec.raw, *(() if drafted is None else drafted.beats)],
                        {**spec.raw_sketches, **({} if drafted is None else drafted.sketches)},
                    )
                    spec.guards.append(found)
                    return found
                return await turn_guard(
                    db,
                    story_id,
                    read,
                    [p.id for p in order],
                    None if simultaneous or merged is None else merged,
                    () if drafted is None else drafted.beats,
                    None if drafted is None else drafted.sketches,
                )

            async def produce(constraints: tuple[str, ...], attempt: int) -> Draft:
                assembling = time.perf_counter()
                params = render_params(
                    ModelParams(
                        temperature=raised_temperature(read.resolved.temperature, attempt),
                        top_p=read.resolved.top_p,
                    ),
                    read.resolved.max_tokens,
                )
                retrievals: list[RetrievalResult] = []
                renders: list[tuple[RenderedBeats, list[TurnBeat]]] = []
                beats: list[TurnBeat] = []
                sketches: dict[int, list[PropositionSketch]] = {}
                retries = 0
                narration: list[TurnBeat] = []
                narrator_inputs: GenerationInputs | None = None
                next_beat = start
                used = 0
                if narrate and first:
                    narr_retrieval = await retrieve_for(NARRATOR, OMNISCIENT, joined)
                    retrievals.append(narr_retrieval)
                    retrieved, canon = _canon_lines(narr_retrieval, None)
                    sections = replace(
                        narrator_sections,
                        retrieved=tuple(retrieved),
                        canon=tuple(canon),
                        constraints=(*constraints, *due_for(None)),
                    )
                    timing.assemble_s += time.perf_counter() - assembling
                    narrator_inputs = prompts.narrator_inputs(
                        sections, read.actor, say=say, do=do, budget=budget_tokens
                    )
                    rendering[:] = [NARRATOR_VARIANT]
                    with budget.charging(NARRATOR_RENDER):
                        narr, n = await render_beats(
                            models,
                            narrator_inputs,
                            render_schema(
                                actor_id=None,
                                player_id=read.player_id,
                                cast_ids=cast_ids,
                                cast_names=read.names,
                                max_beats=max_beats,
                                states=book.tracked(),
                                states_level=book.level,
                                clock_level=book.clock_level,
                                clock_fixed=book.clock_fixed,
                                items=book.names_item,
                                illustrate=bool(sections.illustrate_instruction),
                                declare_salience=bool(sections.salience_instruction),
                            ),
                            variant=NARRATOR_VARIANT,
                            params=params,
                            budget=budget,
                        )
                    retries += n
                    narr, used, _ = hold_length(narr, max_chars, hidden=hidden)
                    made, found_sketches = _beats_of(
                        narr, start=next_beat, actor=None, narrator=True
                    )
                    beats += made
                    sketches.update(found_sketches)
                    renders.append((narr, made))
                    narration = [b for b in made if b.kind == NARRATION]
                    turn_narration[:] = narration
                    next_beat += len(made)
                assembling = time.perf_counter()
                # #170 (NFR-PRIV-4): the character's knowledge sections, built structurally;
                # #174: a later primary's with the staged beats before it; #175: in a
                # simultaneous turn every primary's from the starting state (the input and the
                # narration), with no staged beat of this turn. #1117: a speculative render's
                # against its provisional stage, into its own read set.
                if prebuilt is not None and attempt == 0:
                    knowing = prebuilt
                else:
                    knowing = await context_for(
                        read_k,
                        turn_narration if simultaneous and not first else narration,
                        None
                        if first or simultaneous
                        else (turn_stage if spec is None else spec.stage),
                        scratch=None if spec is None else spec.read_set,
                        preview=None if spec is None else spec.preview,
                    )
                if spec is not None and attempt == 0 and spec.log is not None:
                    spec.context_mark = len(spec.log.calls)
                if knowing.retrieval is not None:
                    retrievals.append(knowing.retrieval)
                sections, extra = character_prompt(read_k, constraints, first)
                inputs: GenerationInputs = prompts.character_inputs(
                    knowing, sections, read_k.character, read.actor, **extra
                )
                # #994: the lines this prompt showed, for the commit's cite resolution.
                knowing = replace(knowing, cite_lines=prompts.cite_lines(knowing, inputs))
                if spec is None:
                    timing.assemble_s += time.perf_counter() - assembling
                    rendering[:] = [read_k.character.id]
                if spec is None and prefetch_for and prefetch_for[0] is read_k:
                    # #1137: the check's reads start with the render's model call.
                    prefetch_for.clear()
                    prefetching[:] = [
                        asyncio.create_task(
                            prefetch_env(
                                db,
                                story_id,
                                read_k,
                                read_set=read_set,
                                configuration=configuration,
                            )
                        )
                    ]
                char_schema = render_schema(
                    actor_id=read_k.character.id,
                    player_id=read.player_id if read.player_id != read_k.character.id else None,
                    cast_ids=cast_ids,
                    cast_names=read.names,
                    max_beats=max_beats,
                    states=book.tracked(),
                    states_level=book.level,
                    clock_level=book.clock_level,
                    clock_fixed=book.clock_fixed,
                    items=book.names_item,
                    illustrate=bool(sections.illustrate_instruction),
                    declare_salience=bool(sections.salience_instruction),
                )
                if first and stream_lead.lead is not None:
                    # #1176 (ADR-261 decision 3): a regeneration after the streamed lead was
                    # delivered could drop or contradict it: the draft's violating tail beats
                    # are repaired instead (``render_primary``).
                    raise _TailGated
                if first and spec is None and attempt == 0 and await streams_first(char_schema):
                    # #1174 (ADR-261): the first render streams; its lead may commit before it
                    # ends (``stream_lead_beat``).
                    stream_lead.streamed = True
                    _, _, streaming_messages = models.prepare(
                        "generation", inputs, variant=STRUCTURED
                    )
                    beat_hook = partial(
                        stream_lead_beat,
                        read_k=read_k,
                        schema_=char_schema,
                        start_=next_beat,
                        used_=used,
                        base_=Rendered(
                            beats=[],
                            sketches={},
                            introductions=[],
                            retrievals=list(retrievals),
                            attempts=1,
                            narrator=False,
                            prompt_hash=prompt_hash(streaming_messages),
                            finish_reason="stop",
                            character_inputs=inputs,
                            steps=[],
                            steps_beat=next_beat,
                            context=knowing,
                            contexts=[knowing],
                        ),
                    )
                    stream_lead.received.clear()
                    try:
                        char_render, n, outcome_ = await render_beats_stream(
                            models,
                            inputs,
                            char_schema,
                            variant=STRUCTURED,
                            params=params,
                            budget=budget,
                            on_beat=beat_hook,
                            on_restart=stream_lead_restart,
                            received=stream_lead.received,
                            marks=stream_lead.marks,
                        )
                    except (_TailInvalid, ModelUnavailable) as exc:
                        if stream_lead.lead is None:
                            raise  # #1176: before any delivery, today's path
                        char_render, n = stream_tail(char_schema, exc)
                        outcome_ = "used"
                    stream_lead.outcome = outcome_  # #1177: multi.lead.stream
                    # #1174: an endpoint that refused ``stream`` answered whole: as ``lead``.
                    stream_lead.streamed = outcome_ == "used"
                else:
                    char_render, n = await render_beats(
                        models,
                        inputs,
                        char_schema,
                        variant=STRUCTURED,
                        params=params,
                        budget=budget,
                    )
                retries += n
                char_render, _, _ = hold_length(char_render, max_chars, hidden=hidden, used=used)
                char_start = next_beat
                made, found_sketches = _beats_of(
                    char_render, start=next_beat, actor=read_k.character.id, narrator=False
                )
                beats += made
                sketches.update(found_sketches)
                renders.append((char_render, made))
                taken = {name.casefold(): cid for cid, name in read.names.items()}
                intros, repairs, denied = await _introductions(
                    models, read_k, renders, taken, base, params=params, budget=budget
                )
                _, _, messages = models.prepare("generation", inputs, variant=STRUCTURED)
                log_ = calls if spec is None or spec.log is None else spec.log
                rendered = Rendered(
                    beats=beats,
                    sketches=sketches,
                    introductions=intros,
                    retrievals=retrievals,
                    attempts=attempt + 1,
                    structure_retries=retries,
                    age_repairs=repairs,
                    denied_introductions=denied,
                    latent_holder_repairs=sum(r.latent_holder_repairs for r, _ in renders),
                    clock_effects_dropped=sum(r.clock_effects_dropped for r, _ in renders),
                    narrator_kinds_dropped=sum(r.narrator_kinds_dropped for r, _ in renders),
                    foreign_beats_dropped=sum(r.foreign_beats_dropped for r, _ in renders),
                    narrator=narrate and first,
                    model=log_.calls[-1].model if log_.calls else None,
                    prompt_hash=prompt_hash(messages),
                    finish_reason="stop",
                    character_inputs=inputs,
                    narrator_inputs=narrator_inputs,
                    steps=list(char_render.steps),
                    steps_beat=char_start,
                    context=knowing,
                    contexts=[knowing],
                    reactions=list(char_render.reactions),
                )
                draft = Draft(
                    text="\n".join(b.text for b in beats),
                    model=rendered.model,
                    prompt_hash=rendered.prompt_hash,
                    finish_reason=rendered.finish_reason,
                )
                for retrieval in retrievals:
                    draft = _with_context(draft, retrieval)
                by_draft[id(draft)] = rendered
                if first and spec is None and attempt == 0:
                    stream_lead.first = draft  # #1176: what a rejected tail repairs from
                return draft

            gating = time.perf_counter()
            if spec is None:
                clock.begin("render")
            try:
                outcome = await gate_output(
                    models,
                    context if spec is None else spec.context,
                    policies,
                    produce,
                    budget=budget,
                    retry_budget=lite.polish_budget(settings),
                    fallback=fallback_k,
                    implicate=Implicator(
                        db,
                        story_id,
                        turn_operation_id=op.operation_id,
                        threshold=threshold_of(settings),
                        policies=policies,
                    ),
                    withheld=partial(refuse_withheld, db),
                    context_of=draft_guard,
                )
            except _TailGated:
                # #1176: the regeneration the gate asked for is not made; its held calls go
                # back, as the gate gives back what a check leaves.
                budget.release_to(0)
                outcome = None
            except ModelUnavailable as exc:
                unafforded = exc.reason == RENDER_UNAFFORDED
                if (
                    spec is not None
                    or not (unafforded or exc.reason == INVALID_STRUCTURE)
                    or len(order) < 2
                ):
                    raise
                if unafforded and progressive_turn and (kept or held):
                    # #1113 (ADR-236): after a committed stage, the turn ends incomplete
                    # (ADR-243: a held primary commits first, its fallback line final).
                    assert merged is not None  # noqa: S101 - a primary settled
                    await release(merged)
                    raise progressive.Stopped(progressive.BUDGET) from exc
                # #1092 (FR-MULTI-11, FR-GUARD-6, FR-MODEL-6): with several primaries, one
                # whose render never validated releases its safe fallback line (never its
                # answer) instead of failing the turn and every other primary's render. A
                # render the call budget could not afford does too, as a budget fallback: no
                # answer was judged, so no structure failure is recorded.
                if unafforded:
                    log.warning(
                        "structured turn %s: render %s could not be afforded by the call "
                        "budget; released its safe fallback",
                        op.operation_id,
                        rendering[0] if rendering else None,
                    )
                else:
                    record = failure_record(exc, rendering[0] if rendering else None)
                    structure_failures.append(record)
                    planned.append((RENDER_INVALID_STRUCTURE, "structure"))
                    log.warning(
                        "structured turn %s: render %s never validated after %s attempts "
                        "(%s); released its safe fallback; structural errors: %s",
                        op.operation_id,
                        record["render"],
                        record["attempts"],
                        record["reason"],
                        record["structural_errors"],
                    )
                released_k = _replaced_render(read_k, fallback_k, policies, start=start)
                line = released_k.beats[0].text
                source: FallbackSource = next(
                    (s for s, t in fallback_k.candidates() if t == line), "last_resort"
                )
                timing.policy_check_s += time.perf_counter() - gating
                clock.add("render", time.perf_counter() - gating)
                return (
                    released_k,
                    Gated(
                        draft=Draft(text=line),
                        fallback_used=True,
                        fallback_source=source,
                        fallback_cause=CALL_BUDGET if unafforded else STRUCTURE_CAUSE,
                    ),
                    False,
                )
            if (
                first
                and stream_lead.lead is not None
                and (outcome is None or outcome.fallback_used)
            ):
                # #1176 (ADR-261 decision 3): the gate rejected the draft after the streamed
                # lead was delivered: the draft stands, its violating tail beats repaired on
                # their own after its check (``gate_flags``), never the whole render again.
                stream_lead.gated = True
                first_draft: Draft = stream_lead.first
                outcome = Gated(
                    draft=first_draft,
                    # The draft's rejection, as the gate recorded it (its audit event).
                    rejected=(
                        Rejected(
                            first_draft.text,
                            deterministic_check(first_draft.text, policies),
                            OUTPUT_POLICY,
                            0,
                        ),
                    )
                    if outcome is None
                    else outcome.rejected,
                    attempts=1,
                )
            assert outcome is not None  # noqa: S101 - only a delivered stream leaves none
            if spec is not None:
                # #1117: booked when it is adopted; never released as a fallback.
                spec.render_s = time.perf_counter() - gating
                found_render = by_draft.get(id(outcome.draft))
                if found_render is None or outcome.fallback_used:
                    raise speculation.Unsettled("fallback")
                return found_render, outcome, False
            timing.policy_check_s += time.perf_counter() - gating
            clock.add("render", time.perf_counter() - gating)
            rendered = by_draft.get(id(outcome.draft))
            if rendered is None or outcome.fallback_used:
                # The safe fallback: one say of the rendering character, nothing else.
                rendered = Rendered(
                    beats=[
                        TurnBeat(
                            kind="say",
                            beat=start,
                            text=outcome.draft.text,
                            character_id=read_k.character.id,
                        )
                    ],
                    sketches={},
                    introductions=[],
                    retrievals=[],
                    finish_reason="fallback",
                )
            rendered, replaced = replace_unextractable(read_k, rendered, start)
            return rendered, outcome, replaced

        # #1117 (ADR-240): next-speaker speculation, in a sequential turn with several primaries.
        speculating = speculation.enabled(story.settings) and not simultaneous and len(order) > 1
        spec_report = speculation.Report()
        pending_spec: list[speculation.Speculation] = []
        """The speculation started for the next primary, until that primary's turn comes."""

        async def speculate(spec: speculation.Speculation, k1: int, read_k1: TurnRead) -> Any:
            """#1117: primary ``k1``'s context, render and first output check, in an isolated
            budget branch with its own call log, against ``spec``'s provisional stage."""
            with budget.branch(isolated=True), recording() as log:
                spec.log = log
                if not budget.try_optional(SPECULATION, 1 + output_checks):
                    raise speculation.Unafforded
                spec.granted = True
                spec.context = await turn_guard(
                    db, story_id, read, list(spec.order), spec.before, spec.raw, spec.raw_sketches
                )
                rendered_s, outcome_s, _ = await render_primary(k1, read_k1, spec.start, spec=spec)
                return rendered_s, outcome_s

        def start_speculation(k: int, rendered_k: Rendered, start: int) -> None:
            """#1117: after primary ``k``'s output gate, start primary ``k + 1``'s render as a
            task against ``k``'s unchecked beats, when the remainder affords it (its render and
            first output checks, leaving one call per optional kind the profile runs) and the
            deadline lets it start (``try_optional``, in the task's own branch)."""
            nxt = order[k + 1]
            cost = 1 + output_checks
            if not budget.can_start(SPECULATION) or not budget.can_afford_unreserved(
                cost + speculation.margin(planner.optional_work(settings))
            ):
                speculation.count(speculation.UNAFFORDED)
                return
            read_k1 = read if nxt.id == read.character.id else replace(read, character=nxt)
            stage = turn_stage.provisional(speculation.staged_beats(rendered_k.beats))
            stage.open_render(nxt.id, start)
            spec = speculation.Speculation(
                primary_id=nxt.id,
                start=start,
                stage=stage,
                order=tuple(p.id for p in order),
                schema=schema_basis(),
                before=merged,
                raw=tuple(rendered_k.beats),
                raw_sketches=dict(rendered_k.sketches),
                # #1113: under progressive delivery primary k commits as a stage before k + 1's
                # prompt is rebuilt, its beats (and, at the first stage, the player's input)
                # then in the working memory as well as in the stage: read so here too.
                preview=speculation.committed_preview(
                    read.turn,
                    rendered_k.beats,
                    actor_id=read.actor.id,
                    say=say,
                    do=do,
                    input_qualifiers=input_qualifiers[0],
                    with_input=not kept,
                )
                # ADR-243: behind a held primary, k does not commit before k + 1's rebuild.
                if progressive_turn and not held
                else None,
            )
            spec.task = asyncio.create_task(speculate(spec, k + 1, read_k1))
            pending_spec[:] = [spec]

        async def resolve_speculation(
            spec: speculation.Speculation, primary: CastEntry, read_k: TurnRead, start: int
        ) -> tuple[tuple[Rendered, Gated] | None, CharacterContext | None]:
            """#1117: once the earlier primary has settled, primary ``read_k``'s prompt is
            rebuilt from the real stage; the speculation is adopted when it is byte-identical
            and everything else its render read is as the settled path reads it (see
            ``orchestrator.structured.speculation``). Answers the adopted render and gate, and
            the rebuilt context (the first attempt's, when the render runs after all)."""
            result, error = await spec.outcome()
            spec_report.latency_ms += spec.elapsed_ms()
            if not spec.granted:
                speculation.merge_calls(budget, spec, adopted=False)
                speculation.count(speculation.UNAFFORDED)
                return None, None
            spec_report.started += 1
            knowing = await context_for(read_k, [], turn_stage)
            adopt = False
            if error is None and result is not None and spec.primary_id == primary.id:
                rendered_s, outcome_s = result
                sections_s, extra = character_prompt(read_k, (), False)
                inputs = prompts.character_inputs(
                    knowing, sections_s, read_k.character, read.actor, **extra
                )
                cited = replace(knowing, cite_lines=prompts.cite_lines(knowing, inputs))
                _, _, messages = models.prepare("generation", inputs, variant=STRUCTURED)
                adopt = (
                    prompt_hash(messages) == rendered_s.prompt_hash
                    and start == spec.start
                    and outcome_s.attempts == 1
                    and not outcome_s.rejected
                    and not outcome_s.fallback_used
                    and rendered_s.structure_retries == 0
                    and rendered_s.age_repairs == 0
                    and rendered_s.denied_introductions == 0
                    and spec.order == tuple(p.id for p in order)
                    and spec.schema == schema_basis()
                    and speculation.same_guard(spec.context, context)
                    and len(spec.guards) == 1
                    and speculation.same_guard(
                        spec.guards[0],
                        await turn_guard(
                            db,
                            story_id,
                            read,
                            [p.id for p in order],
                            merged,
                            rendered_s.beats,
                            rendered_s.sketches,
                        ),
                    )
                    and speculation.consistent(spec.read_set, read_set)
                )
            speculation.merge_calls(budget, spec, adopted=adopt)
            if not adopt:
                spec_report.discarded += 1
                speculation.count(speculation.DISCARDED)
                return None, knowing
            spec_report.adopted += 1
            speculation.count(speculation.ADOPTED)
            speculation.adopt_keys(spec.read_set, read_set)
            # Its output gate spent its own branch's slots: the ones held for this render and
            # its first output checks are released as that gate releases them.
            budget.release_to(0)
            timing.policy_check_s += spec.render_s
            clock.add("render", spec.render_s)
            retrievals = [] if knowing.retrieval is None else [knowing.retrieval]
            rendered = replace(
                rendered_s,
                retrievals=retrievals,
                character_inputs=inputs,
                context=cited,
                contexts=[cited],
            )
            draft = Draft(
                text=outcome_s.draft.text,
                model=rendered.model,
                prompt_hash=rendered.prompt_hash,
                finish_reason=rendered.finish_reason,
            )
            for retrieval in retrievals:
                draft = _with_context(draft, retrieval)
            by_draft[id(draft)] = rendered
            return (rendered, replace(outcome_s, draft=draft)), None

        renders_done: list[Rendered] = []
        outcomes: list[Gated] = []
        merged: Checked | None = None
        starting: list[Record] = []
        """#175: the same-turn overlay a simultaneous primary is verified against: the input's
        and the narration's claims only, never another primary's."""
        copy_scope = copy_check.Scope(player=tuple(t for t in (say, do) if t))
        """#1013: the turn's copy check (used once the turn has several primaries)."""
        # #180: the co_author player's narrated beats are beats 2..k, before every render's.
        next_beat = 2 + len(split.narrated)
        read_k = read

        def snapshot(primary: int) -> SimpleNamespace:
            """#1113: the render loop's state after a committed speaker stage (``kept``), that
            of primary ``primary``'s settle (#1164)."""
            assert merged is not None  # noqa: S101 - a stage commits a settled primary
            return SimpleNamespace(
                primary=primary,
                lead=False,
                order=list(order),
                report_order=list(report_multi.order),
                not_present=list(report_multi.not_present),
                ordered=ordered,
                turn_stage=copy.deepcopy(turn_stage),
                turn_roles=copy.deepcopy(turn_roles),
                book=book,
                schedule=schedules[0],
                merged=_kept_checked(merged),
                renders_done=list(renders_done),
                outcomes=list(outcomes),
                next_beat=next_beat,
                parts=list(parts),
                reconciliations=list(reconciliations),
                released=list(released),
                copy_scope=copy.deepcopy(copy_scope),
                state_settled=list(state_settled),
                state_capped=dict(state_capped),
                planned=list(planned),
                structure_failures=list(structure_failures),
                skip_seen=set(skip_seen),
                skip_text=dict(skip_text),
                skip_keys=set(skip_keys),
                skip_decisions=list(skip_decisions),
                refused_skips=set(refused_skips),
                stop_marks=dict(stop_marks),
                surfacing=list(surfacing),
                paused=paused_mid_turn[0],
            )

        async def release(live: Checked) -> None:
            """ADR-243 (FR-REPAIR-5): every held primary commits as its speaker stage, in order,
            with its settled beats still in ``live`` (the turn's beats now: a fallback line a
            later line of its speaker dropped is not among them), and is delivered then."""
            now = {b.beat for b in live.beats}
            while held:
                part_k = held.pop(0)
                # #1164: the first speaker's delivered lead is not part of its second stage.
                beats_k = tuple(
                    b for b in part_k.beats if b.beat in now and b.beat not in committed_beats
                )
                state_k = part_k.state
                without_dropped(state_k.merged, state_k.turn_stage, now)
                continues = bool(getattr(part_k, "lead", False))
                if continues:
                    at = next(i for i, e in enumerate(kept) if e.lead)
                    if not beats_k:
                        # #1164: the lead was the whole render: its entry is the primary's.
                        state_k.parts = list(parts)
                        kept[at] = state_k
                        continue
                    # #1164 (ADR-258): a rebase at this commit keeps the lead as the
                    # primary's whole part and drops the rest (``lead_tail_dropped``).
                    kept[at] = lead_only(state_k, {b.beat for b in beats_k})
                part = progressive.Part(part_k.k, part_k.character_id, beats_k)
                parts.append(part)
                progressive.settled(op.operation_id, part)
                state_k.parts = list(parts)
                await commit_part(
                    op,
                    read,
                    part_k.k,
                    part_k.character_id,
                    part_k.rendered,
                    beats_k,
                    live,
                    continues=continues,
                )
                kept.append(state_k)

        def lead_static(b: TurnBeat) -> str | None:
            """#1164: the lead rule's static stop for one beat (``beat_stop``; the co-author
            player's narration)."""
            if authority_rules.is_narrated(b):
                return progressive.STOP_EFFECTS  # the co-author player's narration
            return progressive.beat_stop(b)

        def lead_skips(b: TurnBeat) -> str | None:
            """#1164: a beat a clock at ``on`` would read a skip from stops the lead."""
            clock_ = books[0].clock
            if clock_ is not None and clock_.level == ON_LEVEL and skipping.candidates([b], clock_):
                return progressive.STOP_EFFECTS
            return None

        async def find_lead(
            check: TurnCheck, speaker: str, read_k: TurnRead, rendered_k: Rendered, replaced: bool
        ) -> tuple[progressive.Lead, Checked | None]:
            """#1164 (ADR-258): the first speaker's lead (``progressive.lead_prefix``), verified
            (``TurnCheck.verify_to``) and settled over itself alone, with its ``Checked`` (the
            beats as they settle, their claims and mentions); no lead leaves nothing verified
            early that ``finish`` would not verify the same."""
            if rendered_k.finish_reason == "fallback":
                # FR-REPAIR-5: a fallback line never leads (a later line could drop it).
                return progressive.Lead(speaker, (), progressive.STOP_HELD), None
            if replaced:
                return progressive.Lead(speaker, (), progressive.STOP_EXTRACTION), None
            if check.narrator_beats and check.extracts_group(check.narrator_beats):
                return progressive.Lead(speaker, (), progressive.STOP_NARRATOR), None

            def settled(b: TurnBeat) -> str | None:
                return None if check.prefix_ok(b.beat) else progressive.STOP_EXTRACTION

            lead = progressive.lead_prefix(
                rendered_k.beats, speaker, [lead_static, lead_skips, settled]
            )
            if not lead.delivered:
                return lead, None
            await check.verify_to(lead.last)
            prefix = check.prefix_checked(lead.last)
            screened = await check.prefix_screened(lead.last)
            # #1217 (ADR-273): no copied-line clause. The lead is the turn's first render's, whose
            # beats are all its own character's or narration (``_beats_of``), and a copy is only
            # ever of another speaker's beat (``copy_check.find``), so it could never fire.
            for b in sorted(prefix.beats, key=lambda b: b.beat):
                bad = (
                    b.beat in screened
                    or _hallucinated(prefix, b)
                    or (
                        bool(_violations(prefix, b))
                        and not (b.kind == SAY and b.intent in UNREPAIRED_INTENTS)
                    )
                )
                if bad:
                    lead = lead.before(b.beat, progressive.STOP_VIOLATION)
                    break
            if not lead.delivered:
                return lead, None
            # The settlement over the lead alone (States, due events, reconciliation,
            # perception): a beat it would change ends the lead before it.
            scratch = _kept_checked(prefix)
            _drop_beats(scratch, {b.beat for b in scratch.beats if b.beat not in lead.numbers})
            check_states(scratch, turn_stage)
            changed = {
                int(c.claim.beat or 0) for c in scratch.checked if state_effects.is_state_claim(c)
            }
            schedule_, clock_now = schedules[0], books[0].clock
            if schedule_ is not None and clock_now is not None:
                found_cut, found_timed = stopping.cut(
                    clock_now,
                    schedule_,
                    scratch.beats,
                    say=say or "",
                    do=do or "",
                    player_last=1 + len(split.narrated),
                    steps=_declared_steps(scratch),
                    mode=SEQUENTIAL_MODE,
                    created=[],
                )
                marks, drops = stopping.marks_of(found_cut, found_timed)
                changed |= {m.beat for m in marks} | set(drops)
            found_r = await reconcile_checked(
                db,
                story_id,
                read,
                scratch,
                mode=multi.SEQUENTIAL,
                order=[p.id for p in order],
                firsts=[min(lead.numbers)],
            )
            changed |= set(found_r.attempts)
            changed |= {n for n, _ in found_r.dropped_requests if n is not None}
            changed |= {n for n, _ in found_r.dropped_latents}
            scratch = await validate_perception(db, story_id, read, scratch, settings)
            changed |= {b.beat for b, _ in scratch.qualifier_rejected}
            changed &= lead.numbers
            if changed:
                lead = lead.before(min(changed), progressive.STOP_VIOLATION)
                if not lead.delivered:
                    return lead, None
            by_number = {b.beat: b for b in scratch.beats}
            lead = progressive.Lead(
                speaker, tuple(by_number[b.beat] for b in lead.beats), lead.stop
            )
            _drop_beats(prefix, {b.beat for b in prefix.beats} - lead.numbers)
            prefix.beats = list(lead.beats)
            return lead, prefix

        async def check_leading(
            primary: CastEntry,
            read_k: TurnRead,
            rendered_k: Rendered,
            replaced: bool,
            kwargs: dict[str, Any],
        ) -> tuple[Checked, frozenset[int]]:
            """#1164 (ADR-258): the first primary's check with its lead: phase A, the lead
            verified, settled and committed as its first speaker stage (the first delivery),
            then phase B over the rest. Answers the checked render (the lead's beats as they
            committed) and the lead's beat numbers (empty: no lead, one stage as before).

            #1174 (ADR-261): a lead committed while the render streamed (``stream_lead``) is
            not decided again: the whole render's check verifies it first (``verify_to``), as
            the lead's own check did, and phase B runs over the rest. #1176: its claims are the
            lead's check's (``fixed``), so the extraction never reads it."""
            async with turn_check(db, models, story_id, read_k, rendered_k, **kwargs) as check:
                streamed = stream_lead.lead
                if streamed is not None:
                    await check.verify_to(streamed.last)
                    lead, lead_checked = streamed, None
                else:
                    lead, lead_checked = await find_lead(
                        check, primary.id, read_k, rendered_k, replaced
                    )
                    if early == progressive.STREAM:
                        # #1174: ``multi.lead.mode``, as this attempt's first render ran;
                        # #1175, #1176: a stream stop code in place of the render end's.
                        lead = replace(
                            lead,
                            mode=stream_lead.mode,
                            stop=stream_lead.code or lead.stop,
                        )
                    lead_state[:] = [lead]
                    count_lead(lead.outcome())
                if lead_checked is not None:
                    # The lead commits inside the check, before the extraction (ADR-242: a
                    # delivered part is never edited).
                    lead_rendered = replace(
                        rendered_k,
                        beats=list(lead.beats),
                        introductions=[
                            i for i in rendered_k.introductions if i.beat in lead.numbers
                        ],
                    )
                    part = progressive.Part(0, primary.id, lead.beats)
                    parts.append(part)
                    progressive.settled(op.operation_id, part)
                    await commit_part(
                        op, read, 0, primary.id, lead_rendered, lead.beats, lead_checked
                    )
                    kept.append(SimpleNamespace(primary=0, lead=True))
                checked = await check.finish()
            if not lead.delivered:
                return checked, frozenset()
            committed = {b.beat: b for b in lead.beats}
            checked.beats = [committed.get(b.beat, b) for b in checked.beats]
            return checked, lead.numbers

        def stream_reconciled(rendered_k: Rendered, replaced: bool) -> None:
            """#1174, #1176 (ADR-261; ADR-242: nothing delivered is retracted): the streamed
            render, at its end, holds the delivered lead's beats as they were received. The
            output gate never replaces it after a delivery (``render_primary``); a reaction
            that would rewrite a delivered beat leaves it as delivered. A render the deadline
            replaced (its extraction could not start) ends the turn ``incomplete`` after the
            lead (ADR-239).

            #1177: a delivered beat takes the render-level fields the whole render gives it,
            which come after the beats and are never stored on its event: the figures it
            declares as characters to model (``declared_characters``, salience) and its
            illustration point (``illustrate``). The settlement's salience and the turn's
            illustration points then read the delivered beats as ``lead`` would."""
            if replaced:
                raise progressive.Stopped(progressive.DEADLINE)
            whole = {b.beat: b for b in rendered_k.beats}

            def completed(b: TurnBeat) -> TurnBeat:
                found = whole.get(b.beat)
                if found is None:
                    return b
                return replace(
                    b, declared_characters=found.declared_characters, illustrate=found.illustrate
                )

            stream_lead.raw = tuple(completed(b) for b in stream_lead.raw)
            if stream_lead.lead is not None:
                streamed = stream_lead.lead
                stream_lead.lead = replace(
                    streamed, beats=tuple(completed(b) for b in streamed.beats)
                )
                if lead_state and lead_state[0] is streamed:
                    lead_state[0] = stream_lead.lead
            delivered = {b.beat: b for b in stream_lead.raw}
            rendered_k.beats = sorted(
                [*delivered.values(), *(b for b in rendered_k.beats if b.beat not in delivered)],
                key=lambda b: b.beat,
            )

        def lead_only(state_k: SimpleNamespace, tail: set[int]) -> SimpleNamespace:
            """#1164 (ADR-258): the first primary's settled state (``state_k``) with the rest of
            its render (``tail``, its second stage's beats) dropped, its delivered lead its
            whole part: what a rebase at the second stage's commit continues from."""
            merged_ = _kept_checked(state_k.merged)
            _drop_beats(merged_, tail)
            merged_.repairs = [r for r in merged_.repairs if r.original.beat not in tail]
            merged_.staged = _restaged((), merged_)
            stage_ = copy.deepcopy(state_k.turn_stage)
            for number in sorted(tail):
                if stage_.get(number) is not None:
                    stage_.drop(number)
            first = state_k.renders_done[0]
            # #1213 item 8 (#1164): keeping the tail's beats in the trimmed render is
            # unobservable today (no response, history or event payload carries them; the
            # merged turn and the stage above drop them). Trimmed for consistency, not pinned.
            trimmed = replace(
                first,
                beats=[b for b in first.beats if b.beat not in tail],
                introductions=[i for i in first.introductions if i.beat not in tail],
            )
            return SimpleNamespace(
                **{
                    **vars(state_k),
                    "merged": merged_,
                    "turn_stage": stage_,
                    "renders_done": [trimmed, *state_k.renders_done[1:]],
                    "released": [trimmed],
                    "parts": [p for p in parts if not (set(int(b.beat) for b in p.beats) & tail)],
                    "planned": [*state_k.planned, (progressive.LEAD_TAIL_DROPPED, "rebase")],
                    "lead": True,
                }
            )

        if kept and progressive_turn:
            # #1113 (ADR-236): a rebase while a later stage ran regenerates from that stage: the
            # committed primaries are restored as they settled, never rendered again, and the
            # turn runs on from its first uncommitted primary over the fresh read.
            was = kept[-1]
            order[:] = was.order
            report_multi.order[:] = was.report_order
            report_multi.not_present[:] = was.not_present
            turn_stage = copy.deepcopy(was.turn_stage)
            staging[:] = [turn_stage]
            turn_roles = copy.deepcopy(was.turn_roles)
            roles_state[:] = [] if turn_roles is None else [turn_roles]
            book = was.book
            books[:] = [book]
            schedules[:] = [was.schedule]
            merged = _kept_checked(was.merged)
            renders_done = list(was.renders_done)
            outcomes = list(was.outcomes)
            next_beat = was.next_beat
            parts[:] = was.parts
            if was.lead and parts:
                # #1164: the first primary's part, as this attempt continues from it, is its
                # delivered lead alone (its rest was dropped).
                progressive.settled(op.operation_id, parts[-1])
            reconciliations[:] = was.reconciliations
            released[:] = was.released
            copy_scope = copy.deepcopy(was.copy_scope)
            state_settled[:] = was.state_settled
            state_capped.clear()
            state_capped.update(was.state_capped)
            planned[:] = was.planned
            structure_failures[:] = was.structure_failures
            skip_seen.clear()
            skip_seen.update(was.skip_seen)
            skip_text.clear()
            skip_text.update(was.skip_text)
            skip_keys.clear()
            skip_keys.update(was.skip_keys)
            skip_decisions[:] = was.skip_decisions
            refused_skips.clear()
            refused_skips.update(was.refused_skips)
            stop_marks.clear()
            stop_marks.update(was.stop_marks)
            surfacing[:] = was.surfacing
            paused_mid_turn[0] = was.paused
            last_kept = order[kept_primaries() - 1]
            read_k = (
                read if last_kept.id == read.character.id else replace(read, character=last_kept)
            )
        try:
            for k, primary in enumerate(order):
                if k < kept_primaries() and progressive_turn:
                    continue  # #1113: committed as a stage (restored above)
                if (kept or held) and progressive_turn and budget.expired():
                    # #1113 (ADR-236): the deadline after a committed stage ends the turn
                    # incomplete there; the later primaries are not rendered. ADR-243: a held
                    # primary's fallback line is final then, so it commits first.
                    assert merged is not None  # noqa: S101 - a primary settled
                    await release(merged)
                    raise progressive.Stopped(progressive.DEADLINE)
                # #1102: the primary's render, check and repair nest under its span.
                with tracing.span(
                    tracing.TURN_PRIMARY,
                    {"epistrel.primary_index": k, "epistrel.character_id": primary.id},
                ):
                    last = k == len(order) - 1
                    read_k = (
                        read
                        if primary.id == read.character.id
                        else replace(read, character=primary)
                    )
                    if primary.id not in read.present_character_ids:
                        # A named primary who is not in the present set still renders (the consumer
                        # asked); #1019: listed for one primary too.
                        report_multi.not_present.append(primary.id)
                    turn_stage.open_render(primary.id, next_beat)
                    if k > 0:
                        # #541: a later primary's output gate counts who the earlier primaries'
                        # beats brought in (an escalated reactor is an actor too); a simultaneous
                        # turn's primaries render against the starting placements.
                        context = await turn_guard(
                            db,
                            story_id,
                            read,
                            [p.id for p in order],
                            None if simultaneous or merged is None else merged,
                        )
                    adopted: tuple[Rendered, Gated] | None = None
                    prebuilt: CharacterContext | None = None
                    if pending_spec:
                        # #1117: the speculation started for this primary, adopted or not.
                        adopted, prebuilt = await resolve_speculation(
                            pending_spec[0], primary, read_k, next_beat
                        )
                        pending_spec.clear()
                    if adopted is not None:
                        rendered_k, replaced = replace_unextractable(read_k, adopted[0], next_beat)
                        outcome_k = adopted[1]
                    else:
                        if k == 0 and merged is None:
                            # #1137 (NFR-PERF-9): the first render's check environment is read
                            # while its model call is in flight (nothing of the attempt is
                            # committed yet, so it reads what the check would).
                            prefetch_for[:] = [read_k]
                        rendered_k, outcome_k, replaced = await render_primary(
                            k, read_k, next_beat, prebuilt=prebuilt
                        )
                    if rendered_k.finish_reason == "fallback":
                        # #1013: a render released as the safe fallback is never compared.
                        copy_scope.exempt.update(b.beat for b in rendered_k.beats)
                    fresh = 0
                    if turn_roles is not None and rendered_k.finish_reason != "fallback":
                        # #176 (FR-MULTI-9,10): the reactions it narrates, judged; a reaction that
                        # needs a render of its own escalates its reactor (appended to the order).
                        reactions = roles_rt.collect(
                            rendered_k.beats,
                            rendered_k.reactions,
                            primary=primary.id,
                            start=next_beat,
                            roles=turn_roles,
                        )
                        if reactions:
                            rendered_k.beats, escalate = roles_rt.apply(
                                rendered_k.beats,
                                rendered_k.sketches,
                                reactions,
                                turn_roles,
                                afford=afford_escalation,
                                escalating=primary.id not in turn_roles.escalated,
                            )
                            for cid in escalate:
                                turn_roles.escalate(cid)
                                order.append(cast_by_id[cid])
                                report_multi.order.append(cid)
                                fresh += 1
                    last = k == len(order) - 1
                    if not last:
                        # #174: the output gate released what it held; the later primaries' renders
                        # and first output checks stay held through this one's optional work (#176:
                        # an escalation's own were held when it was afforded).
                        budget.hold((len(order) - k - 1 - fresh) * (1 + output_checks))
                    if k == 0 and split.narrated:
                        # #180: the narrated beats join the first primary's, checked with it.
                        rendered_k.beats = sorted(
                            [*authority_rules.narrated_beats(split), *rendered_k.beats],
                            key=lambda b: b.beat,
                        )
                    if k == 0:
                        released[:] = [rendered_k]
                    wanted = (
                        0
                        if books[0].clock is None or books[0].clock.level != ON_LEVEL
                        else skipping.undeclared(rendered_k.beats)
                    )
                    if wanted:
                        # #199: the render's undeclared skips' estimates, pre-allocated before its
                        # verification so an earlier entailment call cannot starve them.
                        kind = skipping.TIME_ESTIMATION_KIND
                        budget.pending[kind] = budget.pending.get(kind, 0) + wanted
                    if speculating and not last and not budget.expired():
                        # #1117 (ADR-240): the next primary's render starts now, against this
                        # one's unchecked beats; it is kept only if its prompt is unchanged
                        # once this one settles.
                        start_speculation(
                            k, rendered_k, max(next_beat, *(b.beat + 1 for b in rendered_k.beats))
                        )
                    prefetch_for.clear()
                    check_kwargs: dict[str, Any] = dict(
                        say=say if k == 0 else None,
                        do=do if k == 0 else None,
                        operation_id=op.operation_id,
                        read_set=read_set,
                        configuration=configuration,
                        budget=budget,
                        backstop=not replaced,
                        clock=clock,
                        staged_before=()
                        if merged is None
                        else (starting if simultaneous else merged.staged),
                        first_claim=0 if merged is None else len(merged.checked),
                        introductions=None if merged is None else merged.introductions,
                        release_extraction=last,
                        settle_salience=last,
                        staged_beliefs=turn_stage.accepted(primary.id),
                        # #640: a sequential render starts where the earlier ones ended.
                        timed_before=None if simultaneous else merged,
                        prefetched=prefetching.pop() if prefetching else None,
                    )
                    lead_numbers: frozenset[int] = frozenset()
                    """#1164: the first speaker's delivered lead, fixed from here on."""
                    if k == 0 and stream_lead.streamed:
                        # #1174 (ADR-261 decision 2): a claim of the streamed render reads only
                        # its speaker's earlier thoughts; the lead's check's answers and minted
                        # names are the whole render's too.
                        check_kwargs["earlier_cites"] = True
                        check_kwargs["answers_from"] = tuple(stream_lead.verifiers)
                        if stream_lead.introductions is not None:
                            check_kwargs["introductions"] = stream_lead.introductions
                    if k == 0 and stream_lead.lead is not None:
                        # #1176: the delivered beats stand as delivered; #1177: as verified.
                        stream_reconciled(rendered_k, replaced)
                        check_kwargs["adopted"] = stream_lead.adopted
                    if k == 0 and stream_lead.fixed:
                        # #1175, #1176: the beats an early check settled keep its claims (never
                        # extracted twice) while the render still holds them as it read them
                        # (#1177: but for the render-level fields it read none of).
                        by_number_k = {b.beat: _unrendered(b) for b in rendered_k.beats}
                        fixed_k = {
                            number: claims
                            for number, claims in stream_lead.fixed.items()
                            if by_number_k.get(number)
                            == _unrendered(stream_lead.fixed_beats.get(number))
                        }
                        check_kwargs["fixed"] = fixed_k
                        check_kwargs["fixed_states"] = {
                            n: v for n, v in stream_lead.extracted.items() if n in fixed_k
                        }
                    if (k == 0 and stream_lead.lead is not None) or (
                        early in (progressive.LEAD, progressive.STREAM)
                        and k == 0
                        and not kept
                        and not held
                    ):
                        checked_k, lead_numbers = await check_leading(
                            primary, read_k, rendered_k, replaced, check_kwargs
                        )
                    else:
                        if progressive_turn and k == 0 and early == progressive.OFF:
                            count_lead(progressive.STOP_OFF)
                        checked_k = await check_turn(
                            db, models, story_id, read_k, rendered_k, **check_kwargs
                        )
                    rest: frozenset[int] | None = (
                        frozenset(b.beat for b in checked_k.beats if b.beat not in lead_numbers)
                        if lead_numbers
                        else None
                    )
                    """#1164: the beats the settle may still change (``None``: every one)."""
                    # #187: the render's effects dry-run, its narrated State changes read.
                    await read_states(checked_k, turn_stage, read_k.turn)
                    check_states(checked_k, turn_stage, rest)
                    if k == 0 and split.narrated:
                        # #180: each narrated beat checked against its character's viewpoint.
                        await authority_rules.verify(
                            db,
                            story_id,
                            turn=read.turn,
                            checked=checked_k,
                            found=split,
                            settings=settings,
                            actor_id=read.actor.id,
                            player_id=read.player_id,
                            read_set=read_set,
                            names={c.id: c.name for c in story.cast},
                        )
                        # #598: the value the attempt accepted presuppositions under (its rebase).
                        authority_rules.remember(read_set, split)
                    if turn_roles is not None:
                        # #176: each reaction checked against its reactor's viewpoint.
                        await roles_rt.verify(
                            db,
                            story_id,
                            turn=read.turn,
                            checked=checked_k,
                            roles=turn_roles,
                            settings=settings,
                            actor_id=read.actor.id,
                            say=say,
                            do=do,
                            read_set=read_set,
                        )
                    # #1112 (ADR-236): under progressive delivery the last primary settles here
                    # too, before the follow-up renders.
                    settling = not last or progressive_turn
                    if settling:
                        # #199: the render's skips decided before the due events see them.
                        await time_skips(read_k, checked_k, [] if merged is None else merged.beats)
                    if settling and not simultaneous:
                        # #196 (FR-CLOCK-17): the render's advances checked against the due events
                        # before it is staged, so a later primary renders after the cutoff.
                        time_stops(
                            checked_k,
                            [] if merged is None else merged.beats,
                            mode=SEQUENTIAL_MODE,
                            steps={
                                **({} if merged is None else _declared_steps(merged)),
                                **_declared_steps(checked_k),
                            },
                            player_last=1 + len(split.narrated),
                            stage_=None,
                            only=rest,
                        )
                    tail_flags: dict[int, list[CheckedClaim]] | None = None
                    if k == 0 and stream_lead.gated:
                        # #1176 (ADR-261 decision 3): the rejected draft's violating tail beats
                        # are repaired on their own (dropped with the repair module off).
                        tail_flags = gate_flags(
                            checked_k.beats, lead_numbers, policies, op.operation_id
                        )
                        stream_lead.tail = (len(tail_flags), progressive.TAIL_OUTPUT_POLICY)
                        if lead_state:
                            lead_state[0] = replace(lead_state[0], tail=stream_lead.tail)
                        if not repair_on(configuration):
                            _drop_beats(checked_k, set(tail_flags))
                            tail_flags = None
                    if settling:
                        # FR-MULTI-11: the beat that fails verification is repaired alone, before
                        # the next primary renders and sees it.
                        checked_k = await repair_turn(
                            db,
                            models,
                            story_id,
                            read_k,
                            rendered_k,
                            checked_k,
                            operation_id=op.operation_id,
                            read_set=read_set,
                            configuration=configuration,
                            budget=budget,
                            context=context,
                            render_ids=cast_.render_ids,
                            fallback=lite._fallback_lines(
                                read.inputs, ResolvedCast(actor=read.actor, render=(primary,))
                            ),
                            narrator_inputs=prompts.narrator_inputs(
                                narrator_sections, read.actor, say=say, do=do, budget=budget_tokens
                            ),
                            book=book,
                            stage=turn_stage,
                            # #1013: with several primaries, each beat is checked for a copied line
                            # against the earlier renders' (and its own render's earlier) beats.
                            copies=copy_scope if len(order) > 1 else None,
                            copy_before=merged,
                            # #1112: the earlier primaries' beats are counted, not dropped here
                            # (ADR-243: a held one's fallback line is dropped after the merge).
                            before=merged if progressive_turn else None,
                            # #1164: the delivered lead is fixed; a later line of its speaker
                            # that ends as the fallback line is dropped (it has a real line).
                            only=rest,
                            fixed=lead_numbers,
                            flagged=tail_flags,
                        )
                        # #638: a beat the ladder rewrote is decided again for any skip it brings.
                        await time_skips(read_k, checked_k, [] if merged is None else merged.beats)
                        settle_skips(checked_k, rest)
                        reach_stops(checked_k, rest)
                        if progressive_turn:
                            checked_k = await settle_primary(k, checked_k, merged, lead_numbers)
                        checked_k.staged = _restaged(
                            () if merged is None else merged.staged, checked_k
                        )
                        if simultaneous and k == 0:
                            starting[:] = _starting_overlay(rendered_k, checked_k)
                        if not last:
                            # #175: a simultaneous primary's beats are staged for adjudication
                            # only; no later primary perceives them or forms a belief from them.
                            await stage_render(
                                turn_stage,
                                read_k,
                                checked_k,
                                () if simultaneous else order[k + 1 :],
                            )
                    merged = checked_k if merged is None else _merge_checked(merged, checked_k)
                    if progressive_turn:
                        if merged is not checked_k:
                            # #1112: its perception validation's repairs, made at its settle.
                            merged.perception_repairs += checked_k.perception_repairs
                            merged.qualifier_rejected += checked_k.qualifier_rejected
                        # ADR-243 (FR-REPAIR-5): a held primary's fallback line leaves the turn
                        # when this primary brought its speaker a line; delivered beats never.
                        # Defensive (#1140, #1203): equivalent today, since no later primary can
                        # give a held fallback's speaker a line (deleting this pass fails no
                        # test); it keeps the drop rule applied per primary if one ever could.
                        drop_fallbacks(merged, turn_stage, fixed=frozenset(committed_beats))
                    renders_done.append(rendered_k)
                    outcomes.append(outcome_k)
                    next_beat = max(next_beat, *(b.beat + 1 for b in rendered_k.beats))
                    if progressive_turn:
                        # #1113 (ADR-236, FR-EXT-16): the settled primary commits as a stage,
                        # unless it (or one held before it) keeps a fallback line a later line
                        # of its speaker could still drop (ADR-243): then it waits, held.
                        held.append(
                            SimpleNamespace(
                                k=k,
                                character_id=primary.id,
                                rendered=rendered_k,
                                beats=tuple(checked_k.beats),
                                state=snapshot(k),
                                # #1164: its second stage, after its delivered lead.
                                lead=bool(lead_numbers),
                            )
                        )
                        if not holds_fallback(merged, committed_beats):
                            await release(merged)
        except BaseException:
            prefetch_for.clear()
            for task in prefetching:
                # #1137: a check the turn did not reach reads nothing more.
                task.cancel()
                with contextlib.suppress(BaseException):
                    await task
            prefetching.clear()
            for spec in pending_spec:
                # #1117: a speculation the turn did not reach ends with it; its calls count.
                await spec.cancel()
                speculation.merge_calls(budget, spec, adopted=False)
            turn_stage.discard()
            raise
        if speculating:
            report_multi.speculation = spec_report.report()
        if early in (progressive.LEAD, progressive.STREAM):
            # #1164 (ADR-258): ``turn_report.multi.lead`` (codes and counts only); #1174: its
            # ``mode`` under ``stream``.
            found_lead = (
                lead_state[0]
                if lead_state
                else progressive.Lead(None, (), progressive.STOP_NOT_FIRST)
            )
            if early == progressive.STREAM and found_lead.mode is None:
                found_lead = replace(found_lead, mode=stream_lead.mode)
            if early == progressive.STREAM:
                found_lead = replace(found_lead, **stream_timing())
            report_multi.lead = found_lead.report()
        assert merged is not None  # noqa: S101 - every turn renders a primary
        checked = merged
        sequential = len(order) > 1  # #176: an escalation renders another primary
        settled_beats: frozenset[int] = (
            frozenset(b.beat for b in checked.beats) if progressive_turn else frozenset()
        )
        """#1112: a progressive turn's settled beats (every primary's), final from here on (ADR-243:
        but for a held primary's fallback line, which the follow-up's line may still drop)."""
        # #541: the follow-up, repair and composition checks see the whole turn's audience.
        context = await turn_guard(db, story_id, read, [p.id for p in order], checked)
        if turn_roles is not None:
            checked.silent = turn_roles.silent()
        rendered = renders_done[0] if len(renders_done) == 1 else _merged_rendered(renders_done)
        last_rendered = renders_done[-1]
        outcome = outcomes[0] if len(outcomes) == 1 else _merged_gated(outcomes)
        gated[:] = [outcome]
        released[:] = [rendered]
        checked.degradation[:0] = [*planned, *dict.fromkeys(context_degradation)]
        # The composed message's detection call (C): held before any optional work (#152).
        async with db.connect() as conn:
            detection_config = DetectionConfig.of(
                settings, await read_section(conn, VerifySettings)
            )
        reserved = composing.reserve_detection(
            budget,
            composition_detection_calls(
                configuration, detection_config, polish=not progressive_turn
            ),
        )
        following = time.perf_counter()
        clock.begin("render")
        checked_s = clock.total(("normalize", "detection", "verify", "entailment"))
        checked = await follow_up(
            db,
            models,
            story_id,
            read_k,
            last_rendered,
            checked,
            operation_id=op.operation_id,
            read_set=read_set,
            configuration=configuration,
            budget=budget,
            sections=narrator_sections,
            context=context,
            render_ids=cast_.render_ids,
            clock=clock,
            book=book,
        )
        unsettled: frozenset[int] | None = (
            frozenset(b.beat for b in checked.beats if b.beat not in settled_beats)
            if progressive_turn
            else None
        )
        """#1112: under progressive delivery the turn-wide steps from here change only the
        follow-up's beats (``None``: every beat, ``whole``)."""
        # #187: the whole turn's effects, the follow-up's included, dry-run again.
        await read_states(checked, turn_stage, read_k.turn)
        check_states(checked, turn_stage, unsettled)
        # #199: the last render's and the follow-up's skips, decided before the due events.
        await time_skips(read_k, checked, [])
        if not simultaneous:
            # #196: the last render's and the follow-up's advances against the due events.
            time_stops(
                checked,
                [],
                mode=SEQUENTIAL_MODE,
                steps=_declared_steps(checked),
                player_last=1 + len(split.narrated),
                stage_=turn_stage,
                only=unsettled,
            )
        # The follow-up render's own time; its check's is in its stages already.
        checked_s = clock.total(("normalize", "detection", "verify", "entailment")) - checked_s
        clock.add("render", time.perf_counter() - following - checked_s)
        repairing = time.perf_counter()
        clock.begin("repair")
        checked = await repair_turn(
            db,
            models,
            story_id,
            read_k,
            last_rendered,
            checked,
            operation_id=op.operation_id,
            read_set=read_set,
            configuration=configuration,
            budget=budget,
            context=context,
            render_ids=cast_.render_ids,
            fallback=lite._fallback_lines(
                read.inputs, ResolvedCast(actor=read.actor, render=(read_k.character,))
            ),
            narrator_inputs=prompts.narrator_inputs(
                narrator_sections, read.actor, say=say, do=do, budget=budget_tokens
            ),
            only=unsettled
            if progressive_turn
            else None
            if not sequential
            else frozenset(
                {
                    *(b.beat for b in last_rendered.beats),
                    *checked.follow_up_beats,
                }
            ),
            book=book,
            stage=turn_stage,
            # #1014: with several primaries the follow-up is its own render; with one it shares
            # the narrator's (#1043, ADR-223). The narrator's own beats were repaired with the
            # first primary's, so with several the flag only names the follow-up's key.
            follow_up_render=sequential,
            # #1013: the last primary's beats, then the follow-up's, checked for copied lines.
            copies=copy_scope if sequential else None,
            # ADR-243: only the delivered beats are fixed; a held primary's fallback line is
            # dropped by the follow-up's line of its speaker.
            fixed=frozenset(committed_beats),
        )
        # #638: a beat the ladder rewrote is decided again for any skip it brings.
        await time_skips(read_k, checked, [])
        settle_skips(checked, unsettled)
        reach_stops(checked, unsettled)
        clock.add("repair", time.perf_counter() - repairing)
        if held:
            # ADR-243: no later line can come now; the held primaries commit, each its stage.
            await release(checked)
        if simultaneous:
            # #175 (FR-MULTI-8): detect → tie-break → repair the losers as attempts.
            await adjudicate_conflicts(read, checked, order, report_multi, turn_stage)
        if sequential:
            report_multi.staged = len(turn_stage.beats)
            report_multi.accepted = turn_stage.report()["accepted"]
            report_multi.regenerated_beats = [
                r.original.beat for r in checked.repairs if r.original.beat > 1
            ]
            # #1013: the beats flagged ``copied_line`` (each once).
            report_multi.copied = len(
                {r.original.beat for r in checked.repairs if r.original.beat > 1 and r.copied}
            )
        # #177 (FR-MULTI-3): the turn's concurrent commitments, reconciled on one timeline
        # after #175's adjudication (its settled pairs skipped), before the composition.
        firsts = [f for f in (turn_stage.render_of(p.id) for p in order) if f is not None]
        reconciling = time.perf_counter()
        reconciliation = await reconcile_checked(
            db,
            story_id,
            read,
            checked,
            mode=multi.SIMULTANEOUS if simultaneous else multi.SEQUENTIAL,
            order=[p.id for p in order],
            firsts=firsts or [2],
            settled=settled_pairs,
            fixed=settled_beats,
        )
        rewritten_beats = reconciliation.attempts
        if progressive_turn:
            # #1112: the turn's reconciliation is each primary's at its settle, then the
            # follow-up's against them all.
            reconciliation = _joined_reconciliations([*reconciliations, reconciliation])
        reconciled[:] = [reconciliation]
        reconcile_s = time.perf_counter() - reconciling
        for number in rewritten_beats:
            staged = turn_stage.get(number)
            rewritten = next((b for b in checked.beats if b.beat == number), None)
            if staged is not None and rewritten is not None:
                turn_stage.replace(number, replace(staged, text=rewritten.text, verified=()))
        if simultaneous:
            # #196 (FR-CLOCK-17, FR-MULTI-8): one cutoff after reconciliation, over every
            # render and the events the turn's beats create; a render that skipped past it is
            # regenerated under it (FR-CLOCK-16), a pacing overrun clamped.
            stopped = time_stops(
                checked,
                [],
                mode=SIMULTANEOUS_MODE,
                steps=_declared_steps(checked),
                player_last=1 + len(split.narrated),
                stage_=turn_stage,
            )
            for number in sorted(stopped):
                owner = next(
                    (r for r in renders_done if any(b.beat == number for b in r.beats)),
                    last_rendered,
                )
                checked = await repair_turn(
                    db,
                    models,
                    story_id,
                    read_k,
                    owner,
                    checked,
                    operation_id=op.operation_id,
                    read_set=read_set,
                    configuration=configuration,
                    budget=budget,
                    context=context,
                    render_ids=cast_.render_ids,
                    fallback=lite._fallback_lines(
                        read.inputs, ResolvedCast(actor=read.actor, render=(read_k.character,))
                    ),
                    narrator_inputs=prompts.narrator_inputs(
                        narrator_sections, read.actor, say=say, do=do, budget=budget_tokens
                    ),
                    only=frozenset({number}),
                    book=book,
                    stage=turn_stage,
                )
            reach_stops(checked)
            for number in sorted(stopped):
                staged = turn_stage.get(number)
                rewritten = next((b for b in checked.beats if b.beat == number), None)
                if staged is not None and rewritten is not None:
                    turn_stage.replace(number, replace(staged, text=rewritten.text, verified=()))
                elif staged is not None:
                    turn_stage.drop(number)
        # #187: what the ladder left is settled; only effects that fit are committed.
        if not progressive_turn:
            state_settled.clear()  # #1112: a progressive turn's primaries settled theirs
        if book.on:
            settle_states(checked, turn_stage, unsettled)
        # #180: whether each requested character complied, from its verified beats.
        authority_rules.outcomes(split, checked.beats, list(read.names.values()))
        if not progressive_turn:
            # #163: who the turn models (after verify/repair, before routing), their ages found.
            # #1114 (ADR-241): a progressive turn's is part of its deferred settlement.
            checked.modeling = await plan_modeling(
                db,
                models,
                story_id,
                read,
                checked,
                say=say,
                do=do,
                settings=settings,
                budget=budget,
                sections=base,
            )
        # #214 (S-CONFIG-RACE (g)): a sequential turn's later renders answered its earlier
        # ones as routed now, so a level change regenerates it whole.
        scene_loader.remember_level(
            read_set, scene_loader.level_of(settings), cascade=len(order) > 1 and not simultaneous
        )
        checked = await validate_perception(
            db, story_id, read, checked, settings, fixed=settled_beats
        )
        # #177: the player's whisper's repairs, validated before the renders (#572).
        checked.perception_repairs[:0] = list(input_repairs)
        settling_ctx[:] = [SimpleNamespace(read=read, checked=checked, sections=base)]
        if not progressive_turn:
            await settlement_calls(read, checked, base)
        found[:] = [checked]
        # #212 (FR-EXT-15,16): an effect on a synchronous provider makes the turn a staged turn,
        # decided here, after every planned render was verified and before the single commit
        # (its intent). Its message is composed at completion, over every committed beat, and
        # its response is stored then (stage 5), not by the intent's commit.
        staged_turn[0] = books[0].on and staged_turns.plans_staged(books[0], checked.beats)
        if not progressive_turn:
            release_after_settlement()
        if call is not None:
            call.result_in_commit = None if staged_turn[0] else result
        composing_at = time.perf_counter()
        clock.begin("composition")
        calls_before = model_calls_so_far()
        # #177 (FR-RESP-13): the beats the output viewpoint receives, the rest withheld.
        heard = await audience_of(
            db,
            story_id,
            read,
            checked,
            viewpoint=viewpoint,
            player_view=view,
            settings=settings,
            say=say,
            do=do,
            input_qualifiers=input_qualifiers[0],
            mode=perception.SIMULTANEOUS if simultaneous else perception.SEQUENTIAL,
            # #1112: a progressive turn's parts are filtered forward-only.
            bounds=progressive.boundaries(parts) if progressive_turn else (),
        )
        heard_state[:] = [heard]
        if progressive_turn:
            # #1112: ``turn_report.multi``'s parts: each primary's beats as it settled, then
            # the follow-up's.
            follow = sorted(b.beat for b in checked.beats if b.beat not in settled_beats)
            report_multi.parts = [
                {"character_id": p.character_id, "beats": sorted(b.beat for b in p.beats)}
                for p in parts
            ] + ([{"character_id": None, "beats": follow}] if follow else [])
        # #541: the follow-up's beats may have brought someone in.
        context = await turn_guard(db, story_id, read, [p.id for p in order], checked)
        composition: composing.Composition | None = None
        if not staged_turn[0]:
            composition = await compose_turn(
                db,
                models,
                story_id,
                read,
                checked,
                viewpoint=viewpoint,
                operation_id=op.operation_id,
                configuration=configuration,
                budget=budget,
                context=context,
                render_ids=cast_.render_ids,
                fallback=lite._fallback_lines(read.inputs, cast_),
                reserved=reserved,
                heard=heard,
                # #209 (FR-EXT-15): a composed sentence asserting a requested change's outcome
                # fails.
                outcome_check=state_effects.outcome_check(books[0], checked.beats),
                # #1112 (ADR-236): a progressive turn is never polished.
                polish=not progressive_turn,
            )
        clock.add("composition", time.perf_counter() - composing_at)
        # #182: reconcile + audience filter + compose, the polish's model time left out
        # (P-04's multi variant's ``compose_ms``).
        stages.observe(
            "compose",
            reconcile_s + time.perf_counter() - composing_at - model_seconds_since(calls_before),
        )
        composed[:] = [] if composition is None else [composition]
        if composition is not None:
            checked.degradation += _composition_degradation(composition)
        missing = undetected_beats(checked)
        if missing:  # pragma: no cover - every path detects what it releases
            raise RuntimeError(f"structured turn would commit beats without detection: {missing}")
        # #194 (FR-CLOCK-6,17): the turn's pacing and in-turn timing, after reconciliation;
        # #196 (FR-CLOCK-9,16): cut at the due events, each render capped at its stop.
        cuts[0] = None
        lifecycle_plan.clear()
        schedule = schedules[0]
        if books[0].clock is not None and schedule is not None:
            found_cut, found_timed = stopping.cut(
                books[0].clock,
                schedule,
                checked.beats,
                say=say or "",
                do=do or "",
                player_last=1 + len(split.narrated),
                steps=_declared_steps(checked),
                mode=SIMULTANEOUS_MODE if simultaneous else SEQUENTIAL_MODE,
                created=stopping.created_events(
                    checked.requests,
                    schedule.minute_zero,
                    [c.id for c in story.cast],
                    schedule.grace,
                )
                if simultaneous
                else (),
            )
            cuts[0] = (found_cut, found_timed)
            lifecycle_plan[:] = stopping.lifecycle(
                schedule, found_cut, found_timed, sequential=not simultaneous
            )
        op.turn_times = timings[0] = (
            None
            if books[0].clock is None
            else cuts[0][0].timing
            if cuts[0] is not None
            else clocking.timed_turn(
                books[0].clock,
                checked.beats,
                say=say or "",
                do=do or "",
                player_last=1 + len(split.narrated),
                steps=_declared_steps(checked),
                mode=SIMULTANEOUS_MODE if simultaneous else SEQUENTIAL_MODE,
            )
        )
        stage(op, read, rendered, checked, outcome, composition)
        # #212: what the completion stage renders, verifies and composes with.
        staged_ctx[:] = [
            SimpleNamespace(
                read=read,
                rendered=rendered,
                checked=checked,
                outcome=outcome,
                narrator_sections=narrator_sections,
                budget_tokens=budget_tokens,
                max_beats=max_beats,
                cast_ids=cast_ids,
                max_chars=max_chars,
                hidden=hidden,
                context=context,
                reserved=reserved,
                order=list(order),
                simultaneous=simultaneous,
                # #1112: a progressive staged turn's parts and its unpolished message.
                progressive=progressive_turn,
                bounds=progressive.boundaries(parts) if progressive_turn else (),
            )
        ]
        if progressive_turn:
            # #1114 (ADR-241): the deadline clock stands still across the completion's commit,
            # so the deferred settlement decides what it can afford at the time a ``whole``
            # turn's would (``settle`` starts it again).
            budget.pause()

    def stage(
        op: Operation,
        read: TurnRead,
        rendered: Rendered,
        checked: Checked,
        outcome: Gated,
        composition: composing.Composition | None,
    ) -> None:
        progressive_end = bool(kept)
        """#1113: a progressive turn's completion: its speaker stages committed the input and
        their own beats, introductions, State effects and clock already."""
        if staged_turn[0]:
            # #212 (FR-EXT-16): the intent stage; the turn slot stays held until completion.
            op.turn_stage = StagedTurnStage.INTENT_COMMITTED
            op.stage_turn(staged_turns.INTENT)
            # #213: planned staged, the intent not committed.
            crash.hit("staged.before_intent_commit")
        elif progressive_end:
            # #1113 (ADR-236): the follow-up and the message. #1114 (ADR-241): the turn's commit
            # hooks are its settlement, the stage after, so the slot stays held.
            op.turn_stage = StagedTurnStage.INTENT_COMMITTED
            op.stage_turn(staged_turns.COMPLETION)
        else:
            op.turn_stage = None
            op.drop_turn_stages()
        if progressive_end:
            pass
        elif regenerating is not None:
            from epistrel.orchestrator.commit.directed import HELD

            held = HELD.get()
            if held is not None:
                # #712: a directed resolution's amendment commits in this attempt's
                # transaction, before the turn's own steps (a restart stages it again).
                held(op)
        if not progressive_end:
            append_input(op, read, checked)
        last = max((b.beat for b in checked.beats), default=1)
        for record in [rejected_event(r) for r in outcome.rejected]:
            op.append(
                "guardrail_output_rejected",
                record,
                provenance=Provenance.ENGINE,
                character_id=None,
                beat=last + 1,
            )
        # The repair ladder's audit records (#151), the repaired perception qualifiers' (#161)
        # included: never read by a story view.
        for event_type, payload in [
            *_repair_events(checked),
            *_qualifier_events(checked),
            *roles_rt.rejected_events(roles_state[0] if roles_state else None),
            *authority_rules.rejected_events(authority[0] if authority else None),
        ]:
            op.append(
                event_type, payload, provenance=Provenance.ENGINE, character_id=None, beat=last + 1
            )
        # #177: the reconciled concurrent commitments, audit only.
        if reconciled and reconciled[0].pairs:
            op.append(
                "turn_reconciled",
                TurnReconciled(pairs=tuple(p.report() for p in reconciled[0].pairs)),
                provenance=Provenance.ENGINE,
                character_id=None,
                beat=last + 1,
            )
        # A rejected polish (#152): audit only, its text never released.
        if composition is not None and composition.rejected_text is not None:
            op.append(
                "composition_rejected",
                CompositionRejected(
                    text=composition.rejected_text,
                    failures=tuple(
                        f.payload()
                        for f in (composition.rejected.failures if composition.rejected else ())
                    ),
                    cause=composition.cause,
                ),
                provenance=Provenance.ENGINE,
                character_id=None,
                beat=last + 1,
            )
        beats = [
            replace(b, mentions=tuple(m.as_payload() for m in checked.mentions.get(b.beat, ())))
            for b in checked.beats
            # #1113: a progressive turn's speaker stages committed theirs.
            if b.beat not in committed_beats
        ]
        stage_beats(op, beats)
        stage_introductions(
            op, [i for i in rendered.introductions if i.character_id not in committed_intros]
        )
        if composition is not None:
            # #212: a staged turn's message is composed and committed at completion.
            append_message(op, read, rendered, outcome, composition, last + 1)
        requested: list[state_effects.Requested] = []
        if books[0].on:
            # #209 (FR-EXT-9): the effects on read-only external values, requested.
            requested += state_effects.requested_of(books[0], beats)
        if timings[0] is not None:
            if books[0].clock is not None and books[0].clock.external:
                # #209 (FR-CLOCK-5): an external clock's advances are requested, not written;
                # #639 (FR-EXT-10): through the outbox when its provider is write-capable.
                requested += state_effects.time_requests(
                    timings[0],
                    dispatch=books[0].clock.dispatch,
                    provider=books[0].clock.provider,
                )
            else:
                # #194: the turn's clock advances, the commit's first step (#1113: those a
                # progressive turn's speaker stages did not record).
                op.add_commit_step(
                    partial(
                        record_clock,
                        timing=progressive.advances_after(
                            timings[0], max(committed_beats, default=0)
                        ),
                    )
                )
        if requested:
            owners = render_steps.beat_steps([b for b in checked.beats if not b.narrator])
            with beat_steps(op.operation_id, owners):
                made = state_effects.stage_requested(op, requested)
            fixed["requested"] = [*fixed.get("committed_requested", ()), *made]
            if any(r.dispatch for r in made):
                # #210 (FR-EXT-10): the outbox rows commit with the turn, in its transaction.
                op.add_commit_step(partial(write_outbox, requested=list(made)))
        elif fixed.get("committed_requested"):
            fixed["requested"] = list(fixed["committed_requested"])
        else:
            fixed.pop("requested", None)
        if books[0].on:
            # #187: the turn's State reads, for the rebase re-check; its effects, first.
            state_effects.remember(read_set, books[0], checked.beats)
            # #214: how its effects on external States are routed, for the rebase re-check.
            structured_rebase.remember(read_set, books[0], checked.beats)
            if any(b.effects for b in beats):
                op.add_commit_step(partial(apply_effects, beats=list(beats)))
        if not progressive_end:
            # #1114 (ADR-241): a progressive turn's are its settlement's (``settle``).
            op.add_commit_step(partial(write_turn, read=read, rendered=rendered, checked=checked))
        # #265 (FR-IMG-6): the turn's illustration points (never the safe fallback's), queued in
        # its own commit; a staged turn stores them with the intent (``write_report``) and
        # queues them in its completion's commit.
        points = [] if outcome.fallback_used else auto_images.points_of(checked.beats)
        fixed["illustration"] = points
        if points and illustration.queues and not staged_turn[0]:
            op.add_commit_step(partial(illustrate, points=points))
        if lifecycle_plan:
            # #196: the scheduled events' lifecycle, after the turn's canon (its own creates).
            op.add_commit_step(partial(record_schedule, planned=list(lifecycle_plan)))
        # #205: the attempt's pinned reads, recorded; a committed reference to one is an
        # external fact citing its event (FR-EXT-4).
        pins.stage(op)
        references = external_facts.references(pins, checked.checked)
        if references:
            op.add_commit_step(partial(external_facts.commit, op=op, references=references))
        if read.steers:
            # #226: the turn that carried the author's steers consumes them as it commits.
            op.add_commit_step(
                partial(
                    author_directives.consume_steers,
                    ids=[i for i, _ in read.steers],
                    operation_id=op.operation_id,
                )
            )
        if regenerating is not None and not progressive_end:
            op.add_commit_step(fail_queue)

    def append_input(op: Operation, read: TurnRead, checked: Checked) -> None:
        """The turn's ``player_input`` event (beat 1)."""
        input_labels = (
            BeatLabels(
                objective_relation=_relation(checked.input_claims, SAY),
                intent="unspecified",
            )
            if say
            else None
        )
        op.append(
            "player_input",
            PlayerInput(
                text=joined_input(say, do),
                say=say,
                do=do,
                labels=input_labels,
                propositions=tuple(c.payload() for c in checked.input_claims if c.proposition),
                mentions=tuple(checked.input_mentions),
                perception=input_qualifiers[0].payload() or None,
                requests=authority[0].payloads() if authority else (),
                notices=authority[0].notices(read.turn) if authority else (),
                corrected_from=corrected_from,
            ),
            provenance=Provenance.PLAYER,
            character_id=read.actor.id,
            beat=1,
        )

    async def commit_part(
        op: Operation,
        read: TurnRead,
        k: int,
        character_id: str,
        rendered_k: Rendered,
        part_beats: Sequence[TurnBeat],
        merged: Checked,
        *,
        continues: bool = False,
    ) -> None:
        """#1164 (ADR-258): ``continues``: the stage is the first primary's second, after its
        delivered lead (its ``speaker`` entry says so, and its ``speaker_delivered``).

        #1113 (ADR-236, FR-EXT-16,19): primary ``k``'s settled beats (``part_beats``; ADR-243:
        without the fallback lines dropped while it was held) commit as a speaker
        stage of the progressive turn: with its introductions, its State effects (and the
        requests for read-only external values) and the clock advances up to its last beat; the
        first stage also commits the player's input and is the turn's ordinary commit (its
        position, its key), with ``turn_stage = intent_committed``, so the story's slot stays
        held; a later one is a continuation. Each increments the timeline revision once and
        logs a ``speaker`` entry. Then the turn is reopened for its next stage."""
        first = not kept
        if first:
            call_ = idempotency.current_call()
            if call_ is not None:
                # The finished response is stored once the turn completes (stage 5).
                call_.result_in_commit = None
            if regenerating is not None:
                from epistrel.orchestrator.commit.directed import HELD

                held = HELD.get()
                if held is not None:
                    held(op)  # #712: a directed amendment commits with the first stage
            append_input(op, read, merged)
            if regenerating is not None:
                op.add_commit_step(fail_queue)
        beats = [
            replace(b, mentions=tuple(m.as_payload() for m in merged.mentions.get(b.beat, ())))
            for b in part_beats
        ]
        numbers = {b.beat for b in beats}
        stage_beats(op, beats)
        intros = [i for i in rendered_k.introductions if i.character_id not in committed_intros]
        stage_introductions(op, intros)
        clock_ = books[0].clock
        if clock_ is not None and not clock_.external:
            # #194: the clock advances up to the stage's last beat (sequential timing: the
            # completion records the rest).
            timed = clocking.timed_turn(
                clock_,
                merged.beats,
                say=say or "",
                do=do or "",
                player_last=1 + (len(authority[0].narrated) if authority else 0),
                steps=_declared_steps(merged),
                mode=SEQUENTIAL_MODE,
            )
            op.turn_times = timed
            op.add_commit_step(
                partial(
                    record_clock,
                    timing=progressive.advances_between(
                        timed, max(committed_beats, default=0), max(numbers, default=0)
                    ),
                )
            )
        if books[0].on:
            requested = state_effects.requested_of(books[0], beats)
            if requested:
                owners = render_steps.beat_steps([b for b in beats if not b.narrator])
                with beat_steps(op.operation_id, owners):
                    made = state_effects.stage_requested(op, requested)
                fixed["requested"] = [*fixed.get("committed_requested", ()), *made]
                if any(r.dispatch for r in made):
                    op.add_commit_step(partial(write_outbox, requested=list(made)))
            state_effects.remember(read_set, books[0], merged.beats)
            structured_rebase.remember(read_set, books[0], merged.beats)
            if any(b.effects for b in beats):
                op.add_commit_step(partial(apply_effects, beats=list(beats)))
        op.turn_stage = StagedTurnStage.INTENT_COMMITTED
        # #1115: ``last_beat`` bounds the stage's delivered part (its beats after the previous
        # stage's ``last_beat``), so a delivery stream reads its parts from storage.
        last_beat = max(numbers, default=max(committed_beats, default=0))
        entry: dict[str, Any] = {"character_id": character_id, "part": k, "last_beat": last_beat}
        if continues:
            entry["continues"] = True
        op.stage_turn(staged_turns.SPEAKER, **entry)
        await commit_stage(op)
        if FIRST_DELIVERY not in fixed:
            # #1115 (NFR-PERF-9): the first speaker stage committed is the first delivery.
            fixed[FIRST_DELIVERY] = timing.since_acceptance_ms()
            _first_delivery(fixed[FIRST_DELIVERY])
        committed_beats.update(numbers)
        committed_intros.update(i.character_id for i in intros)
        fixed["committed_effects"] = list(fixed.get("state_effects", ()))
        fixed["committed_requested"] = list(fixed.get("requested", ()))
        # The next stage revalidates against the story as this one left it.
        op.base_revision = op.timeline_revision
        op.reopen()

    async def commit_stage(op: Operation) -> None:
        """#1113: one speaker stage's commit under FR-CONC-4/16. A ``ConfigRecheck`` re-checks
        the stage's output under the configuration as it now is (as ``run_with_revalidation``
        does) and commits it again when it passes; one that fails, and every other refusal,
        is raised for ``run_with_revalidation`` to decide (a ``Regenerate`` restarts the turn
        from this stage, an ``Abandon`` ends it)."""
        rechecks = 0
        while True:
            try:
                await op.commit(decide=revalidation_decide)
                return
            except RevalidationRequired as signal:
                if not isinstance(signal.outcome, ConfigRecheck):
                    raise
                rechecks += 1
                await op.recapture_config()
                passed = await output_recheck(db, models, budget)(op, signal.outcome.changed)
                if passed and isinstance(op.read_set_source, KeyedReadSetSource):
                    passed = await op.rebase_recheck()
                op.attempts[-1]["recheck"] = "passed" if passed else "failed"
                if passed and rechecks <= op.story_settings.regenerate_retry_budget:
                    continue
                raise RevalidationRequired(
                    Regenerate(reason="rebase_failed"), signal.state
                ) from None

    def append_message(
        target: Operation,
        read: TurnRead,
        rendered: Rendered,
        outcome: Gated,
        composition: composing.Composition,
        beat: int,
    ) -> None:
        """The turn's ``message_rendered`` (its composed reply), at ``beat``."""
        target.append(
            "message_rendered",
            MessageRendered(
                text=composition.text,
                # #174: every primary, in the order they rendered (a regenerate replays them).
                render_character_ids=tuple(multis[0].order)
                if multis and multis[0].order
                else (read.character.id,),
                model=rendered.model,
                prompt_hash=rendered.prompt_hash,
                finish_reason=rendered.finish_reason,
                fallback_used=outcome.fallback_used,
                composed=True,
                # #175: a simultaneous turn's beats route against the starting placements.
                interaction_mode=_simultaneous_of(multis),
                # #177: the audience filtering the message was composed under.
                perception_level=_filtered_level(heard_state),
                player_view=view if _filtered_level(heard_state) is not None else None,
            ),
            provenance=Provenance.ENGINE,
            character_id=None,
            beat=beat,
        )

    failed_queue: list[str] = []

    async def record_clock(conn: AsyncConnection, *, timing: TurnTiming) -> None:
        # #194: the pacing increments and declared skips, at their in-turn positions.
        await world_clock.record_turn(conn, op, story_id, timing)

    async def record_schedule(
        conn: AsyncConnection, *, planned: Sequence[stopping.Planned]
    ) -> None:
        # #196 (FR-CLOCK-9): the lifecycle steps, each a derived event at its step.
        schedule = schedules[0]
        assert schedule is not None  # noqa: S101 - planned only with a schedule
        await stopping.record(conn, op, story_id, planned, present=schedule.present)

    async def fail_queue(conn: AsyncConnection) -> None:
        # A regenerate is a control action: the story's queued turns fail with it (#66).
        failed_queue[:] = await turn_gate.fail_queued(
            conn,
            story_id,
            TimelineChanged(
                "a regenerate changed the timeline before the queued turn started",
                {
                    "current_revision": int(op.base_revision or 0) + 1,
                    "control_operation_id": op.operation_id,
                },
            ),
        )

    async def write_outbox(
        conn: AsyncConnection, *, requested: Sequence[state_effects.Requested]
    ) -> None:
        await state_effects.write_outbox(conn, op, books[0], requested)

    async def apply_effects(conn: AsyncConnection, *, beats: Sequence[TurnBeat]) -> None:
        # #187 (FR-STATE-5,6): the surviving effects, in the commit, before the beats' records.
        owners = render_steps.beat_steps([b for b in beats if not b.narrator])
        roles = {cid: r.role for cid, r in roles_state[0].roles.items()} if roles_state else {}
        with beat_steps(op.operation_id, owners):
            # #216: classified against the turn's external effects (their ids).
            fixed["state_effects"] = [
                # #1113: a progressive turn's earlier stages' effects, then this commit's.
                *fixed.get("committed_effects", ()),
                *await state_effects.apply_declared(
                    conn, op, beats, books[0], roles=roles, requested=fixed.get("requested", ())
                ),
            ]

    async def write_turn(
        conn: AsyncConnection,
        *,
        read: TurnRead,
        rendered: Rendered,
        checked: Checked,
        outcome_step: bool = False,
    ) -> None:
        # #1126 (ADR-276): a commit Postgres rolled back for a conflict runs this again; what
        # it changes outside the transaction is put back first.
        op.on_commit_retry(_commit_undo(checked, fixed, clock))
        # #168 (FR-STORE-31): every record a beat derives takes the beat's declared step.
        owners = render_steps.beat_steps([b for b in checked.beats if not b.narrator])
        with beat_steps(op.operation_id, owners):
            await write_turn_body(
                conn, read=read, rendered=rendered, checked=checked, outcome_step=outcome_step
            )

    async def write_turn_body(
        conn: AsyncConnection,
        *,
        read: TurnRead,
        rendered: Rendered,
        checked: Checked,
        outcome_step: bool = False,
    ) -> None:
        """The turn's commit hooks over ``checked``'s beats; #212: a staged turn's outcome step
        (``outcome_step``) runs the same hooks over its own beats only (no player input, no
        same-turn stage), and leaves the intent's turn report as it is."""
        committing = time.perf_counter()
        clock.begin("commit")
        depended_pairs: list[tuple[CheckedClaim, lifecycle.Dependence]] = []
        ids = await beat_event_ids(conn, op.operation_id)
        say_, do_ = (None, None) if outcome_step else (say, do)
        turn_stage = (
            None if outcome_step else (staging[0] if staging and staging[0].beats else None)
        )
        if turn_stage is not None:
            # #174: the staged beats' antecedent refs name this variant.
            turn_stage.bind(int(op.turn_variant or 0))
        await write_introductions(conn, op, rendered.introductions, base_revision=op.base_revision)
        registry = await load_registry(conn, story_id)
        # #169: under partitions a hidden latent commits through ``commit_hidden`` (its scope
        # and its noticers' observations), after routing; every other latent canonizes here.
        partitioned = module_on(settings, belief_transitions.PARTITIONS_MODULE)
        latent_requests = [
            CanonRequest(
                claim=claim.proposition,
                provenance=RecordProvenance.DIRECTOR if beat.narrator else RecordProvenance.RENDER,
                visibility=beat.visibility,
                beat=beat.beat,
                claim_id=claim.claim_id,
            )
            for beat, claim in checked.latent
            if claim.proposition is not None and not (partitioned and _hidden_latent(beat))
        ]
        # FR-COMMIT-9: a claim about a consequential fact's open detail resolves it through
        # its dependence (reconciled, ``incidental``), never as a plain canon write.
        details = (
            await detail_claims(conn, story_id, checked.checked)
            if lifecycle.commitment_enabled(settings)
            else []
        )
        routed = {c.claim_id for c, _ in details if c.claim_id is not None}
        kept = [r for r in checked.requests if r.claim_id is None or r.claim_id not in routed]
        # #171 (FR-PROP-7): identity is held. A ``same_as`` between two characters is M7's
        # merge (an identity proposal instead); under partitions a narrated one is scoped to
        # its perceivers and the characters it names, after routing (``commit_identity``).
        kept, latent_requests, identity_requests, identity_refused = await identity_requests_of(
            conn, story_id, checked, kept, latent_requests, partitioned=partitioned
        )
        requests = canon_requests(checked, [*kept, *latent_requests])
        if timings[0] is not None:
            # #194 (FR-CLOCK-17): each claim at its step's start, a durative one to the next.
            requests = await _restamped(conn, op, requests, timings[0], registry)
        canonized = await canonize_all(
            conn,
            story_id,
            requests,
            operation=op,
            registry=registry,
        )
        # #481: likely duplicates among the places and objects this turn created (a notice).
        duplicate_candidates = await duplicates.find(
            conn,
            story_id,
            list(dict.fromkeys(e.entity_id for r in requests for e in r.introduces)),
            character_id=read.actor.id,
        )
        # #198 (FR-CLOCK-19, FR-EPI-14): a new plan's belief citing its canon fact; a change's
        # reschedule and the speaker's new time.
        await schedule_commit.committed(
            conn,
            op,
            checked.checked,
            canonized,
            settings=settings,
            registry=registry,
            introductions=checked.introductions,
        )
        utterance_rows = []
        # #220: each utterance's beat and stored (proposition id, proposition) pairs.
        uttered: list[tuple[int, list[tuple[str, Proposition]]]] = []
        # #166: each say's stored proposition per claim id (a lie's divergence names it).
        said: list[tuple[int, str, dict[str, str]]] = []
        for beat in checked.beats:
            if beat.kind != SAY or beat.character_id is None:
                continue
            asserted = [c for c in beat.claims if c.proposition is not None]
            props = [
                await store.write_proposition(
                    conn, story_id, c.proposition, registry, base_revision=op.base_revision
                )
                for c in asserted
                if c.proposition is not None
            ]
            utterance_rows.append(utterance_of(beat, props))
            uttered.append((beat.beat, turn_edges.stored_props(asserted, props)))
            said.append(
                (
                    beat.beat,
                    beat.character_id,
                    {c.claim_id: p for c, p in zip(asserted, props, strict=True) if c.claim_id},
                )
            )
        if say_:
            asserted = [c for c in checked.input_claims if c.proposition is not None]
            props = [
                await store.write_proposition(
                    conn, story_id, c.proposition, registry, base_revision=op.base_revision
                )
                for c in asserted
                if c.proposition is not None
            ]
            utterance_rows.append(
                utterance_of(
                    TurnBeat(
                        kind="say",
                        beat=1,
                        text=say_,
                        character_id=read.actor.id,
                        claims=tuple(c for c in checked.input_claims if c.span is not None),
                    ),
                    props,
                )
            )
            uttered.append((1, turn_edges.stored_props(asserted, props)))
            said.append(
                (
                    1,
                    read.actor.id,
                    {c.claim_id: p for c, p in zip(asserted, props, strict=True) if c.claim_id},
                )
            )
        utterance_ids = await write_utterances(conn, op, utterance_rows, event_ids=ids)
        # #161: under per-character partitions, routing writes one memory per perceiver (the
        # level read now, under the story lock: a mid-turn change routes under the new one).
        level = await scene_loader.current_level(conn, story_id)
        # #163: the turn's modeled characters, before routing (the triggering beat lands in the
        # new partition: they join the routed scene).
        joined, participants = await model_committed(
            conn, op, read, rendered, checked, level=level, settings=settings, fixed=fixed
        )
        told: adjudicate.Testified | None = None
        context_resolved: exposure_records.Pass | None = None
        spoken: speech.Spoken | None = None
        stepped: render_steps.Written | None = None
        results: list[perception.PerceptionResult] = []
        hidden_commits: list[hidden.HiddenCommit] = []
        with belief_transitions.tallying() as tally:
            # #754: the testimony, lazy-resolution and speech passes batch their epistemic
            # writes (``core.pending``); the batch is flushed after the speech pass.
            async with AsyncExitStack() as batched:
                if partitioned:
                    # #169 (FR-COMMIT-4): the hidden latents, with their noticers' observations.
                    hidden_commits = await hidden_committed(
                        conn,
                        op,
                        checked,
                        read,
                        ids=ids,
                        level=level,
                        settings=settings,
                        registry=registry,
                    )
                    # #171: the narrated identities, held by who perceived them.
                    hidden_commits += await identities_committed(
                        conn,
                        op,
                        checked,
                        read,
                        identity_requests,
                        ids=ids,
                        level=level,
                        settings=settings,
                        registry=registry,
                    )
                if level == perception.NONE:
                    await records.write_episodic(
                        conn,
                        op,
                        _episodic(checked, read, say=say_, do=do_, ids=ids),
                        settings=settings,
                    )
                else:
                    # #164: the observation sink writes each perceiver's observations here.
                    fixed["perception"] = await route_committed(
                        conn,
                        op,
                        checked,
                        read,
                        say=say_,
                        do=do_,
                        ids=ids,
                        level=level,
                        settings=settings,
                        routed=results,
                        joined=joined,
                        participants=participants,
                        # #212: the outcome step's narration routes after the intent's moves.
                        mode=perception.SEQUENTIAL
                        if outcome_step
                        else _simultaneous_of(multis) or perception.SEQUENTIAL,
                        input_qualifiers=None if outcome_step else input_qualifiers[0],
                    )
                    # #162: every witness's speech act, and the testimony its salience calls for;
                    # #164: the other witnesses' exposures, and the lazy resolutions it needs.
                    await batched.enter_async_context(pending_writes.batching(conn))
                    told = await adjudicate.testify_committed(
                        conn,
                        op,
                        results,
                        checked=checked,
                        actor=read.actor.id,
                        say=say_,
                        cast=list(read.names),
                        ids=ids,
                        adjudications=checked.adjudications,
                        read_set=read_set,
                        utterances={
                            beat: utterance_ids[n]
                            for n, (beat, _, _) in enumerate(said)
                            if n < len(utterance_ids)
                        },
                        stage=turn_stage,
                    )
                used = 0 if told is None else sum(told.exposures["resolutions"].values())
                await batched.enter_async_context(pending_writes.batching(conn))
                contexts = rendered.contexts or (
                    [] if rendered.context is None else [rendered.context]
                )
                for knowing in contexts:
                    needed = knowing.needed
                    if not (partitioned and needed and exposure_records.lazy_on(settings)):
                        continue
                    # #170: the exposures the character's context needed (#164's need site), with
                    # the model's adjudications where the turn afforded them (#174: each
                    # primary's).
                    needing = exposure_records.Pass(
                        cap=max(0, exposure_records.max_lazy_resolutions(settings) - used)
                    )
                    await exposure_records.resolve_needed(
                        conn,
                        op,
                        knowing.character_id,
                        [n.exposure.proposition for n in needed],
                        budget=needing,
                        settings=settings,
                        registry=registry,
                        decisions={
                            n.exposure.id: n.adjudicated
                            for n in needed
                            if n.adjudicated is not None
                        },
                    )
                    used += len(needing.made)
                    if context_resolved is None:
                        context_resolved = needing
                    else:
                        context_resolved.made += needing.made
                        context_resolved.capped = context_resolved.capped or needing.capped
                if checked.verifier is not None and checked.verifier.beliefs is not None:
                    # #166: what the first-person claims license: the speaker's exposures on the
                    # claims' keys (the need site), licensed beliefs and the lies' divergences.
                    spoken = await speech.speech_committed(
                        conn,
                        op,
                        _spoken(checked, said, utterance_ids, ids),
                        settings=settings,
                        registry=registry,
                        resolutions_left=exposure_records.max_lazy_resolutions(settings) - used,
                    )
                await batched.aclose()  # #754: the batch's writes, before the passes below
                if partitioned and authority and authority[0].fiats:
                    # #598 (FR-RESP-14): each presupposition of the co-author's narration the
                    # narrated character had no path to, as its ``author_fiat`` knowledge.
                    await authority_rules.fiats_committed(
                        conn,
                        op,
                        authority[0],
                        input_event_id=ids.get(1),
                        settings=settings,
                        registry=registry,
                    )
                if checked.verifier is not None and checked.verifier.beliefs is not None:
                    # #168: each render's verified steps: observations (with their memories) and
                    # beliefs citing them (``antecedent = render_step``; #174: a staged beat's
                    # through the turn's stage).
                    for step_set in checked.step_sets:
                        if not step_set.verdicts:
                            continue
                        wrote = await render_steps.steps_committed(
                            conn,
                            op,
                            holder=step_set.holder,
                            steps=step_set.steps,
                            verdicts=step_set.verdicts,
                            first_beat=step_set.first_beat,
                            beat_owner=owners_of(checked),
                            settings=settings,
                            registry=registry,
                            remember=partial(
                                _remember_observation,
                                op=op,
                                holder=step_set.holder,
                                settings=settings,
                                registry=registry,
                            ),
                            stage=turn_stage,
                        )
                        if stepped is None:
                            stepped = wrote
                        else:
                            stepped.transitions += wrote.transitions
                            stepped.memories += wrote.memories
                            stepped.refused += wrote.refused
        reveals: list[hidden.Reveal] = []
        if partitioned:
            # #169: a sincere say or a do of a hidden fact by one who knows it widens it to the
            # beat's content perceivers (their transitions are routing's and testimony's).
            reveals = await reveals_committed(
                conn, op, checked, read, results, ids=ids, level=level, registry=registry
            )
        if (
            told is not None
            or spoken is not None
            or stepped is not None
            or context_resolved is not None
        ):
            fixed["epistemic"] = {
                **({} if told is None else {"testimony": told.testimony, **told.exposures}),
                **(
                    {}
                    if context_resolved is None
                    else {"context_resolutions": context_resolved.report()}
                ),
                "transitions": tally.report(),
                **({} if spoken is None else {"speech": spoken.report()}),
                **(
                    {}
                    if stepped is None
                    else {
                        "steps": {
                            "transitions": stepped.transitions,
                            "memories": stepped.memories,
                            "refused": stepped.refused,
                        }
                    }
                ),
            }
            if (
                (told is not None and told.capped)
                or (spoken is not None and spoken.capped)
                or (context_resolved is not None and context_resolved.capped)
            ):
                checked.degradation.append(
                    (exposure_records.LAZY_RESOLUTION_CAPPED, "lazy_resolution")
                )
        if spoken is not None:
            fixed["divergences_written"] = len(spoken.divergence_ids)
        commit_report: dict[str, Any] = {}
        if lifecycle.commitment_enabled(settings):
            with replay.checking() as replayed:
                position = (read.turn, 0)
                sal = await salience.record_salience(
                    conn,
                    op,
                    checked.salient,
                    read_set=read_set,
                    position=position,
                    registry=registry,
                    on=True,
                )
                depended = await extraction.apply_dependences(
                    conn,
                    op,
                    checked.checked,
                    read_set=read_set,
                    registry=registry,
                    visibility_of=agent_scope(results) if partitioned else None,
                    paired=depended_pairs,
                )
                depended += await resolve_details(conn, op, details, registry=registry)
                await settle_follow_up(conn, op, checked, read_set=read_set, registry=registry)
                # What the follow-up render did not settle is discharged by the minimal commit.
                closed = await lifecycle.close_turn(conn, op, follow_up=None, on=True)
                commit_report = {
                    **closed.model_dump(mode="json"),
                    "salience": {
                        "entries": sal.entries,
                        "recorded": [
                            {"beat": r.beat, "outcome": r.outcome, "thunk_id": r.thunk_id}
                            for r in sal.recorded
                        ],
                        "degradation": list(sal.degradation),
                        **_declared_report(checked),
                    },
                    "canonized": len(canonized),
                    "hidden_commits": [h.report() for h in hidden_commits],
                    "reveals": [r.report() for r in reveals],
                    **({"identity_refused": identity_refused} if identity_refused else {}),
                    "follow_up": {
                        **checked.follow_up,
                        "path": _close_path(checked.follow_up, closed.minimal_commits),
                    },
                    **(await _boundary_report(conn, story_id, regenerating, depended, checked)),
                    **(
                        {"duplicate_candidates": duplicate_candidates}
                        if duplicate_candidates
                        else {}
                    ),
                }
            if "epistemic" in fixed:
                # #165: the turn's could-have-known checks (its resolutions' soft flags).
                fixed["epistemic"]["could_have_known"] = replayed.report()
            for step in closed.degradation:
                checked.degradation.append((step, "commitment"))
            if commit_report["could_have_known_flags"]:
                checked.degradation.append((knowledge_flags.FLAG_DEGRADATION, "commitment"))
        else:
            commit_report = {
                "canonized": len(canonized),
                **(
                    {
                        "hidden_commits": [h.report() for h in hidden_commits],
                        "reveals": [r.report() for r in reveals],
                    }
                    if partitioned
                    else {}
                ),
                **({"identity_refused": identity_refused} if identity_refused else {}),
                **({"duplicate_candidates": duplicate_candidates} if duplicate_candidates else {}),
            }
        fixed["commit"] = commit_report
        # FR-PROP-4: the auto predicates this turn's propositions used may now earn a
        # strengthening proposal (inert until the author approves it; #131, #491).
        await consider_proposals(
            conn,
            story_id,
            [
                *(r.claim.predicate_id for r in checked.requests),
                *(r.claim.predicate_id for r in latent_requests),
                *(
                    c.proposition.predicate_id
                    for c in (*checked.input_claims, *(c for b in checked.beats for c in b.claims))
                    if c.proposition is not None
                ),
            ],
            registry,
        )
        # #155: the turn's escalation records, in its commit.
        await yields.write(
            conn,
            story_id=story_id,
            operation_id=op.operation_id,
            position=(op.narrative_turn, op.turn_variant),
            passes=_verify_passes(checked),
            repaired={
                v.claim_id: result.accepted
                for result in checked.repairs
                for v in result.violations
                if v.claim_id is not None
            },
        )
        # #220 (FR-DIRECT-7): the turn's typed dependency edges.
        fixed["dependency_edges"] = await turn_edges.turn_edges(
            conn,
            op,
            turn=read.turn,
            beats=checked.beats,
            checked=checked.checked,
            event_ids=ids,
            utterances=[
                (uid, beat, pairs)
                for uid, (beat, pairs) in zip(utterance_ids, uttered, strict=False)
            ],
            depended=depended_pairs,
            mentions=await turn_edges.beat_mentions(conn, op.operation_id),
            cite_lines={c.character_id: c.cite_lines for c in rendered.contexts},
        )
        if outcome_step:
            # #212: the intent's turn report stands; the completion adds its own section.
            clock.end("commit")  # #1102: the intent's commit span ends with its transaction
            return
        fixed["raw_render_event_ids"] = await _raw_render_ids(conn, op.operation_id, ids, checked)
        clock.add("commit", time.perf_counter() - committing)
        await write_report(
            conn, rendered, checked, op_turn=read.turn, benched=read.present_benched_ids
        )

    async def illustrate(
        conn: AsyncConnection, *, points: list[auto_images.IllustrationPoint]
    ) -> None:
        await auto_images.queue_points(
            conn, op, points, illustration=illustration, viewpoint=viewpoint, pipeline=STRUCTURED
        )

    async def write_report(
        conn: AsyncConnection,
        rendered: Rendered,
        checked: Checked,
        *,
        op_turn: int,
        benched: tuple[str, ...] = (),
    ) -> None:
        fixed["elapsed_ms"] = budget.elapsed_ms()
        report = lite.turn_report(
            calls,
            budget,
            gated[0] if gated else None,
            fixed["elapsed_ms"],
            queued_ms=timing.queued_ms,
            first_call_offset_ms=timing.first_call_offset_ms(calls),
        )
        report["budget"] = planner.budget_report(plan, budget)
        if not kept:
            # #1115 (NFR-PERF-9): a whole turn's first delivery is its finished response.
            fixed[FIRST_DELIVERY] = timing.since_acceptance_ms()
        report[FIRST_DELIVERY] = fixed.get(FIRST_DELIVERY)
        steps = _degradation(gated[0] if gated else None, rendered, checked)
        report["degradation"] = list(dict.fromkeys(s.step for s in steps))
        report["degradation_details"] = [s.payload() for s in steps]
        if regenerating is not None:
            # The variant this regenerate replaced (#126, #154): the feedback aggregates count a
            # regeneration of that variant's message from it.
            report[REGENERATED_VARIANT] = regenerating.variant
        report["render"] = {
            "attempts": rendered.attempts,
            "structure_retries": rendered.structure_retries,
            "introductions": len(rendered.introductions),
            "introductions_denied": rendered.denied_introductions,
            "age_repairs": rendered.age_repairs,
            "narrator": rendered.narrator,
            # #168: the render's declared causal steps (#174: every primary's).
            "steps": _steps_report(checked),
        }
        if structure_failures:
            # #1092: the renders that never validated and released their safe fallback
            # (codes and JSON paths only, never the answer's text: invariant 3).
            report["structure_failures"] = list(structure_failures)
        if timings[0] is not None:
            # #194: the turn's pacing and in-turn timing.
            report["clock"] = clocking.report(timings[0])
            if report["clock"] is not None and cuts[0] is not None:
                # #196: the turn's stops and lifecycle steps (offsets and counts only).
                report["clock"]["stops"] = stopping.report(cuts[0][0], lifecycle_plan)
            if report["clock"] is not None:
                # #199: the turn's skips (counts only).
                report["clock"]["skips"] = skipping.report(skip_decisions)
        if pins.policies:
            # #206 (FR-EXT-7): the unavailability policy each unanswered external read took.
            report[unavailability.REPORT_KEY] = pins.policy_report()
        if roles_state:
            # #176: the turn's roles and what reactive narration made of them.
            report["roles"] = roles_state[0].report()
        if benched:
            # #832 (FR-MULTI-14): the characters benched present: perceiving, never rendered.
            report["bench"] = {"present": list(benched)}
        if authority and authority[0].active:
            # #180: the player's input about other characters.
            report["player_authority"] = authority[0].report()
            authority[0].count()
        if multis and multi.per_character(settings):
            # #174: the sequential turn's mode, order and staging.
            report["multi"] = multis[0].report()
            if len(multis[0].order) > 1:
                multi.count_turn(multis[0].mode)
        elif multis and multis[0].lead is not None:
            # #1164 (ADR-258): a combined render's progressive turn reports its parts and lead.
            report["multi"] = {
                "delivery": "progressive",
                "parts": list(multis[0].parts or []),
                "lead": dict(multis[0].lead),
            }
        composition = composed[0] if composed else None
        message_outcomes = (
            [composition.detection]
            if composition is not None and composition.detection is not None
            else []
        )
        report["detection"] = extraction.detection_report(
            [*checked.outcomes, *message_outcomes], checked.checked
        )
        if composition is not None:
            report["composition"] = composition.report()
        if checked.verifier is not None:
            report["verify"] = checked.verifier.report()
            if "speech" in report["verify"]:
                # #166: the lies' divergence records, written in the commit.
                report["verify"]["divergences_written"] = fixed.get("divergences_written", 0)
            report["uncertain_claims"] = [
                *checked.verifier.uncertain_claims(),
                *(u for v in checked.more_verifiers for u in v.uncertain_claims()),
            ]
            if checked.more_verifiers:
                # #174: each later primary's verification.
                report["verify_primaries"] = [v.report() for v in checked.more_verifiers]
        if checked.follow_up_verifier is not None:
            report["verify_follow_up"] = checked.follow_up_verifier.report()
        # #229 (FR-PROF-8): the gaps the turn's retrieval met, and the verdicts they mark.
        met = {g for r in rendered.retrievals for g in r.coverage_gaps}
        report["retrieval"] = {
            "coverage_gaps": [
                g.model_dump()
                for g in sorted(met, key=lambda g: (g.capability, g.from_turn, g.to_turn))
            ]
        }
        checking = await coverage_marks.gaps(
            conn, story_id, settings, readers=coverage_marks.VERIFICATION_READERS
        )
        for section in ("verify", "verify_follow_up"):
            if isinstance(report.get(section), dict):
                coverage_marks.mark_verdicts(report[section], checking, op_turn)
        for primary in report.get("verify_primaries", []):
            coverage_marks.mark_verdicts(primary, checking, op_turn)
        report["commit"] = fixed.get("commit", {})
        if "perception" in fixed:
            report["perception"] = fixed["perception"]
        # #177: the reconciled commitments, and what the output viewpoint received.
        report["reconcile"] = (
            reconciled[0] if reconciled else reconcile_rules.Reconciliation()
        ).report()
        if heard_state:
            report["audience"] = {
                "audience_filter": heard_state[0].audience_filter,
                "player_view": view,
                "withheld": sorted(b.beat for b in heard_state[0].withheld),
            }
        if "epistemic" in fixed:
            report["epistemic"] = fixed["epistemic"]
        if "modeling" in fixed:
            report["modeling"] = fixed["modeling"]
        if rendered.context is not None:
            # #170 (#182's source): what the character's context assembly read.
            report["context"] = dict(rendered.context.report)
        if len(rendered.contexts) > 1:
            report["contexts"] = [
                {"character_id": c.character_id, **dict(c.report)} for c in rendered.contexts
            ]
        if checked.repairs:
            report["repairs"] = repairs_report(checked)
        if checked.repairs or checked.repair_renders:
            # #1014 (FR-REPAIR-5): the turn's repair totals.
            report["repair"] = repair_totals(checked)
        if books[0].on:
            # #187: what the turn declared, repaired and settled, and what it committed.
            repaired_states = [
                f
                for r in checked.repairs
                for v in r.violations
                if v.result is not None
                and (f := v.result.state_finding) is not None
                and f.tag not in (TIME_STOP, UNPROMPTED_SKIP, UNESTIMATED_SKIP)
            ]
            report[state_effects.STATE_EFFECTS] = {
                **state_effects.report(
                    books[0],
                    checked.beats,
                    [*repaired_states, *state_settled, *state_capped.values()],
                ),
                "settled": len(state_settled),
                "committed": len(fixed.get("state_effects", [])),
                "requested": len(fixed.get("requested", [])),
                "state_definitions": (op.config_revisions or {}).get("state_definitions"),
            }
        report["eval_hooks"] = eval_hooks(
            report,
            raw_render_event_ids=fixed.get("raw_render_event_ids", []),
            repair_rungs=[
                {"beat": r.original.beat, "rung": r.rung, "accepted": r.accepted}
                for r in checked.repairs
            ],
            clock=clock,
        )
        extraction.record_metrics([*checked.outcomes, *message_outcomes], checked.checked)
        count_repairs(checked)
        count_degradation(report["degradation"])  # #456
        if staged_turn[0] and illustration.queues and fixed.get("illustration"):
            # #265: a staged turn's accepted illustration points, queued at its completion.
            report[auto_images.REPORT_KEY] = auto_images.staged_report(
                fixed["illustration"], illustration
            )
        await conn.execute(
            update(operations)
            .where(operations.c.operation_id == op.operation_id)
            .values(turn_report=report)
        )
        await index_records(
            conn,
            [
                operation_record(
                    SimpleNamespace(
                        operation_id=op.operation_id, story_id=story_id, turn_report=report
                    )
                )
            ],
        )
        if extraction.shadow_owed(checked.outcomes):
            await extraction.enqueue_shadow(conn, story_id, op.operation_id)
        if checked.salience_shadow and lifecycle.commitment_enabled(settings):
            # #1108: a declared turn's salience shadow sample, after the commit.
            await salience_shadow.enqueue_shadow(conn, story_id, op.operation_id)

    # -- #1114: a progressive turn's deferred settlement -------------------------------------

    def unsettled_report(rendered: Rendered, checked: Checked) -> dict[str, Any]:
        """#1114: the turn report a failed settlement leaves (its ``write_report`` never ran):
        the model calls, their counts, the degradation (``settlement_incomplete`` included),
        the budget and the elapsed time, as ``lite.turn_report`` names them. Codes and counts
        only (invariant 3)."""
        report = lite.turn_report(
            calls,
            budget,
            gated[0] if gated else None,
            budget.elapsed_ms(),
            queued_ms=timing.queued_ms,
            first_call_offset_ms=timing.first_call_offset_ms(calls),
        )
        report["budget"] = planner.budget_report(plan, budget)
        steps = _degradation(gated[0] if gated else None, rendered, checked)
        report["degradation"] = list(dict.fromkeys(s.step for s in steps))
        report["degradation_details"] = [s.payload() for s in steps]
        if checked.repairs:
            # #1147: the delivered stages' repairs, as ``write_report`` records them.
            report["repairs"] = repairs_report(checked)
        if checked.repairs or checked.repair_renders:
            report["repair"] = repair_totals(checked)
        return report

    async def settle() -> None:
        """#1114 (ADR-241, FR-EXT-16): a progressive turn's last stage, after its completion
        (the last delivery) committed and before its slot is given back: the work no delivered
        text depends on, in a ``whole`` turn's order (who the turn models, the witnesses'
        testimony, what the player's ``do`` shows; then the turn's commit hooks: routing and
        memories, testimony, reveals, salience, dependences, ``close_turn``, proposals, turn
        edges, and the turn report), committed as the ``settlement`` stage (the slot given
        back). A failure leaves the delivered stages committed and closes the turn
        ``settlement_incomplete`` (``staged.close_unsettled``)."""
        budget.resume()
        ctx = settling_ctx[0]
        read_, checked_ = ctx.read, ctx.checked
        rendered_ = staged_ctx[0].rendered
        op.base_revision = op.timeline_revision
        op.reopen()
        try:
            await settlement_calls(read_, checked_, ctx.sections, modeling=True)
            release_after_settlement()
            op.add_commit_step(
                partial(write_turn, read=read_, rendered=rendered_, checked=checked_)
            )
            op.turn_stage = StagedTurnStage.COMPLETED
            op.stage_turn(staged_turns.SETTLEMENT)
            await op.commit(decide=revalidation_decide)
        except Exception as exc:
            op.drop_continuation()
            reason = progressive.reason_of(exc)
            checked_.degradation.append((SETTLEMENT_INCOMPLETE, reason))
            closed = await staged_turns.close_unsettled(
                db, story_id, op.operation_id, reason, unsettled_report(rendered_, checked_)
            )
            if not closed and isinstance(exc, RevalidationRequired):
                # #1147: a discard abandoned the turn meanwhile and the settlement's commit
                # revalidation refused it (``Abandon``): 409, as a stage's discard is.
                raise TimelineChanged(
                    "a control action changed the timeline while the turn was settling",
                    {
                        "current_revision": exc.state.current_revision,
                        "operation_id": op.operation_id,
                    },
                ) from None
            if not closed:
                raise  # a discard abandoned the turn meanwhile: its error is the answer
            count_repairs(checked_)  # #1147: the delivered stages' repairs
            count_degradation([SETTLEMENT_INCOMPLETE])

    # -- #212: a staged turn's later stages -------------------------------------------------

    async def run_stages() -> None:
        """Stages 2 to 4 of the staged turn whose intent just committed (see
        ``orchestrator.structured.staged``): claim every synchronous row, wait for their
        outcomes with the deadline clock paused (NFR-PERF-6), record them in one transaction,
        then complete the turn with its outcome step."""
        # #213: the intent committed, nothing claimed.
        crash.hit("staged.after_intent")
        book = books[0]
        synchronous = staged_turns.synchronous_of(book, fixed.get("requested", ()))
        start = await staged_turns.next_beat(db, op.operation_id)
        assert op.narrative_turn is not None  # noqa: S101 - the intent committed
        assert op.turn_variant is not None  # noqa: S101
        position = Position(op.narrative_turn, op.turn_variant, 0, start, 0)
        budget.pause()
        try:
            claims = await staged_turns.claim_all(db, op, synchronous, registry=providers)
            answers = await staged_turns.await_outcomes(
                db, synchronous, claims, staged_turns.wait_of(book, synchronous)
            )
            recorded = await staged_turns.record_outcomes(db, op, book, pins, answers, position)
        finally:
            budget.resume()
        await complete_staged(answers, recorded, start)
        # #213: the completion committed, the response not stored.
        crash.hit("staged.after_completion")

    async def subject_places(answers: Mapping[str, staged_turns.Answer]) -> dict[str, str]:
        """#212: each outcome's subject character (the effect's scope key, else the actor) and
        where they are once the intent's moves are made: the outcome step's narration is
        located there."""
        read_ = staged_ctx[0].read
        async with db.connect() as conn:
            state, moves = await scene_loader.load_scene(conn, story_id, read_.turn)
        for _, step in sorted(moves.items()):
            state = state.moved(step)
        found: dict[str, str] = {}
        for answer in answers.values():
            subject = answer.request.scope_key or read_.actor.id
            place = state.at(subject)
            if place is not None:
                found.setdefault(subject, place)
        return found

    async def actor_place() -> str | None:
        """#213: where the turn's actor is once the intent's moves are made (the deterministic
        outcome narration is located there)."""
        read_ = staged_ctx[0].read
        async with db.connect() as conn:
            state, moves = await scene_loader.load_scene(conn, story_id, read_.turn)
        for _, step in sorted(moves.items()):
            state = state.moved(step)
        found: str | None = state.at(read_.actor.id)
        return found

    def located(beat: TurnBeat, places: Mapping[str, str], names: Mapping[str, str]) -> TurnBeat:
        """``beat`` (an outcome-step narration) located at its subject's place: the subject it
        names, else the first one; a location the render declared stands."""
        if beat.qualifiers.location is not None or not places:
            return beat
        named = [c for c in places if names.get(c) and names[c].casefold() in beat.text.casefold()]
        place = places[named[0] if named else next(iter(places))]
        return replace(beat, qualifiers=replace(beat.qualifiers, location=place))

    async def render_outcome_step(
        answers: Mapping[str, staged_turns.Answer],
        recorded: staged_turns.Recorded,
        start: int,
        pending: Sequence[Any],
        places: Mapping[str, str],
    ) -> tuple[Rendered, Checked] | None:
        """#212: the outcome step: one narrator render narrating every result
        (``staged_turns.lines``), verified by the turn verifier at its own positions (the
        post-effect versions pinned there), its sentences asserting an unsettled change found
        (``outcome_step_findings``) and repaired, then its perception qualifiers validated;
        ``None`` when it rendered no narration."""
        ctx = staged_ctx[0]
        read_ = ctx.read
        book = books[0]
        sections = replace(
            ctx.narrator_sections,
            constraints=staged_turns.lines(answers, recorded, dict(read_.names)),
            pending_outcomes=(),
            illustrate_instruction="",  # #265: the outcome step marks no illustration point
            salience_instruction="",  # #1108: its schema asks for no declaration
        )
        inputs = prompts.narrator_inputs(
            sections, read_.actor, say=None, do=None, budget=ctx.budget_tokens
        )
        params = render_params(
            ModelParams(temperature=read_.resolved.temperature, top_p=read_.resolved.top_p),
            read_.resolved.max_tokens,
        )
        rendering = time.perf_counter()
        clock.begin("render")
        # #214: the outcome step spends O, reserved at planning: its render and output check
        # held, its extraction the owner-only extraction slot.
        planner.draw_outcome(budget, plan)
        with budget.charging(NARRATOR_RENDER):
            narr, retries = await render_beats(
                models,
                inputs,
                render_schema(
                    actor_id=None,
                    player_id=read_.player_id,
                    cast_ids=ctx.cast_ids,
                    cast_names=read_.names,
                    max_beats=ctx.max_beats,
                    states=book.tracked(),
                    states_level=book.level,
                    clock_level=book.clock_level,
                    clock_fixed=book.clock_fixed,
                    items=book.names_item,
                ),
                variant=NARRATOR_VARIANT,
                params=params,
                budget=budget,
            )
        narr, _, _ = hold_length(narr, ctx.max_chars, hidden=ctx.hidden)
        made, sketches = _beats_of(narr, start=start, actor=None, narrator=True)
        names = dict(read_.names)
        beats: list[TurnBeat] = []
        kept: dict[int, list[PropositionSketch]] = {}
        for b in made:
            if b.kind != NARRATION:
                continue
            number = start + len(beats)
            kept[number] = sketches.get(b.beat, [])
            beats.append(
                located(
                    replace(b, beat=number, effects=(), advances=(), reschedules=()),
                    places,
                    names,
                )
            )
        if not beats:
            clock.end("render")  # #1102: no render to time; its span ends here
            return None
        _, _, messages = models.prepare("generation", inputs, variant=NARRATOR_VARIANT)
        rendered_out = Rendered(
            beats=beats,
            sketches=kept,
            introductions=[],
            retrievals=[],
            attempts=1,
            structure_retries=retries,
            latent_holder_repairs=narr.latent_holder_repairs,
            clock_effects_dropped=narr.clock_effects_dropped,
            narrator_kinds_dropped=narr.narrator_kinds_dropped,
            narrator=True,
            model=calls.calls[-1].model if calls.calls else None,
            prompt_hash=prompt_hash(messages),
            finish_reason="stop",
            narrator_inputs=inputs,
        )
        clock.add("render", time.perf_counter() - rendering)
        checked_out = await check_turn(
            db,
            models,
            story_id,
            read_,
            rendered_out,
            say=None,
            do=None,
            operation_id=op.operation_id,
            read_set=read_set,
            configuration=configuration,
            budget=budget,
            clock=clock,
            first_claim=len(ctx.checked.checked),
            introductions=ctx.checked.introductions,
        )
        settled = staged_turns.all_confirmed(answers)

        def unconfirmed(beats_: Sequence[TurnBeat]) -> list[CheckedClaim]:
            found = state_effects.outcome_step_findings(
                book, beats_, pending, exchange_settled=settled
            )
            return state_effects.claims_of(found, beats_, f"{op.operation_id}:outcome")

        # FR-EXT-15: an outcome the game did not confirm, or a grant not committed, is
        # repaired like an intent beat's (#209's external_outcome_unconfirmed); #1035: and a
        # repair candidate repeating it is rejected.
        checked_out.checked += unconfirmed(checked_out.beats)
        checked_out = await repair_turn(
            db,
            models,
            story_id,
            read_,
            rendered_out,
            checked_out,
            operation_id=op.operation_id,
            read_set=read_set,
            configuration=configuration,
            budget=budget,
            context=ctx.context,
            render_ids=cast_.render_ids,
            fallback=lite._fallback_lines(read_.inputs, cast_),
            narrator_inputs=inputs,
            book=book,
            # #1014: the intent's beats count for the drop rule.
            before=ctx.checked,
            candidate_findings=lambda made: unconfirmed([made]),
        )
        checked_out = await validate_perception(db, story_id, read_, checked_out, settings)
        return rendered_out, checked_out

    async def complete_staged(
        answers: Mapping[str, staged_turns.Answer], recorded: staged_turns.Recorded, start: int
    ) -> None:
        """#212 stage 4: the outcome step rendered (``render_outcome_step``), or, when no
        render can start before the deadline or the render fails,
        ``staged_turns.deterministic_outcome`` (#213); its beats committed as
        later beats of the turn through the turn's commit hooks (``write_turn``), with the
        turn's message composed over every committed beat; ``turn_stage = completed``, the
        slot given back."""
        ctx = staged_ctx[0]
        read_ = ctx.read
        book = books[0]
        requested = list(fixed.get("requested", ()))
        pending = state_effects.unsettled(
            book,
            ctx.checked.beats,
            requested,
            confirmed={k for k, a in answers.items() if a.status == staged_turns.CONFIRMED},
            granted=recorded.granted(),
        )
        places = await subject_places(answers)
        out: tuple[Rendered, Checked] | None = None
        cause: str | None = None
        if budget.expired() or not budget.can_start(OUTCOME):
            cause = "deadline"
        else:
            try:
                out = await render_outcome_step(answers, recorded, start, pending, places)
                cause = None if out is not None else "empty"
                if out is not None and not await output_passes(
                    models,
                    [" ".join(b.text for b in out[1].beats if b.text)],
                    ctx.context,
                    budget=budget,
                    render_ids=cast_.render_ids,
                ):
                    # #214: the outcome step's own output check (the second output checkpoint,
                    # O's G_out): a narration the output policies refuse is not committed.
                    out, cause = None, "guardrail"
            except Exception as exc:
                # FR-EXT-17: a failed outcome render never undoes the outcome; the turn
                # completes with the deterministic narration instead.
                log.warning("staged turn: outcome render failed: %s", type(exc).__name__)
                cause = "render_failed"
        if out is None:
            # #213 (FR-EXT-17): the deterministic outcome narration, at the actor's place;
            # #214: plus a sentence per grant the settlement held pending.
            beats = staged_turns.deterministic_outcome(
                answers,
                start,
                actor=read_.names.get(read_.actor.id) or read_.actor.name,
                location=await actor_place(),
                recorded=recorded,
            )
            out = (
                Rendered(
                    beats=beats,
                    sketches={},
                    introductions=[],
                    retrievals=[],
                    narrator=True,
                    finish_reason="deterministic",
                ),
                Checked(
                    beats=beats,
                    input_claims=[],
                    input_mentions=[],
                    outcomes=[],
                    checked=[],
                    requests=[],
                    latent=[],
                    mentions={},
                    verifier=None,
                    salient=[],
                ),
            )
        rendered_out, checked_out = out
        # #214: what the outcome step held and did not spend goes back before the composition.
        budget.release_to(0)
        merged = _merge_checked(_copy_checked(ctx.checked), checked_out)
        if rendered_out.clock_effects_dropped:
            # #1046 (#996): a clock change the outcome step's own render dropped is the turn's
            # too (``_degradation`` lists a step once, however many renders dropped one).
            merged.degradation.append((CLOCK_EFFECT_DROPPED, "state"))
        # #1034 (FR-REPAIR-5): the outcome step's repairs are the turn's. The response
        # (``result``) and the stored report (the history read) read the merged check.
        found[:] = [merged]
        heard = await audience_of(
            db,
            story_id,
            read_,
            merged,
            viewpoint=viewpoint,
            player_view=view,
            settings=settings,
            say=say,
            do=do,
            input_qualifiers=input_qualifiers[0],
            mode=perception.SIMULTANEOUS if ctx.simultaneous else perception.SEQUENTIAL,
            bounds=ctx.bounds,
        )
        heard_state[:] = [heard]
        context = await turn_guard(db, story_id, read_, [p.id for p in ctx.order], merged)
        composing_at = time.perf_counter()
        clock.begin("composition")
        composition = await compose_turn(
            db,
            models,
            story_id,
            read_,
            merged,
            viewpoint=viewpoint,
            operation_id=op.operation_id,
            configuration=configuration,
            budget=budget,
            context=context,
            render_ids=cast_.render_ids,
            fallback=lite._fallback_lines(read_.inputs, cast_),
            reserved=ctx.reserved,
            heard=heard,
            # FR-EXT-15: the completed message may state only what the game confirmed.
            outcome_check=state_effects.pending_check(
                pending, exchange_settled=staged_turns.all_confirmed(answers)
            ),
            polish=not ctx.progressive,
        )
        clock.add("composition", time.perf_counter() - composing_at)
        composed[:] = [composition]
        op.reopen()
        beats = [
            replace(b, mentions=tuple(m.as_payload() for m in checked_out.mentions.get(b.beat, ())))
            for b in checked_out.beats
        ]
        last = max((b.beat for b in beats), default=start - 1)
        for event_type, payload in [*_repair_events(checked_out), *_qualifier_events(checked_out)]:
            op.append(
                event_type, payload, provenance=Provenance.ENGINE, character_id=None, beat=last + 1
            )
        stage_beats(op, beats)
        append_message(op, read_, ctx.rendered, ctx.outcome, composition, last + 1)
        op.add_commit_step(
            partial(
                write_turn,
                read=read_,
                rendered=rendered_out,
                checked=checked_out,
                outcome_step=True,
            )
        )
        report = {
            "effects": [{"outbox_id": k, "status": a.status} for k, a in answers.items()],
            "settled": [{"state": x.state, "result": x.result} for x in recorded.settled],
            "outcome_step": {
                "beats": [b.beat for b in beats],
                "deterministic": rendered_out.finish_reason == "deterministic",
                "cause": cause,
                "repairs": repairs_report(checked_out),
                "verify": None if checked_out.verifier is None else checked_out.verifier.report(),
            },
            "composition": composition.report(),
        }
        steps = _degradation(gated[0] if gated else None, released[0] if released else None, merged)
        op.add_commit_step(
            partial(
                staged_turns.write_report,
                operation_id=op.operation_id,
                report=report,
                details=[s.payload() for s in steps],
                # #1037 (FR-REPAIR-5): the turn's repair totals, the outcome step's included.
                repair=(repair_totals(merged) if merged.repairs or merged.repair_renders else None),
            )
        )
        # #265: the intent's illustration points, queued in the completion's commit.
        op.add_commit_step(partial(auto_images.queue_staged, op=op, pipeline=STRUCTURED))
        op.turn_stage = StagedTurnStage.COMPLETED
        op.stage_turn(staged_turns.COMPLETION)
        await op.commit()
        # #1037 (FR-REPAIR-5): the outcome step's repairs and the degradation steps it added,
        # counted at the completion's commit (the intent's were counted at the intent's).
        for repaired in checked_out.repairs:
            count_repair(
                repaired.rung, repaired.repair_class.value, dropped=repaired.drop_cause is not None
            )
        counted = {
            s.step
            for s in _degradation(
                gated[0] if gated else None, released[0] if released else None, ctx.checked
            )
        }
        count_degradation(dict.fromkeys(s.step for s in steps if s.step not in counted))

    async def result(conn: AsyncConnection | AsyncEngine, committed: Operation) -> RespondResult:
        # #177: the committed turn's beats through the same audience filter.
        filtered = await filtered_turn_beats(
            conn, story_id, committed.operation_id, viewpoint, player_view=view
        )
        beats = filtered.items
        reply = next(item for item in beats if item.kind == "message_rendered")
        # #187 (FR-RESP-7): the committed State changes, a hidden State's for omniscient only.
        if isinstance(conn, AsyncConnection):
            changed = await state_effects.committed(
                conn,
                story_id,
                committed.operation_id,
                omniscient=is_omniscient(viewpoint),
                done=fixed.get("state_effects", ()),
                requested=fixed.get("requested", ()),
            )
        else:
            async with conn.connect() as reading:
                changed = await state_effects.committed(
                    reading,
                    story_id,
                    committed.operation_id,
                    omniscient=is_omniscient(viewpoint),
                    done=fixed.get("state_effects", ()),
                    requested=fixed.get("requested", ()),
                )
        assert committed.narrative_turn is not None  # noqa: S101 - a committed turn's position
        # #217 (FR-EXT-21 (e)): what late settlements committed since the previous response.
        if isinstance(conn, AsyncConnection):
            settled = await state_effects.settled_effects(
                conn, story_id, committed.narrative_turn, omniscient=is_omniscient(viewpoint)
            )
        else:
            async with conn.connect() as reading:
                settled = await state_effects.settled_effects(
                    reading,
                    story_id,
                    committed.narrative_turn,
                    omniscient=is_omniscient(viewpoint),
                )
        assert committed.turn_variant is not None  # noqa: S101
        assert committed.timeline_revision is not None  # noqa: S101
        outcome = gated[0] if gated else None
        fields: dict[str, Any] = {
            "message": FinishedMessage(
                message_id=reply.message_id,
                text=reply.text,
                mode=composed[0].mode if composed else None,
            ),
            "beats": beats,
            "turn": committed.narrative_turn,
            "variant": committed.turn_variant,
            "timeline_revision": committed.timeline_revision,
            "output_viewpoint": viewpoint,
            "audience_filter": filtered.audience_filter,
            "player_view": view,
            "reconcile": [p.body() for p in reconciled[0].pairs] if reconciled else [],
            "state_effects": changed,
            "settled_effects": settled,
            "model_calls": list(calls.calls),
            "elapsed_ms": fixed.get("elapsed_ms", budget.elapsed_ms()),
            "call_counts": calls.by_purpose(),
            "budget": BudgetReport(**budget.report()),
            "queued_ms": timing.queued_ms,
            "first_call_offset_ms": timing.first_call_offset_ms(calls),
            **lite.guardrail_fields(outcome),
            **lite._stamp_fields(stamped[0] if stamped else None),
            "profile": ProfileVersionRef(id=captured.profile_id, version=captured.version),
            "config_revision": configuration.config_revision,
            # #193: the world clock before and after the turn (none with the clock off).
            "clock": await turn_clock_of(
                conn, story_id, committed.narrative_turn, committed.turn_variant
            ),
            # #210 (FR-EXT-10): how many effects the reconciliation status lists.
            "reconciliation": await core_outbox.summary(conn, story_id),
            # #211 (FR-EXT-14): what the commit's flips could not undo.
            "reconciliation_required": [
                {k: v for k, v in asdict(r).items() if v is not None}
                for r in committed.effects.reconciliation_required
            ],
        }
        # #229 (FR-PROF-8): the earlier turns a capability the turn read has no data for.
        if isinstance(conn, AsyncConnection):
            gapped = await _coverage_gaps(conn, story_id, settings, committed.narrative_turn)
        else:
            async with conn.connect() as reading:
                gapped = await _coverage_gaps(reading, story_id, settings, committed.narrative_turn)
        if gapped:
            fields["coverage_gaps"] = [g.model_dump() for g in gapped]
        noticed = authority[0].notices(committed.narrative_turn) if authority else ()
        if noticed:
            # #598 (FR-RESP-14): the turn's notices, with whether it has external effects.
            fields["notices"] = await authority_rules.notices_of(
                conn, story_id, committed.operation_id, noticed
            )
        steps = _degradation(
            outcome, released[0] if released else None, found[0] if found else None
        )
        fields["degradation"] = list(dict.fromkeys(s.step for s in steps))
        # #1014: a repair's per-beat entries for the beats the response shows.
        fields["degradation_details"] = [
            _step_of(d)
            for d in visible_details([s.payload() for s in steps], beats, is_omniscient(viewpoint))
        ]
        if multis and multi.per_character(settings):
            # #175: the mode the turn ran in, as requested (one primary included).
            fields["interaction_mode"] = multis[0].mode
        if present_state:
            # #1019: who Epistrel took as present (every structured mode).
            fields["present_character_ids"] = list(present_state[0])
        if roles_state:
            # #176 (FR-MULTI-7,10, NFR-PERF-7 (6)).
            found_roles = roles_state[0]
            fields["roles"] = {c: r.payload() for c, r in found_roles.roles.items()}
            fields["escalation_deferred"] = list(found_roles.escalation_deferred)
            fields["deferred_characters"] = list(found_roles.deferred)
            fields["reduced_characters"] = list(found_roles.reduced)
        if multis and len(multis[0].order) > 1:
            # #174: the primaries in the order they rendered; one not in the scene is named.
            fields["order"] = list(multis[0].order)
            fields["warnings"] = [
                *fields.get("warnings", []),
                *(
                    TurnWarning(kind=multi.PRIMARY_NOT_PRESENT, character_id=c)
                    for c in multis[0].not_present
                ),
                *(
                    [TurnWarning(kind=multis[0].tie_break_warning)]
                    if multis[0].tie_break_warning
                    else []
                ),
            ]
            # #175: a simultaneous turn's settled conflicts.
            fields["adjudications"] = list(multis[0].adjudications)
        # #261 (FR-IMG-5): the story images positioned within the turn, for its viewpoint.
        fields["images"] = await story_images.images_for_operation(
            conn, story_id, committed.narrative_turn, committed.turn_variant or 0, viewpoint
        )
        # #265 (FR-IMG-6): the automatic images the turn queued (a staged turn's at completion).
        fields["pending_images"] = await lite._pending(conn, committed.operation_id)
        if regenerating is not None:
            return RegenerateResult(**fields, previous_variant=regenerating.variant)
        return RespondResult(**fields)

    call = idempotency.current_call()
    if call is not None:
        call.result_in_commit = result
    retiring = () if regenerating is None else await _retiring(db, story_id, regenerating.turn)
    # A regenerate reads the story as it stood before the variant it replaces (#154): that
    # variant's records are left out of every derived read; its own commit retires them.
    # #621: the turn reads each registry once per attempt (``begin`` starts each afresh).
    with (
        excluding(retiring),
        external_values.pinning(pins),
        registry_turn_cache(),
        turn_memo.scope(),
    ):
        stopped = False
        try:
            try:
                await run_with_revalidation(
                    op,
                    begin=begin,
                    generate=generate,
                    read_set=read_set,
                    config_recheck=output_recheck(db, models, budget),
                )
            except ModelUnavailable as exc:
                if exc.reason in (INVALID_STRUCTURE, AGE_UNREPAIRED):
                    await _record_structure_failure(
                        db,
                        op.operation_id,
                        failure_record(exc, rendering[0] if rendering else None),
                    )
                raise
        except Exception as exc:
            if not kept:
                raise
            # #1113 (ADR-236): a failure after a committed speaker stage ends the turn
            # incomplete there: its stages stay committed, its slot is given back.
            await staged_turns.close_incomplete(
                db, story_id, op.operation_id, progressive.reason_of(exc)
            )
            if not isinstance(exc, progressive.Stopped):
                raise
            stopped = True
        if stopped:
            # A deadline or a budget refusal: what the stages committed, and the turn's state.
            partial_result = await staged_turns.recompose(db, op.operation_id)
            await staged_turns.store_response(db, op, call, partial_result)
            return partial_result
        if kept:
            # #1113: a progressive turn has no claim or outcome; #1114: its settlement.
            await settle()
        elif op.is_staged_turn and op.status is OperationStatus.COMMITTED:
            # #212: the intent committed; the turn waits on the game, then completes.
            try:
                await run_stages()
            except TimelineChanged:
                # A discard abandoned the turn meanwhile (FR-EXT-17): its remaining stages
                # never commit, and the slot it held goes back now.
                await turn_gate.release_now(db, story_id, op.operation_id)
                raise
            except Exception:
                # #213 (FR-EXT-17): a failed stage leaves the turn at its last committed stage,
                # holding its slot; the slot's lease ends now, so a same-key retry (or the
                # recovery sweep) resumes the turn at once.
                await turn_gate.lapse(db, story_id, op.operation_id)
                raise
    timing.observe(calls)
    if not kept and FIRST_DELIVERY in fixed:
        _first_delivery(fixed[FIRST_DELIVERY])
    if op.is_staged_turn:
        # #212 stage 5: the finished response, stored under the idempotency key.
        finished = await result(db, op)
        await staged_turns.store_response(db, op, call, finished)
        return finished
    if call is not None and call.stored_in_commit:
        stored: RespondResult = call.committed_value
        return stored
    return await result(db, op)


FIRST_DELIVERY = "time_to_first_delivery_ms"
"""#1115 (NFR-PERF-9): the turn report's time to first delivery, in milliseconds from the
request's acceptance (``lite.TurnTiming.since_acceptance_ms``)."""


def _first_delivery(ms: int) -> None:
    """#1115 (NFR-PERF-9): one turn's time to first delivery, observed once: the histogram
    ``epistrel_turn_first_delivery_seconds`` and its unit span's attribute (a number only,
    invariant 3)."""
    stages.observe_first_delivery(ms / 1000)
    tracing.annotate_unit({"epistrel.time_to_first_delivery_ms": ms})


async def _record_structure_failure(
    db: AsyncEngine, operation_id: str, record: Mapping[str, Any]
) -> None:
    """#1092: a turn that failed because a render never validated keeps why, readable after the
    fact: its operation's ``turn_report.failure`` (``render.failure_record``: the render, the
    reason, the attempts and content-free structural codes) and one WARNING line with the same
    (invariant 3: no generated text). Recording never masks the turn's own error."""
    log.warning(
        "structured turn %s failed: render %s never validated after %s attempts (%s); "
        "structural errors: %s",
        operation_id,
        record.get("render"),
        record.get("attempts"),
        record.get("reason"),
        record.get("structural_errors"),
    )
    try:
        async with db.begin() as conn:
            await conn.execute(
                update(operations)
                .where(operations.c.operation_id == operation_id)
                .values(turn_report={"failure": dict(record)})
            )
    except Exception as exc:  # the turn's own error is the one raised
        log.warning("could not record the failed turn's structure: %s", type(exc).__name__)


async def _retiring(db: AsyncEngine, story_id: str, turn: int) -> tuple[str, ...]:
    """The active operations a regenerate of ``turn`` retires (``Operation._retire_variant``'s
    set, read before the turn so its reads can leave them out)."""
    async with db.connect() as conn:
        found = await conn.scalars(
            select(operations.c.operation_id)
            .where(
                operations.c.story_id == story_id,
                operations.c.narrative_turn >= turn,
                operations.c.status == OperationStatus.COMMITTED.value,
                active_operation(operations),
            )
            .order_by(operations.c.operation_id)
        )
        return tuple(str(i) for i in found)


async def _boundary_report(
    conn: AsyncConnection,
    story_id: str,
    regenerating: RecordedTurn | None,
    depended: Sequence[lifecycle.Dependence],
    checked: Checked,
) -> dict[str, Any]:
    """``turn_report.commit``'s commit-boundary counts (#154): what the regenerate reverted and
    reopened, the reconciliations its dependences ran and the bindings it rejected."""
    reverted = reopened = 0
    if regenerating is not None:
        found = await boundary.summary(conn, story_id, regenerating.turn, regenerating.variant)
        reverted, reopened = found.reverted_facts, found.reopened_thunks
    rejected = [r.as_payload() for r in checked.rejected_bindings]
    rejected += [
        {
            "claim_id": None,
            "beat": None,
            "thunk_id": d.thunk_id,
            "bound_entity": getattr(d.reconciliation, "bound_entity", None),
            "conflicting_records": list(getattr(d.reconciliation, "conflicting_records", ())),
            "conflicting_lines": list(getattr(d.reconciliation, "conflicting_lines", ())),
        }
        for d in depended
        if d.kind == "rejected"
    ]
    return {
        "reverted_facts": reverted,
        "reopened_thunks": reopened,
        "reconciliations": len(checked.rejected_bindings)
        + sum(1 for d in depended if d.reconciliation is not None),
        "rejected_bindings": rejected,
        # #165 (FR-COMMIT-11): a warning, never a rejection.
        "could_have_known_flags": [
            d.flag.as_payload() for d in depended if d.kind == "committed" and d.flag is not None
        ],
    }


async def _coverage_gaps(
    conn: AsyncConnection, story_id: str, settings: ProfileSettings, turn: int
) -> list[coverage_marks.CoverageGap]:
    """#229: the gaps before ``turn`` of every capability the turn's reads use."""
    readers = tuple(
        dict.fromkeys((*coverage_marks.RETRIEVAL_READERS, *coverage_marks.VERIFICATION_READERS))
    )
    return await coverage_marks.gaps(conn, story_id, settings, readers=readers, window=(1, turn))


def _with_context(draft: Draft, retrieval: RetrievalResult) -> Draft:
    """``draft`` carrying, beside what it already holds, the records and pins ``retrieval``
    placed in its prompt (FR-GUARD-5)."""
    found = draft_context(retrieval, draft)
    return Draft(
        text=draft.text,
        model=draft.model,
        prompt_hash=draft.prompt_hash,
        finish_reason=draft.finish_reason,
        context=tuple(dict.fromkeys((*draft.context, *found.context))),
        pins=tuple(dict.fromkeys((*draft.pins, *found.pins))),
    )


def _spoken(
    checked: Checked,
    said: Sequence[tuple[int, str, Mapping[str, str]]],
    utterance_ids: Sequence[str],
    ids: Mapping[int, str],
) -> list[speech.SpokenBeat]:
    """The turn's says as #166's commit step reads them: each beat's speaker, utterance id
    (``write_utterances`` answers them in row order), classified claims and stored propositions."""
    by_beat: dict[int, list[CheckedClaim]] = {}
    for c in checked.checked:
        if c.claim.beat is not None and c.claim.channel == SAY:
            by_beat.setdefault(c.claim.beat, []).append(c)
    return [
        speech.SpokenBeat(
            beat=beat,
            speaker=speaker,
            utterance_id=utterance_ids[n] if n < len(utterance_ids) else None,
            claims=tuple(by_beat.get(beat, ())),
            proposition_ids=props,
            event_id=ids.get(beat),
        )
        for n, (beat, speaker, props) in enumerate(said)
    ]


def _relation(claims: Sequence[AssertedClaim], kind: str) -> str:
    from epistrel.core.turns.beats import objective_relation_of

    del kind
    return objective_relation_of(claims)


def _commit_undo(checked: Checked, fixed: dict[str, Any], clock: StageClock) -> Callable[[], None]:
    """#1126 (ADR-276): what a turn's ``write_turn`` commit step changes outside its
    transaction, as it is now: the degradation steps it appends to ``checked``, the report
    entries it sets in ``fixed`` (some only on some branches) and the commit time and span it
    books on ``clock``. The callable puts them back before a retried commit runs the step
    again (``Operation.on_commit_retry``)."""
    degradation = len(checked.degradation)
    kept = dict(fixed)
    timing = clock.checkpoint()

    def undo() -> None:
        del checked.degradation[degradation:]
        fixed.clear()
        fixed.update(kept)
        timing()

    return undo


def _degradation(
    outcome: Gated | None, rendered: Rendered | None, checked: Checked | None
) -> list[DegradationStep]:
    """Every stage's degradation with its cause: the output gate's (``guardrail_fields``),
    retrieval's, detection's, verification's, the latent routing's, salience's and the
    ledger's, each once; NFR-PERF-7's steps first, in its order (``planner.ladder_rank``)."""
    steps = list(lite._degradation_details(outcome))
    seen = {s.step for s in steps}
    extra: list[tuple[str, str]] = []
    if rendered is not None:
        for retrieval in rendered.retrievals:
            extra += [(d, "retrieval") for d in retrieval.degradation]
        if rendered.denied_introductions:
            extra.append((INTRODUCTION_DENIED, "allow_new_arrivals"))
        if rendered.latent_holder_repairs:
            extra.append((LATENT_HOLDER_REPAIRED, "latent"))
        if rendered.clock_effects_dropped:
            extra.append((CLOCK_EFFECT_DROPPED, "state"))  # #996
        if rendered.narrator_kinds_dropped:
            extra.append((NARRATOR_KIND_DROPPED, "narrator"))  # #1059
        if rendered.foreign_beats_dropped:
            extra.append((FOREIGN_BEAT_DROPPED, "render"))  # #1092
    if checked is not None:
        extra += checked.degradation
    for step, cause in extra:
        if step not in seen:
            seen.add(step)
            steps.append(DegradationStep(step=step, cause=cause))
    if checked is not None:
        # #1014 (FR-REPAIR-5): the repair ladder's entries are per beat, by beat number (not
        # once per step); the flat ``degradation`` list stays once per step.
        per_beat = repair_details(checked)
        covered = {(d.step, d.cause) for d in per_beat}
        steps = [s for s in steps if (s.step, s.cause) not in covered] + per_beat
    # NFR-PERF-7's steps first, in its order; the rest as taken (#156).
    return sorted(steps, key=lambda s: planner.ladder_rank(s.step))


def repair_details(checked: Checked) -> list[DegradationStep]:
    """#1014: the repair ladder's per-beat ``degradation_details`` entries
    (``RepairResult.detail``), by beat number."""
    return [
        _step_of(d)
        for r in sorted(checked.repairs, key=lambda r: r.original.beat)
        for d in r.detail()
    ]


def _step_of(entry: Mapping[str, Any]) -> DegradationStep:
    violations = entry.get("violations")
    return DegradationStep(
        step=str(entry["step"]),
        cause=str(entry["cause"]),
        beat=entry.get("beat"),
        character_id=entry.get("character_id"),
        rung=entry.get("rung"),
        violations=None if violations is None else tuple(violations),
        kind=entry.get("kind"),
    )


def _before_steps(before: Checked | None) -> dict[int, list[int]]:
    """#640: the earlier renders' declared steps (``_declared_steps``; none: nothing before)."""
    return {} if before is None else _declared_steps(before)


def _render_steps(rendered: Rendered) -> dict[int, list[int]]:
    """#194: the render's declared step indices, by the beat they sit at."""
    if not rendered.steps:
        return {}
    return {rendered.steps_beat: [s.index for s in rendered.steps]}


def _declared_steps(checked: Checked) -> dict[int, list[int]]:
    """#194: each character render's declared step indices, by the beat its steps sit at."""
    if checked.step_sets:
        return {s.first_beat: [step.index for step in s.steps] for s in checked.step_sets}
    if checked.steps:
        return {checked.steps_beat: [step.index for step in checked.steps]}
    return {}


def _steps_report(checked: Checked) -> dict[str, Any]:
    """``turn_report.render.steps``: the render's (#168); a sequential turn's summed over its
    primaries, each rejection naming its holder (#174)."""
    if len(checked.step_sets) <= 1:
        return render_steps.steps_report(len(checked.steps), checked.step_verdicts)
    found: dict[str, Any] = {"declared": 0, "verified": 0, "rejected": []}
    for step_set in checked.step_sets:
        one = render_steps.steps_report(len(step_set.steps), step_set.verdicts)
        found["declared"] += one["declared"]
        found["verified"] += one["verified"]
        found["rejected"] += [{**r, "holder": step_set.holder} for r in one["rejected"]]
    return found


def owners_of(checked: Checked) -> dict[int, int]:
    """Each character beat's owning ``act`` step (#168)."""
    return render_steps.beat_steps([b for b in checked.beats if not b.narrator])


async def _remember_observation(
    conn: AsyncConnection,
    step: render_steps.Step,
    seen: render_steps.Observed,
    position: Any,
    *,
    op: Operation,
    holder: str,
    settings: ProfileSettings,
    registry: Registry,
) -> bool:
    """A verified ``observe`` step's episodic memory (#168): the character's own (``holder``),
    at the step's position, sourced from the observed fact's event when there is one."""
    if step.proposition is None:  # pragma: no cover - a verified observe names one
        return False
    stored = await store.write_proposition(
        conn, str(op.story_id), step.proposition, registry, base_revision=op.base_revision
    )
    found = await records.write_observed(
        conn,
        op,
        holder=holder,
        proposition_id=stored,
        text=step.text,
        source_event_ids=[seen.event_id] if seen.event_id is not None else [],
        beat=position.beat,
        step=position.step,
        settings=settings,
    )
    return found is not None


def _episodic(
    checked: Checked,
    read: TurnRead,
    *,
    say: str | None,
    do: str | None,
    ids: Mapping[int, str],
) -> list[records.Beat]:
    """The episodic writer's beats (#135): the player's ``say`` and ``do``, and every
    observable beat, each with its occasion (``beat_occasion``); a ``latent`` that declared
    nothing normalizable is kept as an ``objective`` memory (``latent_unnormalized``)."""
    found: list[records.Beat] = []
    input_id = ids.get(1)
    mentions = checked.mentions.get(1, ())
    for kind, text in ((SAY, say), (DO, do)):
        if text and input_id is not None:
            event_type, participants = beat_occasion(text, mentions)
            found.append(
                records.Beat(
                    cast(records.BeatKind, kind),
                    text,
                    input_id,
                    beat=1,
                    character_id=read.actor.id,
                    provenance=RecordProvenance.PLAYER,
                    event_type=event_type,
                    participants=_participants(participants, read.actor.id),
                )
            )
    for beat in checked.beats:
        event_id = ids.get(beat.beat)
        if event_id is None:
            continue
        kind = beat.kind
        if kind == LATENT:
            if any(c.proposition is not None for c in beat.claims):
                continue
            kind = NARRATION  # an unnormalized latent: an objective memory
        if kind not in OBSERVABLE_KINDS:
            continue
        event_type, participants = beat_occasion(beat.text, checked.mentions.get(beat.beat, ()))
        found.append(
            records.Beat(
                cast(records.BeatKind, kind),
                beat.text,
                event_id,
                beat=beat.beat,
                character_id=None if kind == NARRATION else beat.character_id,
                provenance=RecordProvenance.DIRECTOR
                if kind == NARRATION
                else RecordProvenance.RENDER,
                event_type=event_type,
                participants=_participants(participants, beat.character_id),
            )
        )
    return found


def _participants(found: Sequence[str], actor: str | None) -> tuple[str, ...]:
    return tuple(p for p in found if p != actor)


__all__ = [
    "FOLLOW_UP_FAILED",
    "FOLLOW_UP_SKIPPED_BUDGET",
    "INTRODUCTION_DENIED",
    "OPEN_REFERENCE",
    "SCENE_CHANGED",
    "UNADDRESSED",
    "Checked",
    "Rendered",
    "StagedSource",
    "TurnRead",
    "compose_turn",
    "follow_up",
    "is_structured",
    "owed_references",
    "play",
    "read_turn",
    "regenerate",
    "resolve_structured_cast",
    "respond",
    "run_queued",
]
