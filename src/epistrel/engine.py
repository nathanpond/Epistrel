"""The in-process library: ``epistrel.Engine`` (docs/02 §9, surface 2).

Every REST handler is a thin wrapper that builds a ``RequestContext`` and calls one ``Engine``
method; the library needs no service credential (FR-AUTH-1). The Engine holds its settings and
the database it was bound to (the REST app binds it for the life of the server).
"""

from __future__ import annotations

import asyncio
import collections.abc
import contextlib
import dataclasses
import functools
import hashlib
import inspect
import logging
import os
import time
import types
import typing
from collections.abc import AsyncIterable, AsyncIterator, Awaitable, Callable, Mapping, Sequence
from datetime import date, datetime
from typing import Any, Literal, Protocol, overload

from pydantic import BaseModel, SecretStr, TypeAdapter, ValidationError
from sqlalchemy import func, select, true
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from epistrel.config import ProcessMode, Settings
from epistrel.core import backfill as core_backfill
from epistrel.core import (
    bundles,
    config_vocabulary,
    delivery,
    deployment,
    feedback,
    feedback_export,
    feedback_reporting,
    fork,
    idempotency,
    ingest,
    iso,
    mutation,
    offboarding,
    operation_view,
    ownership,
    places,
    principals,
    projections,
    ratings,
    stories,
    story_texts,
    summary_port,
    timeline,
    turn_gate,
    variants,
)
from epistrel.core import config_changes as config_log
from epistrel.core import control as control_ops
from epistrel.core import importing as story_importing
from epistrel.core import outbox as core_outbox
from epistrel.core import providers as core_providers
from epistrel.core import prune as core_prune
from epistrel.core import story_settings as settings_store
from epistrel.core.amendments import read as amendment_reads
from epistrel.core.backfill import conflicts as backfill_conflicts
from epistrel.core.bundles import import_job
from epistrel.core.canon.facts import Fact
from epistrel.core.catalog import characters as catalog_characters
from epistrel.core.catalog import companion as catalog_companion
from epistrel.core.catalog import kinds as catalog_kinds
from epistrel.core.catalog import listing as catalog_listing
from epistrel.core.catalog import personas as catalog_personas
from epistrel.core.catalog import promote as catalog_promote
from epistrel.core.catalog import scenario_models
from epistrel.core.catalog import scenarios as catalog_scenarios
from epistrel.core.catalog import search as catalog_search
from epistrel.core.catalog import service as catalog_service
from epistrel.core.catalog.report import ValidationResult
from epistrel.core.commit import lifecycle as commitment
from epistrel.core.commit import salience_shadow as salience_samples
from epistrel.core.concurrency import check_expected_revision
from epistrel.core.config_changes import read_section
from epistrel.core.context import SYSTEM_PRINCIPAL, RequestContext, requesting_principal
from epistrel.core.enums import (
    BeliefKind,
    EntryStatus,
    ExposureState,
    MemoryKind,
    OperationKind,
    RetrievalTier,
    StoryStatus,
    ThunkState,
)
from epistrel.core.epistemic import author as belief_author
from epistrel.core.epistemic import inspection, partitions
from epistrel.core.erasure import boundary as erasure_boundary
from epistrel.core.erasure import catalog_block
from epistrel.core.erasure import erase as erasure
from epistrel.core.erasure import guard as erasure_guard
from epistrel.core.erasure import ledger as erasure_ledger
from epistrel.core.errors import (
    EpistrelError,
    InvalidRequest,
    InvalidView,
    LedgerUnavailable,
    ModuleOff,
    PrincipalRequired,
    RewriteApplyFailed,
    StoryNotFound,
    SubjectNotFound,
    SubjectsNotAllowed,
    SubjectsRequired,
    ViewpointProtectedContent,
    ViewpointUnresolved,
    refuse_nul,
)
from epistrel.core.genesis import create as genesis
from epistrel.core.genesis.models import StoryFromScenario
from epistrel.core.history import DEFAULT_LIMIT as DEFAULT_HISTORY_LIMIT
from epistrel.core.history import VIEWS, History, read_as_recorded, read_history
from epistrel.core.idempotency import (
    DEPLOYMENT_SCOPE_ID,
    IdempotentCall,
    QueuedOriginal,
    Replayed,
    ResultCodec,
    StagedOriginal,
)
from epistrel.core.idempotency import Scope as KeyScope
from epistrel.core.ids import new_ulid
from epistrel.core.images import candidates as image_candidates
from epistrel.core.images import costs as image_costs
from epistrel.core.images import perceived as image_perceived
from epistrel.core.images import story_images, story_perceived
from epistrel.core.media import assets as media
from epistrel.core.media import sweep as media_sweep
from epistrel.core.media import uploads as media_uploads
from epistrel.core.media.poster import FfmpegTools, PosterExtractor
from epistrel.core.media.signing import Signer
from epistrel.core.media.store import BlobStore
from epistrel.core.media.stores import make_store
from epistrel.core.memory import consolidation as consolidation_core
from epistrel.core.memory import pins as memory_pins
from epistrel.core.memory.consolidation import ConsolidateRequest
from epistrel.core.policies.model import Policy, Scope, WithheldPolicy
from epistrel.core.ports import Ports
from epistrel.core.profiles import certification, effective, guarantees, impact
from epistrel.core.profiles import store as profiles
from epistrel.core.profiles import story as story_profile
from epistrel.core.profiles.fingerprint import RuntimeFacts
from epistrel.core.profiles.impact import ImpactPreviewRequest, ImpactReport, TwoStageResult
from epistrel.core.profiles.reservation import (
    MINIMUM_PURPOSES,
    SafetyFacts,
    outcome_calls,
    safety_minimum,
)
from epistrel.core.profiles.schema import Purposes
from epistrel.core.profiles.validate import ProfileValidation
from epistrel.core.projections import structured as structured_projections
from epistrel.core.propositions import registry as predicate_registry
from epistrel.core.purposes import store as purpose_store
from epistrel.core.ratings import change as rating_change
from epistrel.core.ratings import reactivation
from epistrel.core.ratings import suggest as rating_suggestion
from epistrel.core.retrieval import lexical_backend
from epistrel.core.retrieval import pipeline as retrieval_pipeline
from epistrel.core.settings_schema import (
    ConfigClass,
    ImageJobSettings,
    PlayerView,
    StorySettings,
)
from epistrel.core.states import api as state_api
from epistrel.core.states import external as external_states
from epistrel.core.states import proposals as state_proposals
from epistrel.core.tables import characters as characters_table
from epistrel.core.tables import events
from epistrel.core.tables import operations as operations_table
from epistrel.core.tables import stories as stories_table
from epistrel.core.tables.images import ImageJobKind
from epistrel.core.tables.media import MediaKind, MediaSource, MediaState
from epistrel.core.tables.ownership import EntityType
from epistrel.core.tables.story_images import ViewpointBasis
from epistrel.core.turn_gate import Concurrency, QueueItem
from epistrel.core.verify import shadow as verify_shadow
from epistrel.core.verify import yield_queries
from epistrel.core.viewpoint import (
    is_omniscient,
    require_omniscient,
    resolve_viewpoint,
    with_requested,
)
from epistrel.core.world_clock import scheduled as scheduled_events
from epistrel.core.world_clock import service as clock_service
from epistrel.observability import instrument
from epistrel.orchestrator import directives as author_directives
from epistrel.orchestrator import queue_drainer
from epistrel.orchestrator.budget import (
    DEFAULT_TURN_DEADLINE_S,
    GUARDRAIL_INPUT,
    GUARDRAIL_OUTPUT,
    TurnBudget,
    effective_max_calls,
)
from epistrel.orchestrator.commit import directed
from epistrel.orchestrator.embeddings.adapter import EMBEDDING as EMBEDDING_PORT
from epistrel.orchestrator.embeddings.adapter import EmbeddingProbe
from epistrel.orchestrator.embeddings.service import EmbeddingUnreachable
from epistrel.orchestrator.images import attempts as image_attempts
from epistrel.orchestrator.images import jobs as image_jobs
from epistrel.orchestrator.images import output_check, prompt_builder
from epistrel.orchestrator.images import registry as image_registry
from epistrel.orchestrator.images import safety_checks as image_safety
from epistrel.orchestrator.images.params import ImageGenerationParams
from epistrel.orchestrator.images.port import MAX_REFERENCE_IMAGES
from epistrel.orchestrator.images.references import MediaReferences
from epistrel.orchestrator.images.targets import catalog as catalog_images
from epistrel.orchestrator.images.targets import story as story_image_target
from epistrel.orchestrator.images.targets import subject as subject_images
from epistrel.orchestrator.jobs import queue as job_queue
from epistrel.orchestrator.jobs import settlement as settlement_job
from epistrel.orchestrator.jobs.handlers import backfill as backfill_job
from epistrel.orchestrator.jobs.handlers import certification_run
from epistrel.orchestrator.jobs.handlers import consolidation as consolidation_job
from epistrel.orchestrator.jobs.handlers import erasure_reconcile as erasure_reconcile_job
from epistrel.orchestrator.jobs.handlers import importance as importance_job
from epistrel.orchestrator.jobs.handlers import lite_summary as lite_summary_job
from epistrel.orchestrator.jobs.handlers import media_sweep as media_sweep_job
from epistrel.orchestrator.jobs.handlers import memory_partitions as memory_partitions_job
from epistrel.orchestrator.jobs.handlers import offboarding as offboarding_job
from epistrel.orchestrator.jobs.handlers import outbox as outbox_job
from epistrel.orchestrator.jobs.handlers import prune_policy as prune_policy_job
from epistrel.orchestrator.jobs.handlers import rating_check as rating_check_job
from epistrel.orchestrator.jobs.handlers import reembed as reembed_job
from epistrel.orchestrator.jobs.handlers import story_export as story_export_job
from epistrel.orchestrator.jobs.handlers import story_import as story_import_job
from epistrel.orchestrator.jobs.handlers import turn_queue as turn_queue_job
from epistrel.orchestrator.jobs.handlers.rebuild import (
    REBUILD_KIND,
    RebuildPayload,
    RebuildQueued,
)
from epistrel.orchestrator.jobs.handlers.rebuild import coalesce_key as rebuild_coalesce_key
from epistrel.orchestrator.jobs.handlers.reembed import ReembedRetry
from epistrel.orchestrator.jobs.worker import (
    DRAIN_S,
    Worker,
    WorkerConfig,
    register_recovery_hook,
    unregister_recovery_hook,
)
from epistrel.orchestrator.lite import pipeline as lite
from epistrel.orchestrator.lite.schemas import (
    CorrectRequest,
    RegenerateRequest,
    RegenerateResult,
    RespondRequest,
    RespondResult,
)
from epistrel.orchestrator.models import ModelAccessLayer, ModelError, ModelParams
from epistrel.orchestrator.models import config as model_config
from epistrel.orchestrator.models import consumer as consumer_purposes
from epistrel.orchestrator.models import facts as model_facts
from epistrel.orchestrator.models import held as held_models
from epistrel.orchestrator.models import metrics as model_metrics
from epistrel.orchestrator.models import registry as model_registry
from epistrel.orchestrator.models.held import HeldCalls
from epistrel.orchestrator.models.warmup import StrictWarmup
from epistrel.orchestrator.policies import admin as policy_admin
from epistrel.orchestrator.policies import input_gate, output_gate
from epistrel.orchestrator.policies import store as policy_store
from epistrel.orchestrator.policies.age import CastMember
from epistrel.orchestrator.policies.catalog_check import CatalogPolicyCheck
from epistrel.orchestrator.policies.input_gate import EntryPoint, GateText, InputPass
from epistrel.orchestrator.policies.schemas import (
    PolicyFields,
    PolicyReplacement,
    StoryPolicyItem,
)
from epistrel.orchestrator.providers import bindings as provider_binding
from epistrel.orchestrator.providers import in_process as provider_in_process
from epistrel.orchestrator.providers import registry as provider_registry
from epistrel.orchestrator.providers.manifest import ProviderRegistration, ProviderSpec
from epistrel.orchestrator.purposes import call as purpose_call
from epistrel.orchestrator.purposes import story as purpose_story
from epistrel.orchestrator.ratings import suggest as rating_suggestion_driver
from epistrel.orchestrator.rewrite import api as rewrite_api
from epistrel.orchestrator.rewrite import apply as rewrite_apply
from epistrel.orchestrator.rewrite import session as rewrite_session
from epistrel.orchestrator.rewrite import support_check  # registers its membership hook
from epistrel.orchestrator.structured import pipeline as structured_turn
from epistrel.orchestrator.structured import staged as staged_turns
from epistrel.orchestrator.verify import extraction as extraction_job
from epistrel.testing import crash

logger = logging.getLogger(__name__)


def _changed_status(created: int = 200) -> Callable[[Any], int]:
    """200 (or ``created``) for a write that changed something; 204 for one that did not."""
    return lambda write: created if write.changed else 204


_CONFIG = "config_revision"
CODECS: dict[str, ResultCodec[Any]] = {
    "rebuild_projections": ResultCodec.of(
        projections.RebuildResult | RebuildQueued,
        status=lambda result: 202 if isinstance(result, RebuildQueued) else 200,
    ),
    "consolidate_story": ResultCodec.of(consolidation_job.ConsolidationQueued, status=202),
    # The mutation primitives and the low-level fact calls (#145): story-scoped control writes.
    "quarantine_memory": ResultCodec.of(mutation.MemoryWrite),
    "unquarantine_memory": ResultCodec.of(mutation.MemoryWrite),
    # Author pins (#147): story-scoped control writes.
    "pin_memory": ResultCodec.of(mutation.MemoryWrite),
    "unpin_memory": ResultCodec.of(mutation.MemoryWrite),
    "sanitize_memory": ResultCodec.of(mutation.MemoryWrite),
    "commit_fact": ResultCodec.of(mutation.FactWrite, status=201),
    "supersede_fact": ResultCodec.of(mutation.FactWrite, status=201),
    "lock_fact": ResultCodec.of(mutation.FactWrite),
    "unlock_fact": ResultCodec.of(mutation.FactWrite),
    # Author beliefs (#160): a story-scoped control write.
    "write_belief": ResultCodec.of(belief_author.BeliefWrite, status=201),
    # A blank story or one from a scenario (201); a scenario creation #109's two stages held
    # back (200, nothing written).
    "create_story": ResultCodec.of(
        stories.CreatedStory | genesis.CreationHeld,
        status=lambda result: 201 if isinstance(result, stories.CreatedStory) else 200,
    ),
    "respond": ResultCodec.of(RespondResult),
    "ingest": ResultCodec.of(
        ingest.IngestResult,
        status=lambda result: 201 if result.created else 200,
        mark=lambda result: dataclasses.replace(result, key_replayed=True),
    ),
    "set_pinned_memories": ResultCodec.of(story_texts.PinnedMemories),
    "set_custom_instructions": ResultCodec.of(story_texts.CustomInstructions),
    "update_story_settings": ResultCodec.of(
        settings_store.StorySettingsWrite, revision_field=_CONFIG
    ),
    # A story's rating (#118): relaxing applies (200); tightening starts its check (202).
    "set_content_rating": ResultCodec.of(
        rating_change.RatingChange,
        status=lambda result: 202 if isinstance(result, rating_change.RatingCheckStarted) else 200,
        revision_field=_CONFIG,
    ),
    "truncate": ResultCodec.of(timeline.Truncation),
    # The edits that make turns active again (#120): 202 when their turns are checked first.
    "untruncate": ResultCodec.of(
        timeline.Untruncation | rating_change.RatingCheckStarted,
        status=lambda result: 202 if isinstance(result, rating_change.RatingCheckStarted) else 200,
    ),
    "swap": ResultCodec.of(
        timeline.Swapped | rating_change.RatingCheckStarted,
        status=lambda result: 202 if isinstance(result, rating_change.RatingCheckStarted) else 200,
    ),
    "fork": ResultCodec.of(
        fork.Forked | rating_change.RatingCheckStarted,
        status=lambda result: 202 if isinstance(result, rating_change.RatingCheckStarted) else 201,
    ),
    # #241: a directed regeneration held on a ``directed_resolution`` session answers 202.
    "regenerate": ResultCodec.of(
        RegenerateResult | directed.DirectedPending,
        status=lambda found: 202 if isinstance(found, directed.DirectedPending) else 200,
    ),
    # #598 (FR-RESP-14): the latest turn replaced with new input.
    "correct": ResultCodec.of(RegenerateResult),
    "archive_story": ResultCodec.of(stories.StatusChange),
    # A predicate proposal's decision (#131): approving is a configuration change.
    "approve_predicate": ResultCodec.of(predicate_registry.Decision, revision_field=_CONFIG),
    "reject_predicate": ResultCodec.of(predicate_registry.Decision, revision_field=_CONFIG),
    "unarchive_story": ResultCodec.of(stories.StatusChange),
    "delete_story": ResultCodec.of(stories.DeletedStory, status=204),
    # A story's characters (#114): one added to a running story (story-scoped, like the edits),
    # and a promotion, which only reads the story (deployment-scoped, like a catalog create).
    "add_story_character": ResultCodec.of(stories.StoryCharacterAdded, status=201),
    "promote_character": ResultCodec.of(catalog_promote.Promotion, status=201),
    # #163: an author's weight change and modeling directive (story-scoped control operations).
    "set_character_weight": ResultCodec.of(stories.CharacterWeighted),
    # #176: a character's participation role (a story configuration write).
    "set_participation": ResultCodec.of(stories.ParticipationSet, revision_field=_CONFIG),
    # #831: a character benched and reactivated (story-scoped inter-turn slot operations).
    "bench_character": ResultCodec.of(stories.BenchChanged),
    "reactivate_character": ResultCodec.of(stories.BenchChanged),
    # #832: a benched character's mode switched (an inter-turn slot operation).
    "set_bench_mode": ResultCodec.of(stories.BenchChanged),
    # #943: a place added and a character placed (story-scoped inter-turn slot operations).
    "create_place": ResultCodec.of(places.PlaceCreated, status=201),
    "set_placement": ResultCodec.of(places.PlacementSet),
    # #193: the world clock moved forward between turns, and its settings changed.
    "advance_clock": ResultCodec.of(clock_service.ClockMoved),
    "update_clock": ResultCodec.of(clock_service.ClockSettingsWrite, revision_field=_CONFIG),
    # #196: a scheduled event created, rescheduled or cancelled between turns.
    "create_scheduled_event": ResultCodec.of(scheduled_events.ScheduledEventWritten, status=201),
    # #261: a story image uploaded at a position (201) and deleted (204).
    "upload_story_image": ResultCodec.of(story_images.StoryImagePlaced, status=201),
    # #263: the same route's JSON body, a generation request (202, story-scoped).
    "request_story_image": ResultCodec.of(story_image_target.StoryImageQueued, status=202),
    "delete_story_image": ResultCodec.of(story_images.StoryImageDeletion, status=204),
    "reschedule_scheduled_event": ResultCodec.of(scheduled_events.ScheduledEventWritten),
    "cancel_scheduled_event": ResultCodec.of(scheduled_events.ScheduledEventWritten),
    # #186: a State set and a State declared between turns, and a definition changed.
    "set_state": ResultCodec.of(state_api.StateWritten),
    "define_state": ResultCodec.of(state_api.StateDeclared, status=201),
    "update_state_definition": ResultCodec.of(
        state_api.StateDefinitionWrite, revision_field=_CONFIG
    ),
    # #192: an analysis requested, and a proposal approved or dismissed.
    "analyze_state_proposals": ResultCodec.of(state_proposals.AnalysisQueued, status=202),
    # Backfill (#228): story-scoped.
    "start_backfill": ResultCodec.of(
        core_backfill.GapFill, status=lambda found: 202 if found.backfill is not None else 200
    ),
    "cancel_backfill": ResultCodec.of(core_backfill.BackfillCancelled),
    "prune_story": ResultCodec.of(core_prune.PruneOutcome),
    "export_story": ResultCodec.of(bundles.ExportStarted, status=202),
    # #250: 202 with the import's job; #251: 200 ``{applied: false, impact}`` when it warns.
    "import_story": ResultCodec.of(
        import_job.ImportStarted | import_job.ImportImpact,
        status=lambda found: 202 if isinstance(found, import_job.ImportStarted) else 200,
        revision_field=_CONFIG,
    ),
    "resolve_backfill_conflict": ResultCodec.of(backfill_conflicts.Resolved),
    # Rewrite sessions (#223): story-scoped side-channel writes; the revision never moves.
    "open_rewrite": ResultCodec.of(rewrite_api.RewriteWrite, status=201),
    "answer_rewrite": ResultCodec.of(rewrite_api.RewriteWrite),
    "cancel_rewrite": ResultCodec.of(rewrite_api.RewriteWrite),
    "apply_rewrite": ResultCodec.of(rewrite_api.RewriteWrite),
    "merge_entities": ResultCodec.of(rewrite_api.RewriteWrite, status=201),
    # Undo and redo (#238): checked rewrite sessions of their kind.
    "undo_amendment": ResultCodec.of(rewrite_api.RewriteWrite, status=201),
    "redo_amendment": ResultCodec.of(rewrite_api.RewriteWrite, status=201),
    # Directives (#226): story-scoped; one routed to a rewrite answers 202.
    "apply_directive": ResultCodec.of(
        author_directives.DirectiveResult,
        status=lambda found: 202 if found.disposition == "routed_to_rewrite" else 200,
    ),
    # Certification runs and imported records (#233): deployment-scoped.
    "request_certification_run_profile": ResultCodec.of(
        certification_run.CertificationRunAnswer,
        status=lambda found: 202 if found.run_id is not None else 200,
        revision_field=_CONFIG,
    ),
    "request_certification_run_story": ResultCodec.of(
        certification_run.CertificationRunAnswer,
        status=lambda found: 202 if found.run_id is not None else 200,
        revision_field=_CONFIG,
    ),
    "import_certification": ResultCodec.of(
        certification.CertificationImported, revision_field=_CONFIG
    ),
    "record_image_check_certification": ResultCodec.of(
        certification.ImageCheckRecorded,
        status=lambda found: 201 if found.stored else 200,
        revision_field=_CONFIG,
    ),
    "invalidate_image_check_certification": ResultCodec.of(
        certification.ImageCheckInvalidated, revision_field=_CONFIG
    ),
    "invalidate_certification": ResultCodec.of(
        certification.CertificationInvalidated, revision_field=_CONFIG
    ),
    "approve_state_proposal": ResultCodec.of(state_proposals.ProposalApproved, status=201),
    "dismiss_state_proposal": ResultCodec.of(state_proposals.ProposalDismissed),
    # #218: the explicit reconciliation actions (settle-now, a compensating effect).
    "settle_now": ResultCodec.of(settlement_job.SettledNow),
    "compensate": ResultCodec.of(settlement_job.Compensated, status=201),
    "resolve_listing": ResultCodec.of(settlement_job.Resolved),
    "model_entity": ResultCodec.of(stories.CharacterWeighted, status=201),
    "create_content_rating": ResultCodec.of(
        ratings.RatingWrite, status=201, revision_field=_CONFIG
    ),
    "update_content_rating": ResultCodec.of(ratings.RatingWrite, revision_field=_CONFIG),
    "retire_content_rating": ResultCodec.of(
        ratings.RatingWrite, status=_changed_status(), revision_field=_CONFIG
    ),
    "update_deployment_settings": ResultCodec.of(
        deployment.DeploymentState, revision_field=_CONFIG
    ),
    "policies_create": ResultCodec.of(policy_admin.PolicyWrite, status=201, revision_field=_CONFIG),
    "policies_update": ResultCodec.of(policy_admin.PolicyWrite, revision_field=_CONFIG),
    "policies_retire": ResultCodec.of(
        policy_admin.PolicyWrite, status=_changed_status(), revision_field=_CONFIG
    ),
    "policies_set_story": ResultCodec.of(policy_admin.StoryPoliciesWrite, revision_field=_CONFIG),
    "replace_model_config": ResultCodec.of(model_config.ConfigWrite, revision_field=_CONFIG),
    "remove_model_override": ResultCodec.of(
        model_config.ConfigWrite, status=_changed_status(), revision_field=_CONFIG
    ),
    "set_model_api_key": ResultCodec.of(
        model_config.ConfigWrite, status=204, revision_field=_CONFIG
    ),
    "remove_model_api_key": ResultCodec.of(
        model_config.ConfigWrite, status=204, revision_field=_CONFIG
    ),
    "retry_reembed": ResultCodec.of(ReembedRetry, revision_field=_CONFIG),
    # External-data providers (#204): deployment-scoped registrations, and a story's binding.
    "register_external_provider": ResultCodec.of(
        provider_registry.ProviderWrite, status=201, revision_field=_CONFIG
    ),
    "replace_external_provider": ResultCodec.of(
        provider_registry.ProviderWrite, revision_field=_CONFIG
    ),
    "delete_external_provider": ResultCodec.of(
        provider_registry.ProviderWrite, status=204, revision_field=_CONFIG
    ),
    # Consumer purposes (#824): deployment-scoped registrations, each write a new revision.
    "register_purpose": ResultCodec.of(
        purpose_store.PurposeWrite, status=201, revision_field=_CONFIG
    ),
    "replace_purpose": ResultCodec.of(purpose_store.PurposeWrite, revision_field=_CONFIG),
    "archive_purpose": ResultCodec.of(purpose_store.PurposeWrite, revision_field=_CONFIG),
    # A consumer purpose's call (#825): deployment-scoped, keyed per purpose
    # (``purpose_call:<name>``); a refusal is never stored.
    "call_purpose": ResultCodec.of(purpose_call.PurposeResult, revision_field=_CONFIG),
    # #826: a story-bound call, keyed per story and purpose (``story_purpose_call:<name>``).
    "call_story_purpose": ResultCodec.of(purpose_call.PurposeResult),
    "bind_provider": ResultCodec.of(provider_binding.BindingWrite),
    # Gate tightening (#155): deployment-scoped writes of a shape's threshold.
    "set_verify_gate": ResultCodec.of(yield_queries.GateWrite, revision_field=_CONFIG),
    "promote_verify_gate": ResultCodec.of(yield_queries.GateWrite, revision_field=_CONFIG),
    "remove_verify_gate": ResultCodec.of(yield_queries.GateWrite, revision_field=_CONFIG),
    "create_character_draft": ResultCodec.of(
        catalog_characters.DraftWrite, status=201, revision_field=_CONFIG
    ),
    "save_character_draft": ResultCodec.of(catalog_characters.DraftWrite, revision_field=_CONFIG),
    # A character's publish makes a companion version with it (#116), nested in its result.
    "publish_character": ResultCodec.of(
        catalog_characters.CharacterPublished, status=201, revision_field=_CONFIG
    ),
    "archive_character": ResultCodec.of(catalog_characters.StatusChange, revision_field=_CONFIG),
    "unarchive_character": ResultCodec.of(catalog_characters.StatusChange, revision_field=_CONFIG),
    "delete_character": ResultCodec.of(
        catalog_characters.DeletedCharacter, status=204, revision_field=_CONFIG
    ),
    "create_scenario_draft": ResultCodec.of(
        catalog_scenarios.ScenarioDraftWrite, status=201, revision_field=_CONFIG
    ),
    "save_scenario_draft": ResultCodec.of(
        catalog_scenarios.ScenarioDraftWrite, revision_field=_CONFIG
    ),
    "publish_scenario": ResultCodec.of(
        catalog_scenarios.Published, status=201, revision_field=_CONFIG
    ),
    "archive_scenario": ResultCodec.of(
        catalog_scenarios.ScenarioStatusChange, revision_field=_CONFIG
    ),
    "unarchive_scenario": ResultCodec.of(
        catalog_scenarios.ScenarioStatusChange, revision_field=_CONFIG
    ),
    "delete_scenario": ResultCodec.of(
        catalog_scenarios.DeletedScenario, status=204, revision_field=_CONFIG
    ),
    "upload_media": ResultCodec.of(media.MediaWrite, status=201, revision_field=_CONFIG),
    "delete_media": ResultCodec.of(media.MediaRetirement, status=204, revision_field=_CONFIG),
    # Resumable uploads (#107). A part PUT (``put_upload_part``) keeps no result: sending a part
    # again replaces it, so the request is idempotent by itself.
    "open_upload": ResultCodec.of(media_uploads.UploadOpened, status=201, revision_field=_CONFIG),
    "complete_upload": ResultCodec.of(media.MediaWrite, status=201, revision_field=_CONFIG),
    "abort_upload": ResultCodec.of(media_uploads.UploadAborted, status=204, revision_field=_CONFIG),
    # Personas (#114): deployment-scoped like the catalog's writes.
    "create_persona": ResultCodec.of(
        catalog_personas.PersonaWrite, status=201, revision_field=_CONFIG
    ),
    "update_persona": ResultCodec.of(catalog_personas.PersonaWrite, revision_field=_CONFIG),
    "delete_persona": ResultCodec.of(
        catalog_personas.DeletedPersona, status=204, revision_field=_CONFIG
    ),
    # Principal offboarding (#117): stored only once enqueued (202); a dry run or a plan held by
    # its warnings releases its key.
    "offboard_principal": ResultCodec.of(
        offboarding.OffboardingPlan | offboarding.OffboardingQueued,
        status=lambda result: 202 if offboarding.stored(result) else 200,
        revision_field=_CONFIG,
    ),
    # Erasure (#124): deployment-scoped (its key and its ``config_revision``), whichever scope
    # it erases in; a dry run is never stored.
    "erase": ResultCodec.of(erasure.ErasureResult, revision_field=_CONFIG),
    # Feedback export (#126): deployment-scoped; a retry returns the stored answer, no file.
    "export_feedback": ResultCodec.of(
        feedback_export.FeedbackExportWritten, status=201, revision_field=_CONFIG
    ),
    # Engine profiles (#106): deployment-scoped like the catalog's writes.
    "create_profile": ResultCodec.of(profiles.ProfileWrite, status=201, revision_field=_CONFIG),
    # Two-stage (#109): stored only once applied; a report alone releases its key.
    "update_profile": ResultCodec.of(TwoStageResult[profiles.ProfileWrite], revision_field=_CONFIG),
    "upgrade_pinned_stories": ResultCodec.of(
        TwoStageResult[profiles.ProfileWrite], revision_field=_CONFIG
    ),
    "copy_profile": ResultCodec.of(profiles.ProfileWrite, status=201, revision_field=_CONFIG),
    "delete_profile": ResultCodec.of(profiles.DeletedProfile, revision_field=_CONFIG),
    # A story's profile and overrides (#113): story-scoped configuration writes, two-stage.
    "assign_engine_profile": ResultCodec.of(
        TwoStageResult[effective.EffectiveConfig],
        revision_field=_CONFIG,
        status=lambda found: 202 if found.backfill is not None else 200,
    ),
    "set_profile_overrides": ResultCodec.of(
        TwoStageResult[effective.EffectiveConfig],
        revision_field=_CONFIG,
        status=lambda found: 202 if found.backfill is not None else 200,
    ),
}
"""How each mutating method's result is stored under its ``Idempotency-Key`` and replayed: the
result type, the REST status it answers with, and the revision a reference carries."""


def _ownership_codecs() -> dict[str, ResultCodec[Any]]:
    """The ownership writes' codecs, one per method and owned type (#104): the key is the
    route's ``operation_id`` (``transfer_owner_story``). A story's writes carry its
    ``timeline_revision``; every other type's the deployment's ``config_revision``."""
    codecs: dict[str, ResultCodec[Any]] = {}
    for entity_type in EntityType:
        revision = "timeline_revision" if entity_type is EntityType.STORY else _CONFIG
        suffix = entity_type.value
        codecs[f"transfer_owner_{suffix}"] = ResultCodec.of(
            ownership.OwnerTransfer, revision_field=revision
        )
        codecs[f"add_relation_{suffix}"] = ResultCodec.of(
            ownership.RelationWrite,
            status=lambda write: 201 if write.created else 200,
            revision_field=revision,
        )
        codecs[f"remove_relation_{suffix}"] = ResultCodec.of(
            ownership.RelationRemoved, status=204, revision_field=revision
        )
    return codecs


CODECS.update(_ownership_codecs())
# A catalog entry's image candidates (#260): one method, one codec per kind (the key is the route's
# ``operation_id``, ``request_catalog_images_character``), deployment-scoped.
CODECS.update(
    {
        f"request_catalog_images_{kind}": ResultCodec.of(
            catalog_images.CatalogImagesQueued, status=202, revision_field=_CONFIG
        )
        for kind in catalog_images.ENTRY_KINDS
    }
)
# A subject's images (#830; FR-IMG-14), deployment-scoped.
CODECS["request_subject_images"] = ResultCodec.of(
    subject_images.SubjectImagesQueued, status=202, revision_field=_CONFIG
)
# A catalog entry's listing status (#110): one method, one codec per catalog kind (the key is the
# route's ``operation_id``, ``set_listing_status_character``), deployment-scoped.
CODECS.update(
    {
        f"set_listing_status_{kind.value}": ResultCodec.of(
            catalog_listing.ListingStatusChange, revision_field=_CONFIG
        )
        for kind in catalog_kinds.SERVICES
    }
)

IDEMPOTENCY_WAIT_S = DEFAULT_TURN_DEADLINE_S + idempotency.WAIT_SLACK_S
"""How long a duplicate waits for its original (the turn deadline + 5 s), then 503."""


OffboardingResult = offboarding.OffboardingPlan | offboarding.OffboardingQueued
"""What an offboarding request answers: the plan (nothing written) or the enqueued job (#117)."""


@dataclasses.dataclass(frozen=True, slots=True)
class EffectiveBudget:
    """A story's effective turn budget (#69; ``GET /stories/{id}/settings``)."""

    max_model_calls_per_turn: int
    source: str
    turn_deadline: float
    reserved: dict[str, int]
    minimum_required: int


def _with_checks(
    story: stories.StoryView, checks: dict[str, Any] | None, *, omniscient: bool
) -> stories.StoryView:
    """#239: the open support-check questions on a story read (a character viewpoint, or none,
    sees only the count)."""
    if checks is None:
        return story
    shown = checks if omniscient else {"count": checks["count"]}
    return dataclasses.replace(story, amendment_checks_pending=shown)


def _body(model: Any) -> Any:
    """A validated request body as hashed: its JSON dump with defaults filled."""
    return model.model_dump(mode="json")


_builder_subjects = story_image_target.builder_subjects
_asset_subject_ids = story_image_target.asset_subject_ids


_POLICY_ITEMS: TypeAdapter[list[StoryPolicyItem]] = TypeAdapter(list[StoryPolicyItem])
_SETTING_FILTERS: dict[config_log.ConfigScope, TypeAdapter[list[str]]] = {
    config_log.ConfigScope.DEPLOYMENT: TypeAdapter(list[config_vocabulary.DeploymentSettingFilter]),
    config_log.ConfigScope.STORY: TypeAdapter(list[config_vocabulary.StorySettingFilter]),
}
"""The ``setting`` vocabulary per scope (#279), the one REST checks the query against (#435)."""


def _policy_items(raw: Any) -> list[StoryPolicyItem]:
    """A settings patch's ``policies`` list (422 ``validation_error`` at its field)."""
    try:
        return _POLICY_ITEMS.validate_python(raw)
    except ValidationError as exc:
        raise InvalidRequest.from_errors(exc.errors(), prefix=("body", "policies")) from None


LIBRARY_ONLY_ATTRIBUTE = "__epistrel_library_only__"


NUL_CHECKED_ATTRIBUTE = "__epistrel_nul_checked__"


def refuses_nul[F: Callable[..., Any]](*own: str) -> Callable[[F], F]:
    """Mark an ``Engine`` read whose arguments are refused when they hold a NUL character
    (#278): PostgreSQL cannot compare text holding one, so a read passing it to SQL failed with a
    database error. ``guard_nul_methods`` wraps every marked read; ``own`` names the arguments
    the read checks itself, under its own fields. Every operation a ``GET`` route serves carries
    it (``tests/test_nul_text.py``)."""

    def mark(method: F) -> F:
        setattr(method, NUL_CHECKED_ATTRIBUTE, own)
        return method

    return mark


def nul_checked_methods(engine_class: type[Engine] | None = None) -> dict[str, tuple[str, ...]]:
    """``{method: own}`` for every ``refuses_nul`` coroutine method of ``engine_class``."""
    cls = engine_class or Engine
    marked: dict[str, tuple[str, ...]] = {}
    for name in dir(cls):
        own = getattr(inspect.getattr_static(cls, name), NUL_CHECKED_ATTRIBUTE, None)
        if isinstance(own, tuple):
            marked[name] = own
    return marked


def library_only[F: Callable[..., Any]](reason: str) -> Callable[[F], F]:
    """Mark an ``Engine`` coroutine method that has no REST route of its own, and say why.

    Every other public coroutine method of ``Engine`` is an *operation*: the REST route that
    serves it carries ``operation_id`` = the method's name (``<name>_<suffix>`` when several
    routes serve it), and C-03's parity test runs it over both surfaces (FR-API-3; #73)."""

    def mark(method: F) -> F:
        setattr(method, LIBRARY_ONLY_ATTRIBUTE, reason)
        return method

    return mark


SHARED_ROUTES: Mapping[str, str] = {
    "request_story_image": "upload_story_image",
    "list_image_check_certifications": "list_certifications",
}
"""Engine operations a route of another operation serves, told apart by the body (#263: ``POST
/stories/{id}/images`` takes a JSON generation request or a multipart upload) or the query
(#270: ``GET /certifications?subject=image_check``): operation → the route's ``operation_id``."""


def operations(engine_class: type[Engine] | None = None) -> list[str]:
    """The public operations of ``engine_class`` (``Engine``): every public coroutine method not
    marked ``library_only``, sorted by name."""
    cls = engine_class or Engine
    found: list[str] = []
    for name in dir(cls):
        if name.startswith("_"):
            continue
        method = inspect.getattr_static(cls, name)
        if isinstance(method, staticmethod | classmethod):
            continue
        if inspect.iscoroutinefunction(method) and not hasattr(method, LIBRARY_ONLY_ATTRIBUTE):
            found.append(name)
    return sorted(found)


def library_only_methods(engine_class: type[Engine] | None = None) -> dict[str, str]:
    """``{method: reason}`` for every ``library_only`` coroutine method of ``engine_class``."""
    cls = engine_class or Engine
    marked: dict[str, str] = {}
    for name in dir(cls):
        reason = getattr(inspect.getattr_static(cls, name), LIBRARY_ONLY_ATTRIBUTE, None)
        if isinstance(reason, str):
            marked[name] = reason
    return marked


class _Metered(Protocol):
    @property
    def model_calls(self) -> tuple[dict[str, Any], ...]: ...

    @property
    def elapsed_ms(self) -> int: ...


async def _metered[R: _Metered](ctx: RequestContext, run: Callable[[], Awaitable[R]]) -> R:
    """``run``'s result with the model calls made inside it and the time since the request
    arrived (``ctx.received_at``, else now): ingest and the story-text edits report what their
    input gate spent, as a turn does (#69's hand-off; #73)."""
    started = ctx.received_at if ctx.received_at is not None else time.monotonic()
    with model_metrics.recording() as log:
        value = await run()
    return dataclasses.replace(
        value,  # type: ignore[type-var]
        model_calls=tuple(call.model_dump(mode="json") for call in log.calls),
        elapsed_ms=round((time.monotonic() - started) * 1000),
    )


TURN_QUEUE_HOOK = "turn_queue"
"""The worker recovery hook that drains the turn queues a stopped process left (#63, #71)."""
RATING_CHECK_HOOK = "rating_check"
"""The worker recovery hook that ends every rating check whose job ended without ending it
(``change.reconcile``, #118), resuming its story."""


async def _end_rating_checks(conn: AsyncConnection) -> None:
    await rating_change.reconcile(conn, true())


IMAGE_ATTEMPTS_HOOK = "image_attempts"
"""The worker recovery hook that classifies every fenced image attempt left in ``sending``
(#268, ``orchestrator.images.attempts.recover_attempts``): one no idempotent re-send can recover
is an ambiguous send, held to its horizon and presumed there."""


async def _recover_image_attempts(conn: AsyncConnection) -> None:
    await image_attempts.recover_attempts(conn)


CERTIFICATIONS_HOOK = "certifications"
"""The worker recovery hook that imports the committed certification records
(``core.profiles.certification.SEEDS_DIR``, #233): idempotent, so a deployment on the reference
model reports ``certified`` for the shipped presets. A malformed record is skipped and logged;
it never stops the start."""


async def _load_certifications(conn: AsyncConnection) -> None:
    await certification.load_committed(conn)
    # #270: the committed image-checker records (``seeds/certifications/image-check/``).
    await certification.load_committed_image_checks(conn)


LITE_NO_RECONCILIATION = "lite_no_reconciliation"
"""#699: the warning on a Lite directed regeneration that named ``resolution_mode`` or
``preview`` (Lite has no reconciliation to run them)."""


class Engine:
    """The async entry point to Epistrel.

    Every mutating method is idempotent (FR-CONC-6, #61): it runs under the context's
    ``Idempotency-Key`` (a ULID is generated when there is none). A retry with the same key and
    request returns the stored result with ``replayed=True`` within the result window, and
    raises ``idempotency.ReferenceReplay`` after it, never re-executing; the same key with a
    different request is 409 ``idempotency_conflict``; a retry while the original runs waits
    for it. Story calls are keyed per story, creation, deletion and admin calls per deployment.
    """

    def __init__(
        self,
        settings: Settings,
        db: AsyncEngine | None = None,
        models: ModelAccessLayer | None = None,
        ports: Ports | None = None,
    ) -> None:
        self.settings = settings
        self._db = db
        # Every model call goes through this one layer (FR-MODEL-1); the adapter is chosen by
        # EPISTREL_MODEL_ADAPTER. Tests reach the stub through ``engine.models.stub``.
        self.models = models or ModelAccessLayer.from_settings(settings)
        self.models.bind(db)
        # The strict-schema warm-up (#941, ADR-212): the app's start-up starts it, and every
        # model-configuration write asks it for another pass.
        self.warmup = StrictWarmup(
            self.models, enabled=settings.model_warmup and settings.model_adapter == "openai"
        )
        # The embedding jobs and the embedding-model change listener embed through this layer
        # (#138; the last Engine constructed in a process binds them, like the jobs below).
        reembed_job.bind(self.models.embeddings)
        # What Core asks of the Orchestrator (#103): the input gate, policy evaluation, model
        # calls and background jobs. The policy evaluation is the Orchestrator's (#111: the
        # catalog validation's input policies); the other no-op defaults stand until a story
        # wires a real one.
        self.ports = ports or Ports(
            policy_evaluator=CatalogPolicyCheck(self.models),
            # An erasure regenerates the summary it redacted through #72's compression (#124).
            summary_compressor=lite_summary_job.ErasureCompressor(self.models),
        )
        # Queued turns (FR-CONC-5, #63) are drained in this process: kicked when queued here, and
        # by the worker's ``turn_queue`` recovery hook and ``turn_queue_drain`` task (#71).
        self._recovery: asyncio.Task[None] | None = None
        self.worker: Worker | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self.drainer = queue_drainer.QueueDrainer(
            lambda: self.db,
            {turn_gate.RESPOND: self._drain_respond, turn_gate.INGEST: self._drain_ingest},
        )
        # Media bytes (#105, #107): the blob store EPISTREL_MEDIA_STORE names (local under
        # EPISTREL_MEDIA_ROOT, or S3; prepared at start-up by ``prepare_media``), the signer of
        # content URLs and of the moderation hook's requests, and the ffmpeg seam that takes a
        # video's poster from its first frame and probes videos (tests replace it).
        # This process's in-process provider callables (#204;
        # ``register_in_process_provider``).
        self.in_process_providers = provider_in_process.InProcessRegistry()
        self.media: BlobStore = make_store(settings)
        self.signer = Signer(settings.config_key)
        # Reference images reach a hosted image provider as signed URLs or data URLs (#255).
        self.models.images.references = MediaReferences(lambda: self.db, self.media, self.signer)
        self.posters: PosterExtractor = FfmpegTools(settings.ffmpeg_path)
        # Image jobs' long-polling reads wait here (#256): one LISTEN connection per process.
        self.image_waiters = image_jobs.ImageJobWaiters(lambda: self.db)
        # The feedback exports not yet downloaded are rewritten by an erasure in this store
        # (#126; the last Engine constructed in a process binds it).
        feedback_export.bind(self.media)
        # Each story's resolved engine configuration, kept while it holds (#113).
        effective.configure_cache(settings.effective_config_cache)
        # The erasure ledger's file outside the database (FR-ADMIN-7; #125). Until a ``mark``
        # pass has compared it with the database, the first call naming a story runs one, so
        # an Engine used without the app's start-up still refuses a story a restore unerased.
        self.ledger = erasure_ledger.LedgerFile(settings.erasure_ledger_dir)
        # The resurrection guard (FR-ADMIN-9; #127) hashes what a commit writes with the key
        # the ledger's term hashes are keyed with.
        erasure_guard.bind_key(
            None if settings.config_key is None else settings.config_key.get_secret_value()
        )
        self._erasure_marked = False
        self._mark_lock = asyncio.Lock()
        self._reconcile_task: asyncio.Task[None] | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> Engine:
        return cls(settings)

    def bind(self, db: AsyncEngine | None) -> None:
        """Use ``db`` for every operation (``None`` unbinds)."""
        self._db = db
        self.models.bind(db)

    @library_only("lifecycle: the REST app starts it at start-up")
    async def start_workers(self, mode: ProcessMode | None = None) -> None:
        """Start the in-process background work (the app's start-up; NFR-REL-5, #71).

        ``all`` and ``worker`` modes run the job worker (``worker_concurrency`` loops) as an
        asyncio task: its recovery pass drains every turn queue a stopped process left behind
        (the ``turn_queue`` recovery hook), and its ``turn_queue_drain`` task re-checks every
        30 s. The ``lite_summary`` job calls models through this Engine's layer (#72). ``api``
        mode runs no worker and only drains the queues left behind once. Either
        way it runs in the background, so an unreachable database never stops the server.
        #865: a worker's start-up pass also enqueues the memories partition sweep once."""
        mode = mode or self.settings.mode
        turn_queue_job.bind(self.drainer.recover)
        lite_summary_job.bind(self.models)
        importance_job.bind(self.models)
        consolidation_job.bind(self.models)
        backfill_job.bind(self.models)
        prune_policy_job.bind(core_prune.run_policy)  # #248
        story_export_job.configure(  # #249
            directory=self.settings.bundle_dir,
            secrets=(
                *(
                    s.get_secret_value()
                    for s in (
                        *self.settings.service_credentials,
                        *([self.settings.config_key] if self.settings.config_key else []),
                    )
                ),
                # #704: provider credentials (``{secret.<NAME>}``'s environment).
                *(
                    v
                    for k, v in os.environ.items()
                    if k.startswith("EPISTREL_PROVIDER_SECRET_") and v
                ),
            ),
            source=self._model_secrets,
            blobs=self._blob_bytes,
        )
        self._configure_import()  # #250
        backfill_job.configure(
            concurrency=self.settings.backfill_concurrency,
            wait_s=self.settings.worker_poll_interval,
        )
        extraction_job.bind(self.models)
        reembed_job.bind(self.models.embeddings)
        rating_check_job.bind(self.models, self.media)
        media_sweep_job.bind(self.media)
        # #256: image jobs generate through this Engine's adapter and stage in its media root.
        self._image_runtime_bound = self.image_runtime()
        image_jobs.bind(self._image_runtime_bound)
        erasure_reconcile_job.bind(self._reconcile_run)
        # #210: the outbox dispatcher sends through this Engine's in-process callables.
        outbox_job.bind(self.in_process_providers)
        if mode == "api":
            self._recovery = asyncio.create_task(self._recover())
            return
        register_recovery_hook(TURN_QUEUE_HOOK, self._recovery_hook)
        register_recovery_hook(RATING_CHECK_HOOK, _end_rating_checks)
        register_recovery_hook(CERTIFICATIONS_HOOK, _load_certifications)
        register_recovery_hook(IMAGE_ATTEMPTS_HOOK, _recover_image_attempts)
        # #865: the memories partition sweep runs once at start, then hourly.
        register_recovery_hook(
            memory_partitions_job.SWEEP_HOOK, memory_partitions_job.schedule_sweep
        )
        self.worker = Worker(self.db, WorkerConfig.from_settings(self.settings, mode=mode))
        self._worker_task = asyncio.create_task(self.worker.run(), name="epistrel-worker")

    async def _recovery_hook(self, conn: Any) -> None:
        await self.drainer.recover()

    async def _recover(self) -> None:
        try:
            await self.drainer.recover()
        except Exception as exc:
            logger.warning("queued turns were not recovered at start-up: %s", type(exc).__name__)

    @library_only("lifecycle: the REST app stops it at shutdown")
    async def stop_workers(self) -> None:
        """Stop the background work: the worker lets running jobs finish (up to its
        ``DRAIN_S``, within the lease), then the drainer stops; a queued turn stopped mid-run
        goes back to its queue. #658: first, the background staged-turn resumes this process
        started finish (up to the worker's ``DRAIN_S``; any left are cancelled at a stage
        boundary and resumed by the next start's recovery)."""
        await staged_turns.drain_kicked(DRAIN_S)
        recovery, self._recovery = self._recovery, None
        if recovery is not None and not recovery.done():
            recovery.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await recovery
        worker, task = self.worker, self._worker_task
        self.worker, self._worker_task = None, None
        if worker is not None and task is not None:
            worker.stop()
            with contextlib.suppress(asyncio.CancelledError):
                await task
            unregister_recovery_hook(TURN_QUEUE_HOOK)
            unregister_recovery_hook(RATING_CHECK_HOOK)
            unregister_recovery_hook(CERTIFICATIONS_HOOK)
            unregister_recovery_hook(IMAGE_ATTEMPTS_HOOK)
            unregister_recovery_hook(memory_partitions_job.SWEEP_HOOK)
        if turn_queue_job.bound() == self.drainer.recover:
            turn_queue_job.bind(None)
        if lite_summary_job.bound() is self.models:
            lite_summary_job.bind(None)
        if consolidation_job.bound() is self.models:
            consolidation_job.bind(None)
        if rating_check_job.bound() is self.models:
            rating_check_job.bind(None)
        if media_sweep_job.bound() is self.media:
            media_sweep_job.bind(None)
        if image_jobs.bound() is getattr(self, "_image_runtime_bound", None):
            image_jobs.bind(None)
        await self.image_waiters.aclose()
        if erasure_reconcile_job.bound() == self._reconcile_run:
            erasure_reconcile_job.bind(None)
        if outbox_job.bound() is self.in_process_providers:
            outbox_job.bind(None)
        reconcile, self._reconcile_task = self._reconcile_task, None
        if reconcile is not None and not reconcile.done():
            reconcile.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reconcile
        await self.drainer.stop()

    @property
    def db(self) -> AsyncEngine:
        if self._db is None:
            raise RuntimeError("the Engine has no database; bind one first")
        return self._db

    def image_runtime(self) -> image_jobs.ImageRuntime:
        """What image jobs run on in this Engine (#256): its database, Model Access Layer,
        blob store and ``job_max_attempts``."""
        return image_jobs.ImageRuntime(
            self.db, self.models, self.media, self.settings.job_max_attempts
        )

    def upload_check(self) -> output_check.UploadCheck:
        """The output check an uploaded image or a video's poster passes before it is stored
        (FR-IMG-3; #258): ``unchecked`` while ``image_check`` has no model."""
        return output_check.UploadCheck(self.models, self.db)

    def prepare_media(self) -> None:
        """Create the media root and its staging area and prove them writable, and on S3 that
        the bucket exists (the app's and ``epistrel serve``'s start-up; ``MediaRootUnwritable``
        otherwise, exit 78)."""
        self.media.prepare()

    async def _keyed[T](
        self,
        ctx: RequestContext,
        operation: str,
        run: Callable[[RequestContext], Awaitable[T]],
        *,
        story_id: str | None = None,
        material: Mapping[str, Any] | None = None,
        respond_async: bool = False,
        keep: Callable[[T], bool] | None = None,
        codec_name: str | None = None,
    ) -> T:
        """Run ``run`` as one idempotent call (see the class docstring).

        ``story_id`` keys the call per story (else per deployment). ``material`` is what the
        request hash covers besides the operation name and the expected revision; ``None``
        means ``run`` claims the key itself at its slot in the precheck order (respond, whose
        hash needs the resolved viewpoint). A retry whose original waits in the story's turn
        queue waits for that turn (#63), like the original: up to ``turn_deadline``, or not at
        all with ``respond_async`` (then ``TurnAccepted``, REST 202). ``keep``: whether a
        result is stored under the key; one it rejects (a two-stage report that applied
        nothing, #109) releases the key instead, so the call leaves no trace. ``codec_name``: the
        ``CODECS`` entry when ``operation`` names more than its method (#825:
        ``purpose_call:<name>``)."""
        principal = self.require_principal(ctx)
        key = ctx.idempotency_key
        key = new_ulid() if key is None else idempotency.validate_key(key)
        ctx = dataclasses.replace(ctx, idempotency_key=key)
        codec: ResultCodec[T] = CODECS[codec_name or operation]
        call = IdempotentCall(
            self.db,
            scope=KeyScope.STORY if story_id is not None else KeyScope.DEPLOYMENT,
            scope_id=story_id if story_id is not None else DEPLOYMENT_SCOPE_ID,
            key=key,
            operation=operation,
            principal=principal,
            codec=codec,
            wait_s=IDEMPOTENCY_WAIT_S,
        )
        if material is not None:
            refuse_nul(material)
        with idempotency.calling(call):
            try:
                if material is not None:
                    await call.claim({**material, "expected_revision": ctx.expected_revision})
                value = await run(ctx)
            except Replayed as replay:
                await self._replay_gate(
                    replay.stored,
                    None
                    if story_id is not None
                    else catalog_block.key_record(KeyScope.DEPLOYMENT, DEPLOYMENT_SCOPE_ID, key),
                )
                return codec.load(replay.stored)
            except QueuedOriginal as queued:
                assert story_id is not None  # noqa: S101 - only story calls queue
                found: T = await self._await_queued(
                    story_id,
                    queued.operation_id,
                    operation,
                    key,
                    respond_async=respond_async,
                    replayed=True,
                )
                return found
            except StagedOriginal as original:
                # #213 (FR-EXT-17): the original committed a staged turn and died; this retry
                # resumes it from its last committed stage and answers its finished response.
                try:
                    value = await self._resume_staged(call, original.operation_id)
                except BaseException:
                    await call.release()
                    raise
            except BaseException:
                await call.release()
                raise
            if keep is not None and not keep(value):
                await call.release()
                return value
            # Committed, not yet answered (#75): a crash here leaves the key for the retry.
            crash.hit("after_commit_before_response", operation)
            finished: T = await call.finish(value)
            return finished

    async def _resume_staged(self, call: IdempotentCall, operation_id: str) -> Any:
        """#213: resume the staged turn ``operation_id`` for a same-key retry (it took the key
        over: ``StagedOriginal``), store its recomposed finished response under the key with
        the turn's ``response`` stage, and answer it."""
        value = await staged_turns.resume_for_response(
            self.db,
            operation_id,
            registry=self.in_process_providers,
            wait_s=IDEMPOTENCY_WAIT_S,
        )
        await staged_turns.store_response_of(self.db, operation_id, call, value)
        return value

    @staticmethod
    def require_principal(ctx: RequestContext) -> str:
        """Every mutation carries a requesting principal (FR-AUTH-4), checked by the rule REST
        applies to ``X-Epistrel-Principal`` (#434): 1 to 256 characters without a control
        character, never the reserved ``system``. The spaces and tabs around it are trimmed, and
        the trimmed value is the one recorded."""
        value, problem = requesting_principal(ctx.principal)
        if problem is not None or value is None:
            raise PrincipalRequired(f"the requesting principal {problem}")
        return value

    # -- the turn queue (FR-CONC-5; #63) ---------------------------------------------------------

    async def _queue[T](
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        kind: str,
        operation: str,
        operation_id: str,
        request: dict[str, Any],
        viewpoint: str | None,
        origin: str,
        concurrency: Concurrency,
        respond_async: bool,
        operation_kind: OperationKind = OperationKind.TURN,
    ) -> T:
        """Queue a turn that found its story busy under ``queue``, hand it the request's
        ``Idempotency-Key``, start the drainer, and wait for the turn (long-poll up to
        ``turn_deadline``; ``respond_async``: not at all) — then its result, its error, or 202
        (``TurnAccepted``) with the turn still queued. ``operation_kind``: the queued
        operation's (an ingest batch starting with a ``state_change`` starts with a slot)."""
        principal = self.require_principal(ctx)
        call = idempotency.current_call()
        await turn_gate.enqueue(
            self.db,
            story_id,
            operation_id=operation_id,
            kind=kind,
            request=request,
            principal=principal,
            idempotency_key=ctx.idempotency_key,
            viewpoint=viewpoint,
            origin=origin,
            queue_max=concurrency.queue_max,
            hand_over=call.hand_over if call is not None else None,
            operation_kind=operation_kind,
        )
        self.drainer.kick(story_id)
        assert ctx.idempotency_key is not None  # noqa: S101 - every call is keyed (#61)
        found: T = await self._await_queued(
            story_id,
            operation_id,
            operation,
            ctx.idempotency_key,
            respond_async=respond_async,
            replayed=False,
            concurrency=concurrency,
        )
        return found

    async def _await_queued(
        self,
        story_id: str,
        operation_id: str,
        operation: str,
        key: str,
        *,
        respond_async: bool,
        replayed: bool,
        concurrency: Concurrency | None = None,
    ) -> Any:
        codec = CODECS[operation]
        if concurrency is None:
            concurrency = await turn_gate.read_concurrency(self.db, story_id)
        wait_s = 0.0 if respond_async else concurrency.turn_deadline
        outcome = await queue_drainer.await_turn(
            self.db, story_id, operation_id, wait_s=wait_s, key=key
        )
        stored = await queue_drainer.answer(
            self.db,
            story_id,
            operation_id,
            outcome,
            key=key,
            revision_field=codec.revision_field,
        )
        return codec.load(stored) if replayed else codec.adapter.validate_python(stored.body)

    async def _as_queued(
        self, item: QueueItem, operation: str, run: Callable[[], Awaitable[Any]]
    ) -> None:
        """Run a queued turn under the ``Idempotency-Key`` its request handed to the queue:
        the turn's commit binds it and its result is stored there for the waiting requests.
        It is a unit of background work of its own (``<operation>_queued``; #74)."""
        with instrument.background(
            f"{operation}_queued",
            story_id=item.story_id,
            operation_id=item.operation_id,
            principal=item.principal,
        ):
            await self._run_queued(item, operation, run)

    async def _run_queued(
        self, item: QueueItem, operation: str, run: Callable[[], Awaitable[Any]]
    ) -> None:
        if item.idempotency_key is None:  # pragma: no cover - every call is keyed (#61)
            await run()
            return
        call = IdempotentCall.owned_by(
            self.db,
            turn_gate.queue_owner(item.operation_id),
            scope=KeyScope.STORY,
            scope_id=item.story_id,
            key=item.idempotency_key,
            operation=operation,
            principal=item.principal,
            codec=CODECS[operation],
        )
        await call.load_window()
        with idempotency.calling(call):
            try:
                value = await run()
            except asyncio.CancelledError:
                raise  # the turn goes back to the queue with its key
            except BaseException:
                await call.release()
                raise
            await call.finish(value)

    async def _drain_respond(self, item: QueueItem, concurrency: Concurrency) -> None:
        request = RespondRequest.model_validate(item.request["body"])
        ctx = RequestContext(
            principal=item.principal,
            idempotency_key=item.idempotency_key,
            viewpoint=item.request.get("viewpoint"),
        )
        configuration = concurrency.configuration
        if configuration is not None and structured_turn.is_structured(configuration):
            # A structured story's queued turn (#150).
            await self._as_queued(
                item,
                "respond",
                lambda: structured_turn.run_queued(
                    self.db,
                    self.models,
                    ctx,
                    item.story_id,
                    request,
                    operation_id=item.operation_id,
                    principal=item.principal,
                    concurrency=concurrency,
                    planned=item.request.get("turn_budget"),
                    lexical=lexical_backend(self.settings.lexical_backend),
                    providers=self.in_process_providers,
                ),
            )
            return
        await self._as_queued(
            item,
            "respond",
            lambda: lite.run_queued(
                self.db,
                self.models,
                ctx,
                item.story_id,
                request,
                operation_id=item.operation_id,
                principal=item.principal,
                concurrency=concurrency,
                planned=item.request.get("turn_budget"),
            ),
        )

    async def _drain_ingest(self, item: QueueItem, concurrency: Concurrency) -> None:
        request = ingest.IngestRequest.model_validate(item.request["body"])
        await self._as_queued(
            item,
            "ingest",
            lambda: ingest.run_queued(
                self.db,
                item.story_id,
                request,
                principal=item.principal,
                idempotency_key=item.idempotency_key,
                operation_id=item.operation_id,
            ),
        )

    @library_only("the trust boundary's stand-in; served only by test-registered routes")
    async def noop(self, ctx: RequestContext) -> str:
        """A mutating call that changes nothing and returns the recorded principal.

        Stands in for real operations (#45 onward) so the trust boundary can be proven before
        any exists; it is reachable only from the library and test-registered routes.
        """
        return self.require_principal(ctx)

    async def rebuild_projections(
        self, ctx: RequestContext, story_id: str
    ) -> projections.RebuildResult | RebuildQueued:
        """Refold every projection of ``story_id`` from the event log (FR-ADMIN-3).

        A story with at most ``settings.rebuild_async_threshold`` events is rebuilt in the call;
        a larger one is handed to a worker as a ``rebuild_projections`` job (``RebuildQueued``,
        REST 202 ``{job_id, timeline_revision}``; a rebuild already queued for the story is
        that job, #70).
        """
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> projections.RebuildResult | RebuildQueued:
            revision = await self.check_expected_revision(ctx, story_id)
            async with self.db.begin() as conn:
                count = await conn.scalar(
                    select(func.count()).select_from(events).where(events.c.story_id == story_id)
                )
                if int(count or 0) > self.settings.rebuild_async_threshold:
                    job_id = await job_queue.enqueue(
                        conn,
                        REBUILD_KIND,
                        RebuildPayload(story_id=story_id),
                        story_id=story_id,
                        coalesce_key=rebuild_coalesce_key(story_id),
                    )
                    return RebuildQueued(job_id=job_id, timeline_revision=revision)
            return await projections.rebuild(self.db, story_id, principal=principal)

        return await self._keyed(
            ctx, "rebuild_projections", run, story_id=story_id, material={"story_id": story_id}
        )

    async def consolidate(
        self, ctx: RequestContext, story_id: str, request: ConsolidateRequest
    ) -> consolidation_job.ConsolidationQueued:
        """Consolidate turns ``from_turn``..``to_turn`` of ``request.scope`` now (FR-MEM-3,10;
        #143): an explicit request, so a window already consolidated is rerun with new
        provenance and its earlier outputs superseded. Handed to a worker as a
        ``consolidation`` job (REST 202 ``{job_id, timeline_revision}``; the same request while
        it waits is that job). 409 ``module_off`` when the story's configuration has
        consolidation off; 422 ``scope_mismatch`` when the window's inputs span scopes no
        output may combine (FR-MEM-9), refused before anything is queued."""
        self.require_principal(ctx)

        async def run(ctx: RequestContext) -> consolidation_job.ConsolidationQueued:
            revision = await self.check_expected_revision(ctx, story_id)
            scope = request.scope or consolidation_core.Scope()
            window = consolidation_core.Window(request.from_turn, request.to_turn)
            async with self.db.begin() as conn:
                dials = await consolidation_core.settings_of(conn, story_id)
                if not dials.enabled:
                    raise ModuleOff(
                        "the story's configuration has consolidation off",
                        {"story_id": story_id, "module": consolidation_core.CONSOLIDATION_MODULE},
                    )
                await consolidation_core.plan(conn, story_id, window, scope)
                job_id = await consolidation_job.enqueue_window(
                    conn, story_id, window, scope, explicit=True
                )
            return consolidation_job.ConsolidationQueued(job_id=job_id, timeline_revision=revision)

        return await self._keyed(
            ctx,
            "consolidate_story",
            run,
            story_id=story_id,
            material={"story_id": story_id, **request.model_dump(mode="json")},
        )

    # -- the mutation primitives and the low-level fact calls (FR-GUARD-4,5; #145) -----------

    async def quarantine_memory(
        self,
        ctx: RequestContext,
        story_id: str,
        memory_id: str,
        request: mutation.QuarantineRequest,
    ) -> mutation.MemoryWrite:
        """Quarantine a memory (FR-GUARD-4; #145): it leaves retrieval and every generation
        context (working memory and history are untouched). A ``control`` operation that bumps
        the revision; a quarantined memory answers unchanged. 404 for an unknown memory, 409
        ``module_off`` when the story keeps no episodic memory."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> mutation.MemoryWrite:
            return await mutation.quarantine(
                self.db,
                story_id,
                memory_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "quarantine_memory",
            run,
            story_id=story_id,
            material={"story_id": story_id, "memory_id": memory_id, "body": _body(request)},
        )

    async def unquarantine_memory(
        self, ctx: RequestContext, story_id: str, memory_id: str
    ) -> mutation.MemoryWrite:
        """Reverse a quarantine (#145): the memory is retrievable again (unchanged when it is
        not quarantined)."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> mutation.MemoryWrite:
            return await mutation.unquarantine(
                self.db,
                story_id,
                memory_id,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "unquarantine_memory",
            run,
            story_id=story_id,
            material={"story_id": story_id, "memory_id": memory_id},
        )

    async def pin_memory(
        self, ctx: RequestContext, story_id: str, memory_id: str
    ) -> mutation.MemoryWrite:
        """Pin a memory (FR-MEM-8; #147): outside the hot-set budgets and never retired (a
        retired memory is rehydrated to the hot set), in every structured render's context. A
        ``control`` operation that bumps the revision; a pinned memory answers unchanged. 422
        ``pin_limit_exceeded`` past ``max_pinned_per_character`` or ``max_pinned_per_story``
        (the story's text pins count too); 404 for an unknown memory."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> mutation.MemoryWrite:
            return await memory_pins.pin(
                self.db,
                story_id,
                memory_id,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "pin_memory",
            run,
            story_id=story_id,
            material={"story_id": story_id, "memory_id": memory_id},
        )

    async def unpin_memory(
        self, ctx: RequestContext, story_id: str, memory_id: str
    ) -> mutation.MemoryWrite:
        """Remove a memory's pin (#147): it counts toward the hot-set budgets again, so an
        unpin above budget opens an overflow episode (unchanged when it is not pinned)."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> mutation.MemoryWrite:
            return await memory_pins.unpin(
                self.db,
                story_id,
                memory_id,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "unpin_memory",
            run,
            story_id=story_id,
            material={"story_id": story_id, "memory_id": memory_id},
        )

    @refuses_nul()
    async def hot_set(self, ctx: RequestContext, story_id: str) -> memory_pins.HotSetView:
        """The story's hot set (FR-MEM-8; #147): its counters (recounted now, and as stored),
        budgets, pin ceilings and pins, its open overflow episodes and its latest retirements.
        A read; 404 for an unknown story."""
        return await memory_pins.hot_set_view(self.db, story_id)

    async def sanitize_memory(
        self,
        ctx: RequestContext,
        story_id: str,
        memory_id: str,
        request: mutation.SanitizeRequest,
    ) -> mutation.MemoryWrite:
        """Replace every occurrence of ``span`` in a memory's text by ``surrogate`` (FR-GUARD-4;
        #145): the surrogate passes the input gate, the original stays in an audit event only,
        and the memory is re-indexed and re-embedded. 422 ``span_not_found`` when the span is
        not in the text."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> mutation.MemoryWrite:
            return await mutation.sanitize(
                self.db,
                story_id,
                memory_id,
                request,
                principal=principal,
                gate=self._text_gate(ctx, story_id, EntryPoint.SANITIZE),
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "sanitize_memory",
            run,
            story_id=story_id,
            material={"story_id": story_id, "memory_id": memory_id, "body": _body(request)},
        )

    async def commit_fact(
        self, ctx: RequestContext, story_id: str, request: mutation.FactRequest
    ) -> mutation.FactWrite:
        """Commit an author fact (FR-GUARD-4's canonize; #133's ``commit_fact`` with
        ``provenance = authority = author``; #145): #140's check runs first, a conflicting
        functional fact is superseded (``superseded``), an ``uncertain`` verdict is a warning,
        ``locked`` sets ``author_locked``, and an author memory makes it retrievable. A
        position-less ``control`` operation that bumps the revision (201). 409 ``module_off``
        for a Lite story."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> mutation.FactWrite:
            return await mutation.commit_fact(
                self.db,
                story_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "commit_fact",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    async def write_belief(
        self, ctx: RequestContext, story_id: str, request: belief_author.BeliefRequest
    ) -> belief_author.BeliefWrite:
        """Set what a modeled character believes (FR-EPI-7's author direction; #160): an
        ``author`` belief transition citing the call's own author act, with dual confidence
        (FR-BELIEF-4: 422 ``confidence_inconsistent`` for a level its scalar does not project
        onto). A held belief it contradicts is closed (a correction keeps its history). A
        position-less ``control`` operation that bumps the revision (201). 409 ``module_off``
        unless the story keeps partitions; 422 ``holder_has_no_partition`` for the player's
        character."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> belief_author.BeliefWrite:
            return await belief_author.write_belief(
                self.db,
                story_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "write_belief",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    async def supersede_fact(
        self,
        ctx: RequestContext,
        story_id: str,
        fact_id: str,
        request: mutation.SupersedeRequest,
    ) -> mutation.FactWrite:
        """Supersede a current fact version (#133's ``supersede``; #145): the successor keeps
        the lineage, provenance, authority and lock unless given (201). 404 ``fact_not_found``,
        409 ``fact_superseded``/``fact_inactive``, 422 ``key_mismatch``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> mutation.FactWrite:
            return await mutation.supersede_fact(
                self.db,
                story_id,
                fact_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "supersede_fact",
            run,
            story_id=story_id,
            material={"story_id": story_id, "fact_id": fact_id, "body": _body(request)},
        )

    async def lock_fact(
        self, ctx: RequestContext, story_id: str, fact_id: str
    ) -> mutation.FactWrite:
        """Lock a current fact version (``author_locked``, FR-VERIFY-11; #145): a supersede of
        the same proposition with the lock set; a locked version answers unchanged."""
        return await self._lock(ctx, story_id, fact_id, locked=True)

    async def unlock_fact(
        self, ctx: RequestContext, story_id: str, fact_id: str
    ) -> mutation.FactWrite:
        """Unlock a current fact version (#145; see ``lock_fact``)."""
        return await self._lock(ctx, story_id, fact_id, locked=False)

    async def _lock(
        self, ctx: RequestContext, story_id: str, fact_id: str, *, locked: bool
    ) -> mutation.FactWrite:
        principal = self.require_principal(ctx)
        name = "lock_fact" if locked else "unlock_fact"

        async def run(ctx: RequestContext) -> mutation.FactWrite:
            return await mutation.set_lock(
                self.db,
                story_id,
                fact_id,
                locked=locked,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx, name, run, story_id=story_id, material={"story_id": story_id, "fact_id": fact_id}
        )

    @refuses_nul()
    async def list_facts(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        viewpoint: str | None = None,
        as_of_story_time: int | None = None,
        as_of_record_time: datetime | None = None,
        subject: str | None = None,
        predicate: str | None = None,
        include_superseded: bool = False,
        limit: int = mutation.DEFAULT_LIST_LIMIT,
        cursor: str | None = None,
    ) -> mutation.FactPage:
        """The story's canon (FR-BITEMP-3; #145), ``omniscient`` only (403
        ``omniscient_required`` otherwise): the current versions (every version with
        ``include_superseded``), true at ``as_of_story_time``, as recorded at
        ``as_of_record_time``, about ``subject`` and of ``predicate`` when given; a page of
        ``limit`` by id, ``cursor`` continuing. 409 ``module_off`` for a Lite story."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        require_omniscient(ctx.viewpoint or "", field="query.viewpoint")
        return await mutation.list_facts(
            self.db,
            story_id,
            as_of_story_time=as_of_story_time,
            as_of_record_time=as_of_record_time,
            subject=subject,
            predicate=predicate,
            include_superseded=include_superseded,
            limit=limit,
            cursor=cursor,
        )

    @refuses_nul()
    async def get_fact(
        self, ctx: RequestContext, story_id: str, fact_id: str, *, viewpoint: str | None = None
    ) -> Fact:
        """One fact version of the story by id (#535), ``omniscient`` only (403
        ``omniscient_required`` otherwise): any version, superseded ones included. 404
        ``fact_not_found`` for an id that is no version of this story's; 409 ``module_off`` for
        a Lite story."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        require_omniscient(ctx.viewpoint or "", field="query.viewpoint")
        return await mutation.read_fact(self.db, story_id, fact_id)

    @refuses_nul()
    async def list_memories(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        viewpoint: str | None = None,
        kind: MemoryKind | None = None,
        retrieval_tier: RetrievalTier | None = None,
        holder_character_id: str | None = None,
        from_turn: int | None = None,
        to_turn: int | None = None,
        quarantined: bool | None = None,
        pinned: bool | None = None,
        limit: int = mutation.DEFAULT_LIST_LIMIT,
        cursor: str | None = None,
    ) -> mutation.MemoryPage:
        """The story's memories on its active timeline (#531), ``omniscient`` only (403
        ``omniscient_required`` otherwise): a page of ``limit`` by id, ``cursor`` continuing,
        filtered by ``kind``, ``retrieval_tier``, ``holder_character_id``, a narrative-turn
        range (``from_turn``..``to_turn``), ``quarantined`` and ``pinned``; a consolidation
        output carries its provenance (window and source memories). 404 for an unknown
        story."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        require_omniscient(ctx.viewpoint or "", field="query.viewpoint")
        return await mutation.list_memories(
            self.db,
            story_id,
            kind=kind,
            retrieval_tier=retrieval_tier,
            holder_character_id=holder_character_id,
            from_turn=from_turn,
            to_turn=to_turn,
            quarantined=quarantined,
            pinned=pinned,
            limit=limit,
            cursor=cursor,
        )

    @library_only("a precondition every story mutation runs (`X-Epistrel-Expected-Revision`)")
    async def check_expected_revision(self, ctx: RequestContext, story_id: str) -> int:
        """Every story-scoped mutation starts here: a stale ``ctx.expected_revision`` is 409
        ``revision_conflict`` with ``current_revision`` before anything is written (FR-RESP-6).

        A start-time precondition only; the commit itself revalidates under FR-CONC-4.
        Deployment-scoped calls never call it, so the header is ignored there.
        """
        return await check_expected_revision(self.db, story_id, ctx.expected_revision)

    @refuses_nul()
    async def history(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        viewpoint: str | None = None,
        actor_character_id: str | None = None,
        as_of: int | str | None = None,
        limit: int = DEFAULT_HISTORY_LIMIT,
        before_turn: int | None = None,
        include_audit: bool = False,
        variant: variants.ChainRef | None = None,
        include_summary: bool = False,
        player_view: PlayerView | None = None,
        view: str = "corrected",
    ) -> History:
        """The story's corrected history through ``as_of`` (default the head), produced for one
        output viewpoint (FR-RESP-12): ``viewpoint`` (or ``ctx.viewpoint``) when named, else
        ``actor_character_id``, else the story's default; 422 ``viewpoint_unresolved`` when none
        resolves. A character viewpoint never gets ``think``/``latent`` beats; audit records
        (``include_audit``) need ``omniscient`` by name (403 ``omniscient_required``). Pages of
        whole turns, newest first, up to ``limit`` items; ``before_turn`` pages backwards.
        ``variant`` reads along that chain instead of the active one (#66);
        ``include_summary`` adds the included rolling-summary segments (#72). ``player_view``
        (#177): ``character`` or ``story`` over the story's setting (FR-RESP-13).

        ``view="as_recorded"`` (#222, FR-STORE-23) answers the checkpoint ``as_of`` (``N`` or
        ``N⁺k``) as originally recorded, to ``omniscient`` only (403 ``omniscient_required``,
        checked first), with its ``boundary_tx`` and ``erasure_markers``; another ``view`` is 422
        ``invalid_view``; a checkpoint that never committed is 404 ``checkpoint_not_found``."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        if view == "as_recorded":
            return await read_as_recorded(
                self.db, story_id, viewpoint=ctx.viewpoint, as_of=as_of, variant=variant
            )
        if view != "corrected":
            if not is_omniscient(ctx.viewpoint or ""):
                require_omniscient(ctx.viewpoint or "", field="query.viewpoint")
            raise InvalidView(
                "unknown history view", {"field": "query.view", "allowed": list(VIEWS)}
            )
        if isinstance(as_of, str):
            if not as_of.isdigit():
                raise InvalidRequest(
                    "the corrected view's as_of is a turn",
                    {"field": "query.as_of", "reason": "boundary"},
                )
            as_of = int(as_of)
        return await read_history(
            self.db,
            story_id,
            viewpoint=ctx.viewpoint,
            actor_character_id=actor_character_id,
            as_of=as_of,
            limit=limit,
            before_turn=before_turn,
            include_audit=include_audit,
            variant=variant,
            include_summary=include_summary,
            player_view=player_view,
        )

    @refuses_nul()
    async def get_operation(
        self,
        ctx: RequestContext,
        operation_id: str,
        *,
        viewpoint: str | None = None,
        wait: int | None = None,
        since_delivered: int | None = None,
    ) -> operation_view.OperationView:
        """One operation through the history API (FR-CONC-6): kind, status, position, the
        story's revision once it committed, attempts, origin and, within the result window,
        its stored result. A result made for a viewpoint is returned only to a read naming
        that viewpoint (``viewpoint`` or ``ctx.viewpoint``); another named character viewpoint
        is 409 ``idempotency_conflict``, and an ``omniscient`` read omits the result but keeps
        the eval hooks and read-set keys (#534). Unknown is 404. An operation of a story the
        erasure reconciler holds blocked is 503 ``erasure_pending`` like every other read of
        that story (#333): its stored result may carry what the pending erasure removes. So is
        one whose
        deployment-scoped stored result, or creation report, a pending catalog-scope erasure
        reaches (#346).

        #1115 (ADR-242): a progressive turn's view carries ``delivered``, its delivered parts
        for the read's viewpoint (``viewpoint``, else a character turn's own output viewpoint;
        an omniscient turn's are withheld, ``[]``, from a read naming none: #1153, ADR-244). With
        ``wait`` (1 to 30 seconds) the read is a long poll: it answers once the turn delivered
        a part after the ``since_delivered``-th (default: as many as when the read began) or
        ended, or when the wait ends, with ``delivered`` set for any turn; 503
        ``too_many_waiters`` when this process already holds ``delivery.MAX_WAITERS``."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        delivery.check_wait(wait)
        delivered: delivery.Delivery | None = None
        if wait is not None:
            story_id = await self._delivery_gate(operation_id)
            seen = await self._delivery_viewpoint(story_id, ctx.viewpoint) if story_id else None
            delivered = await delivery.long_poll(
                self.db, operation_id, seen, wait=wait, since=since_delivered
            )
        view = await operation_view.read_operation(self.db, operation_id, viewpoint=ctx.viewpoint)
        if view.story_id is not None:
            await self._erasure_gate(view.story_id)
        if (block := await self._catalog_block()) is not None:
            async with self.db.connect() as conn:
                block.check_records(await catalog_block.operation_records(conn, operation_id))
        if delivered is None and view.story_id is not None and view.staged:
            # A staged turn may be progressive (its ``delivered``); a read whose viewpoint is
            # not the story's reads the operation as before, without it.
            with contextlib.suppress(ViewpointUnresolved):
                seen = await self._delivery_viewpoint(view.story_id, ctx.viewpoint)
                delivered = await delivery.read(self.db, operation_id, seen)
        if delivered is not None and (wait is not None or delivered.progressive):
            view = dataclasses.replace(view, delivered=list(delivered.parts))
        return view

    @refuses_nul()
    async def stream_operation(
        self,
        ctx: RequestContext,
        operation_id: str,
        *,
        viewpoint: str | None = None,
        last_event_id: str | None = None,
    ) -> AsyncIterator[delivery.Event]:
        """#1115 (ADR-236, ADR-242): the operation's delivery as server-sent events
        (``core.delivery.stream``): a progressive turn's ``speaker_delivered`` parts for the
        viewpoint (``viewpoint``, else a character turn's own output viewpoint; FR-RESP-12,13;
        none of an omniscient turn's to a read naming none, #1153, ADR-244), then
        ``turn_settled`` or ``turn_incomplete``; a reconnect's ``last_event_id`` skips what the
        client holds. Every check runs before the stream starts: 404 for an unknown operation,
        422 for a viewpoint outside the story's cast or a malformed ``Last-Event-ID``, 503
        ``erasure_pending`` like every read of a blocked story, 503 ``too_many_waiters``."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        after = delivery.parse_last_event_id(last_event_id)
        story_id = await self._delivery_gate(operation_id)
        seen = await self._delivery_viewpoint(story_id, ctx.viewpoint) if story_id else None
        if delivery.waiters.count >= delivery.MAX_WAITERS:
            raise delivery.TooManyWaiters(
                "too many delivery streams and long polls are waiting",
                {"limit": delivery.MAX_WAITERS},
            )
        return delivery.stream(self.db, operation_id, seen, after=after)

    async def _delivery_gate(self, operation_id: str) -> str | None:
        """#1115: the operation's story (404 for an unknown operation), past the erasure and
        catalog gates every operation read passes (#333, #346)."""
        async with self.db.connect() as conn:
            found = (
                await conn.execute(
                    select(operations_table.c.story_id).where(
                        operations_table.c.operation_id == operation_id
                    )
                )
            ).one_or_none()
        if found is None:
            raise operation_view.OperationNotFound(
                f"operation {operation_id} does not exist", {"operation_id": operation_id}
            )
        story_id = None if found.story_id is None else str(found.story_id)
        if story_id is not None:
            await self._erasure_gate(story_id)
        if (block := await self._catalog_block()) is not None:
            async with self.db.connect() as conn:
                block.check_records(await catalog_block.operation_records(conn, operation_id))
        return story_id

    async def _delivery_viewpoint(self, story_id: str, requested: str | None) -> str | None:
        """#1115: the viewpoint a delivery read names, resolved against the story's cast
        (``omniscient`` or ``character:<id>``; 422 ``viewpoint_unresolved`` otherwise); ``None``
        when it names none (the turn's own output viewpoint)."""
        if requested is None:
            return None
        async with self.db.connect() as conn:
            cast_ids = {
                str(i)
                for i in await conn.scalars(
                    select(characters_table.c.id).where(characters_table.c.story_id == story_id)
                )
            }
        return resolve_viewpoint(
            requested,
            actor_character_id=None,
            story_default=None,
            cast_ids=cast_ids,
            field="query.viewpoint",
        )

    @refuses_nul()
    async def list_operations(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        label: operation_view.OperationLabel | None = None,
        kind: str | None = None,
        status: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        after_id: str | None = None,
        limit: int = operation_view.LIST_LIMIT_DEFAULT,
    ) -> operation_view.OperationPage:
        """#681: a page of ``story_id``'s operations by id, filtered by ``label``, ``kind``,
        ``status`` and ``started_at`` (``operation_view.list_operations``). 404 for an unknown
        story; 503 ``erasure_pending`` while an erasure holds the story blocked."""
        del ctx
        await self._erasure_gate(story_id)
        return await operation_view.list_operations(
            self.db,
            story_id,
            label=label,
            kind=kind,
            status=status,
            since=since,
            until=until,
            after_id=after_id,
            limit=limit,
        )

    # -- story lifecycle (FR-ADMIN-1, FR-STORE-14,16, FR-CAT-12) ----------------------------

    @overload
    async def create_story(
        self, ctx: RequestContext, spec: stories.StorySpec
    ) -> stories.CreatedStory: ...

    @overload
    async def create_story(
        self, ctx: RequestContext, spec: StoryFromScenario
    ) -> stories.CreatedStory | genesis.CreationHeld: ...

    async def create_story(
        self, ctx: RequestContext, spec: stories.StorySpec | StoryFromScenario
    ) -> stories.CreatedStory | genesis.CreationHeld:
        """Create a story: blank with its cast, rating and settings in one genesis operation, or
        from a scenario (``StoryFromScenario``, FR-SCN-6,9; #119: ``core.genesis.create`` has
        the rules).

        A blank story's every character ``definition`` (and ``deflection_style``, #115) goes
        through the input gate first (FR-GUARD-10), against the global policies and the chosen
        rating's, with the cast's true ages: a violation is 422 ``guardrail_violation`` and no
        story exists. Either kind's cast larger than the deployment's ``max_story_cast`` is 422
        ``cast_max`` (FR-MULTI-12). A story from a scenario is refused with nothing written (one
        422 with the creation report in ``details.report``), held back by #109's two stages
        (``CreationHeld``, the key released), or created in one transaction."""
        principal = self.require_principal(ctx)
        if isinstance(spec, StoryFromScenario):
            request = spec
            # A story copies the catalog entries it is created from, and a catalog-scope erasure
            # never touches a story (FR-STORE-14): none may be reached by a pending one (#346).
            for kind, entry_id in _catalog_entries_of(request):
                await self._catalog_gate(kind, entry_id)
            return await self._keyed(
                ctx,
                "create_story",
                lambda ctx: self._create_from_scenario(ctx, request, principal),
                material={"body": _body(request)},
                keep=lambda result: isinstance(result, stories.CreatedStory),
            )
        stories.validate_spec(spec)
        blank = spec

        async def run(ctx: RequestContext) -> stories.CreatedStory:
            return await self._create_story(ctx, blank, principal)

        created: stories.CreatedStory = await self._keyed(
            ctx, "create_story", run, material={"body": _body(blank)}
        )
        return created

    async def _create_from_scenario(
        self, ctx: RequestContext, request: StoryFromScenario, principal: str
    ) -> stories.CreatedStory | genesis.CreationHeld:
        def cast_of(ages: Sequence[int]) -> list[CastMember]:
            return [
                CastMember(character_id=f"new:{index}", ordinal=index, true_age=age)
                for index, age in enumerate(ages)
            ]

        async def gate(
            texts: Sequence[tuple[str, str]], rating_id: str, ages: Sequence[int]
        ) -> None:
            context = await policy_store.creation_context(self.db, rating_id, cast_of(ages))
            await input_gate.enforce_input(
                self.db,
                self.models,
                context,
                [GateText(locator, text) for locator, text in texts],
                entry_point=EntryPoint.STORY_CREATE,
                principal=principal,
                story_id=None,
            )

        async def rating_check(
            records: Sequence[rating_change.HistoryRecord], rating_id: str, ages: Sequence[int]
        ) -> rating_change.HistoryResult:
            context = await policy_store.creation_context(self.db, rating_id, cast_of(ages))
            settings = await config_log.read_guardrail_settings(self.db)
            return await rating_change.evaluate_history(
                context.active,
                records,
                model_check=rating_check_job.ModelPolicyCheck(self.models, context),
                calls_per_record=settings.rating_check_model_calls_per_record,
            )

        async def write_policies(
            conn: Any, story_id: str, items: Sequence[scenario_models.ScenarioPolicy]
        ) -> None:
            for index, item in enumerate(items):
                await policy_admin.upsert_story_item(
                    conn,
                    story_id,
                    StoryPolicyItem.model_validate(
                        {**item.model_dump(mode="json", exclude_none=True), "scope": "story"}
                    ),
                    principal=principal,
                    field=f"story_settings_defaults.policies[{index}]",
                )

        return await genesis.create_from_scenario(
            self.db,
            request,
            principal=principal,
            gate=gate,
            rating_check=rating_check,
            write_policies=write_policies,
            facts=await self._runtime_facts(),
            ports=self.ports,
        )

    async def _create_story(
        self, ctx: RequestContext, spec: stories.StorySpec, principal: str
    ) -> stories.CreatedStory:
        async with self.db.connect() as conn, conn.begin():
            rating_id = await stories.resolve_story_rating(conn, spec.content_rating_id)
        cast = [
            CastMember(character_id=f"new:{index}", ordinal=index, true_age=c.true_age)
            for index, c in enumerate(spec.characters)
        ]
        context = await policy_store.creation_context(self.db, rating_id, cast)
        texts = [
            GateText(f"characters[{index}].{field}", text)
            for index, c in enumerate(spec.characters)
            for field, text in (
                ("definition", c.definition),
                ("deflection_style", c.deflection_style),
            )
            if text is not None
        ]
        await input_gate.enforce_input(
            self.db,
            self.models,
            context,
            texts,
            entry_point=EntryPoint.STORY_CREATE,
            principal=principal,
            story_id=None,
        )
        return await stories.create_story_from(self.db, spec, principal=principal)

    @library_only("the input gate inside respond, ingest, the story-text edits and story creation")
    async def gate_input(
        self,
        ctx: RequestContext,
        story_id: str,
        entry_point: EntryPoint,
        texts: Sequence[GateText],
        *,
        actor: str | None = None,
        budget: TurnBudget | None = None,
        reserved: int = 0,
        reserve_output_for: str | Sequence[str] | None = None,
    ) -> InputPass:
        """The input gate of a truth-changing path that accepts text (FR-GUARD-9,10): run it
        after the call's other prechecks (#44's order) and before its ``Operation`` opens. A
        violation writes the ``audit_log`` row and raises 422 ``guardrail_violation``; nothing
        else is written. Respond (#57), ingest (#58) and pins/instructions (#60) call it.

        ``reserve_output_for`` (a turn's render characters) adds the turn's first output check
        to the reservation: one call per model-assisted output policy (#68)."""
        principal = self.require_principal(ctx)
        # #541: the input's routing audience is the actor's co-located set.
        context = await policy_store.guard_context(
            self.db, story_id, actors=() if actor is None else (actor,)
        )
        if reserve_output_for is not None:
            reserved += output_gate.output_reservation(context, reserve_output_for)
        deadline_s = DEFAULT_TURN_DEADLINE_S
        if budget is None:
            # A gate outside a turn runs under the story's turn deadline (#69; its
            # ``budgets.deadline_ms``, #113).
            deadline_s = (await turn_gate.read_concurrency(self.db, story_id)).turn_deadline
        return await input_gate.enforce_input(
            self.db,
            self.models,
            context,
            texts,
            entry_point=entry_point,
            principal=principal,
            story_id=story_id,
            budget=budget,
            actor=actor,
            reserved=reserved,
            deadline_s=deadline_s,
        )

    async def respond(
        self,
        ctx: RequestContext,
        story_id: str,
        request: RespondRequest,
        *,
        output_viewpoint: str | None = None,
        respond_async: bool = False,
    ) -> RespondResult:
        """Play one Lite turn: the actor's input in, one finished reply out (FR-RESP-1).

        The consumer does no retrieval or memory work (FR-RESP-2): the prompt is assembled from
        the story's own records, never from ``scene_context`` (FR-RESP-4). The input is the
        turn's first beat (FR-RESP-9) and goes through the input gate before anything is
        recorded; the turn makes one ``generation`` call (FR-LITE-7). The message is
        *finished*: under ``lite`` none of its claims is checked.

        The output viewpoint (FR-RESP-12) is ``output_viewpoint``, the request's
        ``output_viewpoint`` or ``ctx.viewpoint`` (one value; two different ones are 422), else
        the actor; the result echoes it and the turn records it.

        Turn concurrency (FR-CONC-5, #63): while another turn of the story runs, a story under
        ``reject`` answers 423 ``story_busy``; one under ``queue`` queues the turn and waits
        for it up to ``turn_deadline`` — with ``respond_async`` it does not wait — and then
        raises ``turn_gate.TurnAccepted`` (REST 202) with the turn still queued. An idle story
        always plays the turn at once."""
        principal = self.require_principal(ctx)
        refuse_nul({"story_id": story_id, "body": request.model_dump(mode="json")})
        ctx = with_requested(ctx, output_viewpoint, request.output_viewpoint)

        async def gate(budget: TurnBudget, text: str, actor: str, renders: list[str]) -> InputPass:
            return await self.gate_input(
                ctx,
                story_id,
                EntryPoint.RESPOND,
                [GateText(lite.INPUT_LOCATOR, text)],
                actor=actor,
                budget=budget,
                reserved=1,
                reserve_output_for=renders,
            )

        async def run(ctx: RequestContext) -> RespondResult:
            async def queue_turn(
                operation_id: str,
                queued: dict[str, Any],
                viewpoint: str,
                concurrency: Concurrency,
            ) -> RespondResult:
                return await self._queue(
                    ctx,
                    story_id,
                    kind=turn_gate.RESPOND,
                    operation="respond",
                    operation_id=operation_id,
                    request={**queued, "viewpoint": viewpoint},
                    viewpoint=viewpoint,
                    origin="generated",
                    concurrency=concurrency,
                    respond_async=respond_async,
                )

            # A story that needs a provider it has no binding to fails closed before anything
            # is recorded (#204; #205's reads rely on it).
            await provider_binding.require_bound(self.db, story_id)
            if await self._plays_structured(story_id):
                # The story's effective configuration runs the structured pipeline (#150).
                return await structured_turn.respond(
                    self.db,
                    self.models,
                    ctx,
                    story_id,
                    request,
                    principal=principal,
                    gate=gate,
                    queue_turn=queue_turn,
                    lexical=lexical_backend(self.settings.lexical_backend),
                    providers=self.in_process_providers,
                    respond_async=respond_async,
                )
            return await lite.respond(
                self.db,
                self.models,
                ctx,
                story_id,
                request,
                principal=principal,
                gate=gate,
                queue_turn=queue_turn,
            )

        # Respond claims its key itself, after the cast and archived checks: the hash covers
        # the resolved viewpoint (FR-RESP-12; #59's hand-off).
        return await self._keyed(
            ctx, "respond", run, story_id=story_id, respond_async=respond_async
        )

    async def _plays_structured(self, story_id: str) -> bool:
        """Whether ``story_id``'s effective configuration runs the ``structured`` pipeline
        (#129's ``level_at_least``; #113's effective configuration): a turn is routed by it,
        never by a request flag (#150). An unreadable story is ``False``: the Lite path's
        prechecks then answer for it (404, …) exactly as before."""
        try:
            async with self.db.connect() as conn:
                found = await effective.effective_configuration(conn, story_id, validate=False)
        except EpistrelError:
            return False
        return structured_turn.is_structured(found)

    async def ingest(
        self,
        ctx: RequestContext,
        story_id: str,
        request: ingest.IngestRequest,
        *,
        respond_async: bool = False,
    ) -> ingest.IngestResult:
        """Record consumer events into authoritative history without generating (FR-RESP-10).

        Each event is its own ``turn`` at the next index (revision +1), all or nothing; a
        ``client_event_id`` the story has seen returns the original result (same payload) or
        409 ``client_event_conflict`` (different payload), writing nothing. Every new event's
        text passes the input gate on its own before anything is recorded. Under turn
        concurrency (#63) the batch is one turn: refused while a generated turn runs under
        ``reject``, queued as one ``turn_queue`` row under ``queue`` (as ``respond``). A batch
        of ``outcome`` events (#217) is recorded position-less, never waits for a turn, and
        enqueues each deciding outcome's late settlement (FR-EXT-21)."""
        principal = self.require_principal(ctx)

        async def gate(groups: Sequence[ingest.GateGroup]) -> None:
            for group in groups:
                await self.gate_input(
                    ctx,
                    story_id,
                    EntryPoint.INGEST,
                    [GateText(locator, text) for locator, text in group.texts],
                    actor=group.actor,
                )

        async def run(ctx: RequestContext) -> ingest.IngestResult:
            async def queue_batch(
                operation_id: str,
                queued: dict[str, Any],
                concurrency: Concurrency,
                operation_kind: OperationKind = OperationKind.TURN,
            ) -> ingest.IngestResult:
                return await self._queue(
                    ctx,
                    story_id,
                    kind=turn_gate.INGEST,
                    operation="ingest",
                    operation_id=operation_id,
                    request=queued,
                    viewpoint=None,
                    origin=ingest.INGESTED,
                    concurrency=concurrency,
                    respond_async=respond_async,
                    operation_kind=operation_kind,
                )

            return await _metered(
                ctx,
                lambda: ingest.ingest(
                    self.db,
                    story_id,
                    request,
                    principal=principal,
                    gate=gate,
                    idempotency_key=ctx.idempotency_key,
                    expected_revision=ctx.expected_revision,
                    queue_batch=queue_batch,
                    settle=settlement_job.enqueue,
                ),
            )

        return await self._keyed(
            ctx,
            "ingest",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
            respond_async=respond_async,
        )

    # -- story-level text: pinned memories and custom instructions (FR-LITE-3) ---------------

    @refuses_nul()
    async def pinned_memories(
        self, ctx: RequestContext, story_id: str
    ) -> story_texts.PinnedMemories:
        """The story's pinned memories in order, with its revision (viewpoint-free)."""
        return await story_texts.read_pinned_memories(self.db, story_id)

    async def set_pinned_memories(
        self, ctx: RequestContext, story_id: str, request: story_texts.PinnedMemoriesRequest
    ) -> story_texts.PinnedMemories:
        """Replace the story's pinned memories: every item passes the input gate first; the
        edit bumps the revision (FR-CONC-1), so a turn generating meanwhile regenerates before
        it commits. An edit that changes nothing writes nothing."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> story_texts.PinnedMemories:
            return await _metered(
                ctx,
                lambda: story_texts.set_pinned_memories(
                    self.db,
                    story_id,
                    request,
                    principal=principal,
                    gate=self._text_gate(ctx, story_id, EntryPoint.PINNED_MEMORIES),
                    idempotency_key=ctx.idempotency_key,
                    expected_revision=ctx.expected_revision,
                ),
            )

        return await self._keyed(
            ctx,
            "set_pinned_memories",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    # -- commitments (FR-COMMIT-13; #146) -------------------------------------------------------

    @refuses_nul()
    async def inspect_ledger(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        viewpoint: str | None,
        state: ThunkState | None = None,
        discharged: bool | None = None,
        limit: int = commitment.INSPECT_LIMIT_DEFAULT,
        after_id: str | None = None,
    ) -> commitment.LedgerPage:
        """The story's thunks and promissory ledger (docs/02 §9's ``inspect/ledger``;
        FR-ADMIN-5), an omniscient read (``inspection.omniscient_read``: 422
        ``viewpoint_unresolved`` when none is named, 403 ``omniscient_required`` for a
        character): a page of ``limit`` thunks by id after ``after_id`` (only those in effective
        ``state`` when given), with their ledger entries (``discharged`` filters them). 409
        ``module_off`` when the story does not run commitment."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)
        return await commitment.inspect_ledger(
            self.db,
            story_id,
            state=state,
            discharged=discharged,
            limit=limit,
            after_id=after_id,
        )

    @refuses_nul()
    async def inspect_beliefs(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        character: str,
        viewpoint: str | None,
        proposition_id: str | None = None,
        as_of: int | None = None,
        limit: int = partitions.INSPECT_LIMIT_DEFAULT,
        after: str | None = None,
        kind: BeliefKind = BeliefKind.FIRST_ORDER,
    ) -> partitions.BeliefInspection:
        """``character``'s belief projection (FR-EPI-6, FR-ADMIN-5; docs/02 §9's
        ``inspect/beliefs``; #159, #178), an omniscient read (422 ``viewpoint_unresolved``
        when none is named, 403 ``omniscient_required`` for a character: it shows a partition
        no other character may read): a page of ``limit`` ``belief_state`` rows by proposition
        id after ``after`` (only ``proposition_id`` when given), each with its current belief;
        ``as_of`` reads it as the corrected record stood through that turn. 404 for an unknown
        story; 409 ``module_off`` when the story keeps no partitions; 422 for a character
        outside the cast; the player's character (no partition) answers an empty page. #606:
        ``kind`` (``nested``, ``speech_act``) reads those belief records instead, by belief id,
        at every level."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)
        return await partitions.inspect(
            self.db,
            story_id,
            character=character,
            proposition_id=proposition_id,
            limit=limit,
            after=after,
            as_of=as_of,
            kind=kind,
        )

    @refuses_nul()
    async def inspect_divergences(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        viewpoint: str | None,
        speaker: str | None = None,
        subject: str | None = None,
        as_of: int | None = None,
        limit: int = inspection.INSPECT_LIMIT_DEFAULT,
        after_id: str | None = None,
    ) -> inspection.DivergencePage:
        """The story's divergences (FR-TURN-7, FR-ADMIN-5; docs/02 §9's ``inspect/divergences``;
        #166, #178): what each lying speaker asserted against what it believes, an omniscient
        read (422 ``viewpoint_unresolved`` / 403 ``omniscient_required``). A page by id
        (``limit``, ``after_id``); ``speaker`` keeps one speaker's, ``subject`` those about an
        entity, ``as_of`` those positioned through a turn. 409 ``module_off`` when the story
        keeps no partitions."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)
        return await inspection.inspect_divergences(
            self.db,
            story_id,
            speaker=speaker,
            subject=subject,
            as_of=as_of,
            limit=limit,
            after_id=after_id,
        )

    @refuses_nul()
    async def inspect_exposures(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        viewpoint: str | None,
        character: str | None = None,
        state: ExposureState | None = None,
        as_of: int | None = None,
        limit: int = inspection.INSPECT_LIMIT_DEFAULT,
        after_id: str | None = None,
    ) -> inspection.ExposurePage:
        """The story's exposures (FR-BELIEF-5,14, FR-ADMIN-5; ``inspect/exposures``; #164,
        #178): what each witness heard and has (``resolved``) or has not yet (``unresolved``)
        decided, an omniscient read (422 ``viewpoint_unresolved`` / 403
        ``omniscient_required``) that never resolves anything. A page by id (``limit``,
        ``after_id``); ``character`` keeps one witness's, ``state`` one effective state as the
        record stood through ``as_of``. 409 ``module_off`` when the story keeps no
        partitions."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)
        return await inspection.inspect_exposures(
            self.db,
            story_id,
            character=character,
            state=state,
            as_of=as_of,
            limit=limit,
            after_id=after_id,
        )

    @refuses_nul()
    async def inspect_external_facts(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        viewpoint: str | None,
        as_of: int | None = None,
        limit: int = external_states.INSPECT_LIMIT_DEFAULT,
        after_id: str | None = None,
    ) -> external_states.ExternalFactPage:
        """The story's snapshotted external facts (FR-ADMIN-5, FR-EXT-2,4;
        ``inspect/external-facts``; #207): each ``external_read`` on the active timeline with
        the facts that cite it, an omniscient read (422 ``viewpoint_unresolved`` / 403
        ``omniscient_required``) that calls no provider. A page by id (``limit``,
        ``after_id``); ``as_of`` keeps the reads positioned through a turn. No partitions gate:
        a story with no reads answers an empty page."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)
        return await external_states.inspect(
            self.db, story_id, as_of=as_of, limit=limit, after_id=after_id
        )

    # -- the structured projections (FR-STORE-3, FR-RET-6; #137) ---------------------------------

    @refuses_nul()
    async def scene(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        as_of: int | None = None,
        viewpoint: str | None = None,
    ) -> structured_projections.SceneView:
        """The scene as of turn ``as_of`` (default the head; 422 beyond it): the player
        character's location and the entities present there, for ``viewpoint`` (or
        ``ctx.viewpoint``, else the story's default output viewpoint; 422
        ``viewpoint_unresolved`` when none resolves). A character viewpoint is not shown an
        entity placed by a fact it may not read."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        async with self.db.connect() as conn:
            return await structured_projections.scene_view(
                conn, story_id, as_of=as_of, viewpoint=ctx.viewpoint
            )

    @refuses_nul()
    async def entity_profile(
        self,
        ctx: RequestContext,
        story_id: str,
        entity_id: str,
        *,
        as_of: int | None = None,
        viewpoint: str | None = None,
    ) -> structured_projections.ProfileView:
        """``entity_id``'s standing profile as of turn ``as_of`` (FR-RET-6): its
        relationships in both directions, where it is and what it holds, for ``viewpoint`` as
        ``scene`` resolves it. 404 ``not_found`` for an entity that is not the story's."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        async with self.db.connect() as conn:
            return await structured_projections.profile_view(
                conn, story_id, entity_id, as_of=as_of, viewpoint=ctx.viewpoint
            )

    # -- retrieval (FR-RET-2..7; #141) ----------------------------------------------------------

    @refuses_nul()
    async def retrieve(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        q: str,
        viewpoint: str | None = None,
        as_of: int | None = None,
        actor_character_id: str | None = None,
        include_quarantined: bool = False,
    ) -> retrieval_pipeline.RetrievalResult:
        """What a structured render's context would retrieve for ``q`` asked by
        ``actor_character_id`` (default the player) just after turn ``as_of`` (default the
        head), for debugging: the located episodes and assessments, the ranked memories with
        their scores, the profiles and canon, the assembled context and the per-stage timings.
        ``omniscient`` only (403 ``omniscient_required`` for a character viewpoint: it shows
        ranking over private records). A read: no operation, no memory touched. A story whose
        ``episodic`` module is off answers an empty result (``skipped: ["episodic"]``). A
        quarantined memory (#145) is never retrieved unless ``include_quarantined``."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        embedder = self.models.embeddings
        async with self.db.connect() as conn:
            return await retrieval_pipeline.read_retrieve(
                conn,
                story_id,
                q=q,
                viewpoint=ctx.viewpoint,
                as_of=as_of,
                actor_character_id=actor_character_id,
                embed=embedder.query_embedder(),
                embed_batch=embedder.batch_embedder(),
                lexical=lexical_backend(self.settings.lexical_backend),
                include_quarantined=include_quarantined,
            )

    # -- the predicate registry (FR-PROP-3,4; #131) ---------------------------------------------

    @library_only("lifecycle: the REST app runs it at start-up")
    async def sync_vocabulary(self) -> int:
        """Re-sync the core vocabulary's rows from ``vocabulary`` (new predicates and doc
        changes reach an existing deployment); answers how many rows changed."""
        return await predicate_registry.sync_core(self.db)

    @refuses_nul()
    async def list_predicates(
        self, ctx: RequestContext, story_id: str
    ) -> predicate_registry.PredicateList:
        """The story's predicate registry: the core vocabulary, its author and auto predicates
        with their pending proposals, and its implication rules."""
        return await predicate_registry.list_predicates(self.db, story_id)

    async def approve_predicate(
        self,
        ctx: RequestContext,
        story_id: str,
        predicate_id: str,
        request: predicate_registry.ApproveRequest,
    ) -> predicate_registry.Decision:
        """Apply the predicate's pending strengthening proposal (or the fields
        ``request.changes`` names): an interpretive configuration change. The answer reports
        the story's propositions the new semantics would flag; none is changed."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> predicate_registry.Decision:
            await self.check_expected_revision(ctx, story_id)
            return await predicate_registry.approve(
                self.db, story_id, predicate_id, request.changes, principal=principal
            )

        return await self._keyed(
            ctx,
            "approve_predicate",
            run,
            story_id=story_id,
            material={"story_id": story_id, "predicate_id": predicate_id, "body": _body(request)},
        )

    async def reject_predicate(
        self, ctx: RequestContext, story_id: str, predicate_id: str
    ) -> predicate_registry.Decision:
        """Close the predicate's pending proposal unapplied."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> predicate_registry.Decision:
            await self.check_expected_revision(ctx, story_id)
            return await predicate_registry.reject(
                self.db, story_id, predicate_id, principal=principal
            )

        return await self._keyed(
            ctx,
            "reject_predicate",
            run,
            story_id=story_id,
            material={"story_id": story_id, "predicate_id": predicate_id},
        )

    @refuses_nul()
    async def custom_instructions(
        self, ctx: RequestContext, story_id: str
    ) -> story_texts.CustomInstructions:
        """The story's custom instructions (``""`` when never set), with its revision."""
        return await story_texts.read_custom_instructions(self.db, story_id)

    async def set_custom_instructions(
        self, ctx: RequestContext, story_id: str, request: story_texts.CustomInstructionsRequest
    ) -> story_texts.CustomInstructions:
        """Replace the story's custom instructions (``""`` clears them), under the same rules
        as ``set_pinned_memories``. Instructions are guidance, never facts."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> story_texts.CustomInstructions:
            return await _metered(
                ctx,
                lambda: story_texts.set_custom_instructions(
                    self.db,
                    story_id,
                    request,
                    principal=principal,
                    gate=self._text_gate(ctx, story_id, EntryPoint.CUSTOM_INSTRUCTIONS),
                    idempotency_key=ctx.idempotency_key,
                    expected_revision=ctx.expected_revision,
                ),
            )

        return await self._keyed(
            ctx,
            "set_custom_instructions",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    def _text_gate(
        self, ctx: RequestContext, story_id: str, entry_point: EntryPoint
    ) -> story_texts.Gate:
        async def gate(texts: Sequence[tuple[str, str]]) -> None:
            await self.gate_input(
                ctx, story_id, entry_point, [GateText(locator, text) for locator, text in texts]
            )

        return gate

    @refuses_nul()
    async def story_settings(
        self, ctx: RequestContext, story_id: str
    ) -> tuple[StorySettings, policy_store.StoryGuardrails]:
        """The story's settings (defaults filled in) and its guardrails: effective policies
        with their kind and source, inactive ones, and the model calls they add (FR-GUARD-9).
        A policy whose text a pending catalog-scope erasure reaches is a ``WithheldPolicy`` (no
        name, message or rule) until it has been reapplied (#447, ADR-161)."""
        story = await stories.get_story(self.db, story_id)
        guardrails = await policy_store.story_guardrails(self.db, story_id)
        if (block := await self._catalog_block()) is not None:
            guardrails = guardrails.withholding(block.records(catalog_block.POLICIES))
        return StorySettings.from_row(story.settings), guardrails

    @library_only("served as `effective_budget` in `GET`/`PATCH /stories/{id}/settings`")
    @refuses_nul()
    async def effective_budget(self, ctx: RequestContext, story_id: str) -> EffectiveBudget:
        """The turn budget the story's next turn would plan with (#69), from its effective
        configuration's ``budgets`` (#113): the call cap and where it comes from (``story``: its
        overrides, ``profile``: its profile's version, ``deployment``: the deployment's
        ``profile_defaults``, or ``formula`` when the cap is ``null``), the turn deadline, the
        guardrail calls G it reserves (the input check of a turn whose actor has no
        character-scoped input policy) and the safety minimum: ``1 + G`` for Lite, ``1 + B + C +
        G`` for a structured story (#156: its render's extraction and its composed message's
        detection, ``core.profiles.reservation``), ``+ O`` for one whose turns may be staged
        (#214: a bound synchronous write-capable provider; the formula's cap counts O too)."""
        concurrency = await turn_gate.read_concurrency(self.db, story_id)
        guardrails = await policy_store.story_guardrails(self.db, story_id)
        reserved = {
            GUARDRAIL_INPUT: guardrails.calls_input,
            GUARDRAIL_OUTPUT: guardrails.calls_output,
        }
        outcome = 0
        if concurrency.configuration is not None:
            async with self.db.connect() as conn:
                synchronous = await core_providers.synchronous_bound(conn, story_id)
            outcome = outcome_calls(
                concurrency.configuration.settings,
                synchronous=synchronous,
                guardrail_output=guardrails.calls_output,
            )
        cap, source = effective_max_calls(
            concurrency.max_model_calls_per_turn, None, sum(reserved.values())
        )
        if concurrency.max_model_calls_per_turn is not None:
            source = concurrency.calls_source
        else:
            cap += outcome
        return EffectiveBudget(
            max_model_calls_per_turn=cap,
            source=source,
            turn_deadline=concurrency.turn_deadline,
            reserved=reserved,
            minimum_required=(
                1 + sum(reserved.values())
                if concurrency.configuration is None
                else safety_minimum(
                    concurrency.configuration.settings,
                    guardrail_input=guardrails.calls_input,
                    guardrail_output=guardrails.calls_output,
                    outcome=outcome,
                )
            ),
        )

    async def update_story_settings(
        self, ctx: RequestContext, story_id: str, patch: Mapping[str, Any]
    ) -> settings_store.StorySettingsWrite:
        """Change the story's settings (``PATCH /stories/{id}/settings``, FR-CONC-5,15): a JSON
        merge patch over ``StorySettings`` (``null`` resets a setting to its default; an
        unknown key is 422; the default viewpoint must be a cast member, never
        ``omniscient``), plus an optional ``policies`` list that upserts the story's own
        policies (refused whole with 422 ``cannot_relax`` before anything is written if any
        item relaxes). Prospective: the next request runs under the new settings, a turn
        already running keeps its own. Each write moves the story's ``config_revision``."""
        principal = self.require_principal(ctx)
        body = dict(patch)
        items: list[StoryPolicyItem] | None = None
        if "policies" in body:
            items = _policy_items(body.pop("policies"))
            for index, item in enumerate(items):
                policy_admin.refuse_relaxing(item.effect, field=f"body.policies[{index}].effect")
        settings_store.check_keys(body)

        async def run(ctx: RequestContext) -> settings_store.StorySettingsWrite:
            await self.check_expected_revision(ctx, story_id)
            write = await settings_store.update_story_settings(
                self.db, story_id, body, principal=principal
            )
            if items is not None:
                policies = await policy_admin.set_story_policies(
                    self.db, story_id, items, principal=principal
                )
                write = dataclasses.replace(
                    write,
                    config_revision=max(write.config_revision, policies.config_revision),
                    changed=write.changed or policies.changed,
                )
            return write

        material: dict[str, Any] = {"story_id": story_id, "body": body}
        if items is not None:
            material["policies"] = [_body(item) for item in items]
        return await self._keyed(
            ctx, "update_story_settings", run, story_id=story_id, material=material
        )

    # -- a story's rating (FR-RATE-6,7; #118) ---------------------------------------------------

    async def set_content_rating(
        self, ctx: RequestContext, story_id: str, request: rating_change.RatingChangeRequest
    ) -> rating_change.RatingChange:
        """Change the story's content rating. A target whose effective guardrails are a subset
        of the current rating's (relaxing, FR-RATE-6) applies at once as an interpretive
        configuration change (``RatingApplied``; naming the current rating changes nothing).
        Any other target (tightening, FR-RATE-7) pauses the story and starts a background
        check of its whole active history against the target's effective policies
        (``RatingCheckStarted``, REST 202): read it with ``get_rating_check``; the story
        resumes when it ends, with the target rating only if every record passed. 404, 409
        ``story_archived`` / ``story_paused`` / ``revision_conflict``, 422 ``rating_retired``."""
        principal = self.require_principal(ctx)

        async def start_job(conn: Any) -> str:
            return await job_queue.enqueue(
                conn, rating_check_job.RATING_CHECK_KIND, rating_check_job.RatingCheckPayload()
            )

        async def run(ctx: RequestContext) -> rating_change.RatingChange:
            await self.check_expected_revision(ctx, story_id)
            return await rating_change.change_rating(
                self.db, story_id, request, principal=principal, start_job=start_job
            )

        return await self._keyed(
            ctx,
            "set_content_rating",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    @refuses_nul()
    async def get_rating_check(
        self, ctx: RequestContext, story_id: str, job_id: str
    ) -> rating_change.RatingCheckView:
        """A tightening's check (FR-RATE-7): its status (``checking``, ``applied``,
        ``refused``, ``failed``), progress, who started it and the target; once refused, every
        violation by position and policy (never the text). 404 for an unknown story or a job
        that is not one of its checks."""
        return await rating_change.get_check(self.db, story_id, job_id)

    @refuses_nul()
    async def get_story(
        self, ctx: RequestContext, story_id: str, *, viewpoint: str | None = None
    ) -> stories.StoryView:
        """The story and its cast. True ages only when the read names ``omniscient``
        (FR-CAT-12); a named viewpoint that is not ``omniscient`` or ``character:<id>`` of the
        cast is 422 ``viewpoint_unresolved``. With none named the read is character-safe."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        story = await stories.get_story(self.db, story_id, omniscient=False)
        async with self.db.connect() as conn:
            checks = await support_check.pending(conn, story_id)
        if ctx.viewpoint is None:
            return _with_checks(story, checks, omniscient=False)
        resolved = resolve_viewpoint(
            ctx.viewpoint,
            actor_character_id=None,
            story_default=None,
            cast_ids={c.id for c in story.characters},
            field="query.viewpoint",
        )
        if not is_omniscient(resolved):
            return _with_checks(story, checks, omniscient=False)
        found = await stories.get_story(self.db, story_id, omniscient=True)
        return _with_checks(found, checks, omniscient=True)

    @library_only("served as `undo_available`/`dormant_chains` in `GET /stories/{id}`")
    @refuses_nul()
    async def undo_state(self, ctx: RequestContext, story_id: str) -> timeline.UndoState:
        """Whether the story's latest truncation can be undone, and the discarded tails that
        have newer turns over them (``GET /stories/{id}``, #65)."""
        return await timeline.undo_state(self.db, story_id)

    async def truncate(
        self, ctx: RequestContext, story_id: str, request: timeline.TruncateRequest
    ) -> timeline.Truncation:
        """Discard everything positioned after ``request.to_turn`` (FR-STORE-10): membership
        only, nothing deleted; a turn generating meanwhile abandons with ``timeline_changed``
        and queued turns fail with it."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> timeline.Truncation:
            return await timeline.truncate(
                self.db,
                story_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "truncate",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    async def _reactivation_guard(
        self,
        ctx: RequestContext,
        edit: reactivation.Edit,
        story_id: str,
        request: BaseModel,
        principal: str,
    ) -> rating_change.RatingCheckStarted | None:
        """#120's guard at the outer entry of an edit that makes turns active again: ``None``
        when none of them lacks a policy now in effect (the edit runs), otherwise the started
        check (the story is paused, and the job applies the edit if every turn passes)."""

        async def start_job(conn: Any, then: reactivation.Continuation) -> str:
            return await job_queue.enqueue(
                conn,
                rating_check_job.RATING_CHECK_KIND,
                rating_check_job.RatingCheckPayload(then=then),
            )

        return await reactivation.guard(
            self.db,
            reactivation.Continuation(
                operation=edit,
                story_id=story_id,
                args=request.model_dump(mode="json", exclude_none=True),
                principal=principal,
            ),
            start_job=start_job,
            expected_revision=ctx.expected_revision,
        )

    async def untruncate(
        self,
        ctx: RequestContext,
        story_id: str,
        request: timeline.UntruncateRequest | None = None,
    ) -> timeline.Untruncation | rating_change.RatingCheckStarted:
        """Revert the most recent truncation (FR-STORE-18, LIFO): 409 ``nothing_to_undo``
        without one; a swap (#66) when newer turns were written over it. When a turn it would
        reactivate lacks a guardrail policy now in effect (FR-RATE-7, #120), the story pauses
        and those turns are checked first (``RatingCheckStarted``, REST 202: read it with
        ``get_rating_check``); the undo is applied only if they all pass."""
        principal = self.require_principal(ctx)
        request = request or timeline.UntruncateRequest()

        async def run(
            ctx: RequestContext,
        ) -> timeline.Untruncation | rating_change.RatingCheckStarted:
            started = await self._reactivation_guard(
                ctx, reactivation.Edit.UNTRUNCATE, story_id, request, principal
            )
            if started is not None:
                return started
            return await timeline.untruncate(
                self.db,
                story_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "untruncate",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    async def prune_story(
        self, ctx: RequestContext, story_id: str, request: core_prune.PruneRequest
    ) -> core_prune.PruneOutcome:
        """Manual pruning of the story's discarded tails and dormant continuations (FR-STORE-
        19,32; #247): the report without ``ignore_warnings``, else the deletion in one control
        operation that moves the revision (an in-flight turn rebases). 409 ``story_archived``,
        ``story_paused``; 422 ``prune_target_unknown``, ``prune_target_ineligible``."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> core_prune.PruneOutcome:
            return await core_prune.prune(self.db, story_id, request, principal=principal)

        return await self._keyed(
            ctx,
            "prune_story",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
            keep=lambda found: found.applied,
        )

    async def export_story(self, ctx: RequestContext, story_id: str) -> bundles.ExportStarted:
        """Export the story as a bundle (FR-STORE-7, FR-ADMIN-4; #249): a background job
        (REST 202) reads it at one revision and writes the archive; poll ``export_status``.
        404 for an unknown story."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> bundles.ExportStarted:
            async with self.db.begin() as conn:
                bundle_id = await bundles.start(conn, story_id, principal=principal)
                await story_export_job.enqueue(conn, bundle_id)
                revision = await conn.scalar(
                    select(stories_table.c.timeline_revision).where(stories_table.c.id == story_id)
                )
            return bundles.ExportStarted(bundle_id, story_id, timeline_revision=int(revision or 0))

        return await self._keyed(ctx, "export_story", run, material={"story_id": story_id})

    async def import_story(
        self, ctx: RequestContext, data: bytes, metadata: import_job.ImportMetadata
    ) -> import_job.ImportStarted | import_job.ImportImpact:
        """Import a story bundle as a new story (FR-STORE-7, FR-ADMIN-4; #250, #251): the
        upload, its manifest, its format, the rating and the profile are checked up front
        (413 ``bundle_too_large``, 422 ``corrupt_bundle`` / ``unsupported_format_version`` /
        ``rating_required``), then the story is created ``importing`` and a background job
        inserts the bundle, runs the import gates and makes it ready (REST 202, ``Location`` the
        import's status). An impact report that warns, without ``ignore_warnings``, is answered
        instead and nothing is created (REST 200 ``{applied: false, impact}``). A refusal
        leaves nothing. Keyed per deployment: the request hash covers the archive's SHA-256 and
        the metadata."""
        principal = self.require_principal(ctx)
        digest = hashlib.sha256(data).hexdigest()
        self._configure_import()
        facts = await self._runtime_facts()

        async def impact_of(
            conn: AsyncConnection,
            manifest: Mapping[str, Any],
            profile_id: str,
            metadata: import_job.ImportMetadata,
        ) -> Any:
            return await import_job.import_impact(conn, manifest, profile_id, metadata, facts)

        async def run(_: RequestContext) -> import_job.ImportStarted | import_job.ImportImpact:
            found = await import_job.start_import(
                self.db,
                data,
                metadata,
                principal=principal,
                directory=self.settings.bundle_dir,
                enqueue=story_import_job.enqueue,
                impact=impact_of,
            )
            async with self.db.connect() as conn:
                revision = await profiles.config_revision(conn)
            return dataclasses.replace(found, config_revision=revision)

        return await self._keyed(
            ctx,
            "import_story",
            run,
            material={"sha256": digest, **metadata.model_dump(mode="json")},
        )

    @refuses_nul()
    async def import_status(self, ctx: RequestContext, job_id: str) -> import_job.ImportJob:
        """An import's state (#250): its status, story, stage and progress, and the error and
        report that ended it; 404 ``job_not_found``."""
        return await import_job.status(self.db, job_id)

    def _configure_import(self) -> None:
        """#250: what the import job needs of this Engine (its media store, the embed job, the
        bundle directory) and #251's gates (the erasure key, the summary compressor, the blob
        collector, the Model Access Layer)."""

        async def embed(conn: AsyncConnection, story_id: str) -> None:
            # #705: the imported story's active memories get vectors in the background;
            # retrieval is lexical-only until then.
            await reembed_job.schedule(conn, reembed_job.EMBED, story_id)

        async def collect(checksum: str) -> bool:
            return await media_sweep.collect_blob(self.db, self.media, checksum)

        import_job.configure(
            import_job.ImportServices(
                blobs=self._blob_put,
                after=embed,
                directory=self.settings.bundle_dir,
                extra={
                    "config_key": None
                    if self.settings.config_key is None
                    else self.settings.config_key.get_secret_value(),
                    "compressor": self.ports.summary_compressor,
                    "collect": collect,
                    "models": self.models,
                    "media": self.media,
                },
            )
        )

    @refuses_nul()
    async def export_status(self, ctx: RequestContext, job_id: str) -> bundles.ExportJob:
        """An export's state (#249); 404 ``job_not_found``."""
        return await bundles.status(self.db, job_id)

    @refuses_nul()
    async def open_export_bundle(self, ctx: RequestContext, job_id: str) -> bundles.Bundle:
        """A ready export's archive (#249): 409 ``export_not_ready``, 410 ``export_expired``."""
        return await bundles.bundle(self.db, job_id)

    @refuses_nul()
    async def list_prune_runs(self, ctx: RequestContext, story_id: str) -> core_prune.PruneRuns:
        """Every pruning of the story, manual or by its policy, newest first (#248)."""
        return await core_prune.list_prune_runs(self.db, story_id)

    async def swap(
        self, ctx: RequestContext, story_id: str, request: variants.SwapRequest
    ) -> timeline.Swapped | rating_change.RatingCheckStarted:
        """Make the chain ``request.to_variant_chain`` active and the current continuation
        dormant (FR-STORE-18,28; #66): membership only, reversible by swapping back. Swapping to
        the active chain writes nothing; 409 ``unknown_chain`` for a chain that is not one.
        When a turn it would activate lacks a guardrail policy now in effect (FR-RATE-7, #120),
        those turns are checked first (``RatingCheckStarted``, REST 202), as for
        ``untruncate``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> timeline.Swapped | rating_change.RatingCheckStarted:
            started = await self._reactivation_guard(
                ctx, reactivation.Edit.SWAP, story_id, request, principal
            )
            if started is not None:
                return started
            return await timeline.swap(
                self.db,
                story_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "swap",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    async def fork(
        self, ctx: RequestContext, story_id: str, request: fork.ForkRequest
    ) -> fork.Forked | rating_change.RatingCheckStarted:
        """Copy the story's corrected history through ``request.at_turn`` (along
        ``request.variant_chain``) into a new, independent story (FR-STORE-15, FR-CONC-10; #67).
        Keyed per deployment, like story creation; the expected revision is the source's. A
        dormant continuation promoted into the fork whose turns lack a guardrail policy now in
        effect (FR-RATE-7, #120) is checked first (``RatingCheckStarted``, REST 202; the source
        is paused): the fork is created by the check, as its ``outcome``, only if they pass."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> fork.Forked | rating_change.RatingCheckStarted:
            if request.variant_chain is not None:
                started = await self._reactivation_guard(
                    ctx, reactivation.Edit.FORK, story_id, request, principal
                )
                if started is not None:
                    return started
            return await fork.fork(
                self.db,
                story_id,
                request,
                principal=principal,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx, "fork", run, material={"story_id": story_id, "body": _body(request)}
        )

    @refuses_nul()
    async def variants(self, ctx: RequestContext, story_id: str) -> list[variants.Chain]:
        """The story's variant chains (``GET /stories/{id}/variants``, #66); a chain that is
        not active says whether making it active would first check its turns
        (``requires_check``, #120)."""
        return await reactivation.chains(self.db, story_id)

    async def regenerate(
        self,
        ctx: RequestContext,
        story_id: str,
        request: RegenerateRequest | None = None,
        *,
        output_viewpoint: str | None = None,
    ) -> RegenerateResult | directed.DirectedPending:
        """Play the latest turn again as a new variant from its recorded input (FR-STORE-12,
        #66); the old variant goes dormant in the same commit and can be swapped back. The
        input is re-gated (#56); a busy story is 423 ``story_busy``; queued turns fail with
        ``timeline_changed``. Omitted overrides reuse the recorded render set, viewpoint and
        generation settings. A structured story's regenerate (#154) reverts what the replaced
        variant committed and reopens the thunks it resolved.

        #241 (FR-COMMIT-12): ``request.directive`` directs the outcome. It is gated (422
        ``guardrail_violation``; #244: on a Lite story it is a nudge for this regeneration
        only, with no binding and no reconciliation), and parsed; a binding of an open question is
        reconciled with recorded history before anything commits. No conflict: the regeneration
        commits steered to the author's decision. A conflict proceeds as a
        ``directed_resolution`` amendment under ``resolution_mode`` and ``preview``: the answer
        is ``DirectedPending`` (REST 202) and nothing is committed until the session is applied
        (``apply_rewrite`` then plays the directed regeneration); under ``best_effort`` +
        ``apply_directly`` both commit in this call."""
        principal = self.require_principal(ctx)
        request = request or RegenerateRequest()
        ctx = with_requested(ctx, output_viewpoint, request.output_viewpoint)

        async def run(ctx: RequestContext) -> RegenerateResult | directed.DirectedPending:
            await provider_binding.require_bound(self.db, story_id)  # as respond's (#204)
            if request.directive is not None:
                return await self._directed_regenerate(ctx, story_id, request, principal)
            return await self._regenerate(ctx, story_id, request, principal)

        return await self._keyed(
            ctx,
            "regenerate",
            run,
            story_id=story_id,
            material={
                "story_id": story_id,
                "body": _body(request),
                "viewpoint": ctx.viewpoint,
            },
        )

    async def _regenerate(
        self, ctx: RequestContext, story_id: str, request: RegenerateRequest, principal: str
    ) -> RegenerateResult:
        """The regeneration itself (see ``regenerate``)."""

        async def gate(budget: TurnBudget, text: str, actor: str, renders: list[str]) -> InputPass:
            return await self.gate_input(
                ctx,
                story_id,
                EntryPoint.REGENERATE,
                [GateText(lite.INPUT_LOCATOR, text)],
                actor=actor,
                budget=budget,
                reserved=1,
                reserve_output_for=renders,
            )

        if await self._plays_structured(story_id):
            # A structured story's regenerate (#154): the commit boundary reverts what the
            # replaced variant committed.
            return await structured_turn.regenerate(
                self.db,
                self.models,
                ctx,
                story_id,
                request,
                principal=principal,
                gate=gate,
                lexical=lexical_backend(self.settings.lexical_backend),
                providers=self.in_process_providers,
            )
        return await lite.regenerate(
            self.db, self.models, ctx, story_id, request, principal=principal, gate=gate
        )

    async def _directed_regenerate(
        self, ctx: RequestContext, story_id: str, request: RegenerateRequest, principal: str
    ) -> RegenerateResult | directed.DirectedPending:
        """#241: a directed regeneration (see ``regenerate``)."""
        assert request.directive is not None  # noqa: S101 - the caller checked
        await self.gate_input(
            ctx,
            story_id,
            EntryPoint.DIRECTIVE,
            [GateText("body.directive.text", request.directive.text)],
        )
        if not await self._plays_structured(story_id):
            # #244 (FR-LITE-8): under Lite the directive is a nudge for this regeneration only.
            await author_directives.record_directed(
                self.db, story_id, request.directive.text, principal=principal
            )
            token = lite.LITE_NUDGE.set(request.directive.text)
            try:
                replay = request.model_copy(update={"directive": None})
                played = await self._regenerate(ctx, story_id, replay, principal)
            finally:
                lite.LITE_NUDGE.reset(token)
            if {"resolution_mode", "preview"} & request.model_fields_set and isinstance(
                played, RegenerateResult
            ):
                # #699 (FR-LITE-8): Lite keeps no canon, so the modes have nothing to settle.
                from epistrel.orchestrator.lite.schemas import TurnWarning

                played.warnings.append(TurnWarning(kind=LITE_NO_RECONCILIATION))
            return played
        prepared = await directed.prepare(self.db, self.models, story_id, request.directive.text)
        if prepared.conflicting:
            overrides = request.model_dump(
                mode="json", exclude={"directive", "resolution_mode", "preview"}, exclude_none=True
            )
            held: dict[str, Any] = {}
            written = await rewrite_session.open_directed(
                self.db,
                self.models,
                story_id,
                directed.conflict_document(prepared, overrides),
                resolution_mode=request.resolution_mode,
                preview=request.preview,
                principal=principal,
                run=self._held_run(ctx, story_id, request, principal, prepared, held),
            )
            if written.apply is None:
                session = await self._hold_render(
                    ctx, story_id, request, principal, prepared, written
                )
                async with self.db.connect() as conn:
                    head = await directed.head_variant(conn, story_id)
                return directed.DirectedPending(
                    rewrite_session=session,
                    previous_variant=head,
                    timeline_revision=written.timeline_revision,
                    warnings=list(prepared.warnings),
                )
            await directed.record(self.db, story_id, prepared, principal=principal)
            found: RegenerateResult = held["result"]
            return found
        replay = request.model_copy(update={"directive": None})
        with directed.directing(prepared):
            result = await self._regenerate(ctx, story_id, replay, principal)
        await directed.record(self.db, story_id, prepared, principal=principal)
        return result

    async def _model_secrets(self, db: AsyncEngine) -> tuple[str, ...]:
        """#704: the stored model API keys, decrypted (the export's secret scan)."""
        from epistrel.core.tables import model_config

        found: list[str] = []
        async with db.connect() as conn:
            rows = await conn.execute(
                select(model_config.c.purpose, model_config.c.api_key_ciphertext).where(
                    model_config.c.api_key_ciphertext.is_not(None)
                )
            )
            for row in rows:
                try:
                    found.append(
                        self.models.keybox.decrypt(
                            str(row.api_key_ciphertext), purpose=str(row.purpose)
                        ).get_secret_value()
                    )
                except Exception:  # an undecryptable key is not scannable: skip it
                    logger.debug("export secret scan skipped an undecryptable key")
                    continue
        return tuple(found)

    def _blob_put(self, sha256: str, data: bytes) -> None:
        """#705: an imported media blob written under its (verified) checksum: staged, then
        moved into place (kept when the store has it already)."""
        staged = self.media.staging_path(new_ulid())
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(data)
        if not self.media.put(staged, sha256):
            staged.unlink(missing_ok=True)

    def _blob_bytes(self, sha256: str) -> bytes:
        """#704: a media blob's bytes, for an export's ``media/<sha256>`` member."""
        handle = self.media.open(sha256)
        try:
            return handle.read()
        finally:
            handle.close()

    async def _hold_render(
        self,
        ctx: RequestContext,
        story_id: str,
        request: RegenerateRequest,
        principal: str,
        prepared: directed.Directed,
        written: rewrite_api.RewriteWrite,
    ) -> rewrite_api.RewriteSession:
        """#718 (FR-COMMIT-12): the variant of a held directed regeneration, rendered now. The
        regeneration plays up to its commit, which is withdrawn (``directed.capture``: nothing is
        written, the revision does not move); the composed reply and the answers the play's
        model calls got are held on the session (``held_render``), and the apply replays them.
        A play that fails cancels the session and the error is the call's."""
        replay = request.model_copy(update={"directive": None})
        calls = HeldCalls()
        session_id = written.session.id
        token = directed.HELD.set(directed.capture)
        call = idempotency.current_call()
        try:
            with held_models.holding(calls), directed.directing(prepared):
                await self._regenerate(ctx, story_id, replay, principal)
        except directed.HeldRenderCaptured as captured:
            text = captured.text
        except BaseException:
            await rewrite_session.cancel(self.db, story_id, session_id, principal=principal)
            raise
        else:  # pragma: no cover - a structured regenerate always stages ``HELD``
            raise RewriteApplyFailed(
                "the directed regeneration committed without its amendment", {"retryable": False}
            )
        finally:
            directed.HELD.reset(token)
            if call is not None:
                call.result_in_commit = None  # the withdrawn commit stored nothing
        return await rewrite_session.hold_render(
            self.db, story_id, session_id, text, calls.document()
        )

    def _held_run(
        self,
        ctx: RequestContext,
        story_id: str,
        request: RegenerateRequest,
        principal: str,
        prepared: directed.Directed,
        held: dict[str, Any],
        recorded: list[Any] | None = None,
    ) -> rewrite_apply.Run:
        """#712: the commit of a ``directed_resolution`` session's apply: the directed
        regeneration, played with the amendment staged on its turn (``directed.HELD``), so the
        regenerated variant and the amendment commit in one transaction or neither does.
        ``held`` receives the regeneration's result. ``recorded`` (#718): the answers of the
        session's held render, replayed so the variant the author saw is the one that commits
        (a call the story changed under since is made again)."""
        replay = request.model_copy(update={"directive": None})

        async def run(stage: rewrite_apply.Stage) -> tuple[str, int]:
            def staging(op: Any) -> None:
                held["operation_id"] = op.operation_id
                stage(op)

            token = directed.HELD.set(staging)
            calls = HeldCalls(recorded) if recorded is not None else None
            call = idempotency.current_call()
            outer = (
                call.keeping_result()
                if call is not None and call.operation != "regenerate"
                else contextlib.nullcontext()
            )
            try:
                with outer, directed.directing(prepared):
                    if calls is None:
                        result = await self._regenerate(ctx, story_id, replay, principal)
                    else:
                        with held_models.holding(calls):
                            result = await self._regenerate(ctx, story_id, replay, principal)
            finally:
                directed.HELD.reset(token)
            if calls is not None:
                held["held_render"] = {"replayed": calls.replayed, "made_again": calls.live}
            if "operation_id" not in held:  # pragma: no cover - a structured regenerate stages
                raise RewriteApplyFailed(
                    "the directed regeneration did not carry its amendment",
                    {"retryable": True},
                )
            held["result"] = result
            return str(held["operation_id"]), int(result.timeline_revision)

        return run

    async def correct(
        self,
        ctx: RequestContext,
        story_id: str,
        request: CorrectRequest,
        *,
        output_viewpoint: str | None = None,
    ) -> RegenerateResult:
        """Replace the story's latest turn with new input (FR-RESP-14; #598, ADR-174): one
        ``turn`` operation that rewinds to before ``request.turn`` and plays
        ``request.player_input`` as its next variant, so a crash leaves the original active.
        The replaced turn becomes a dormant continuation (``swap`` restores it); a confirmed
        external effect of it is not undone, and comes back as ``reconciliation_required``
        (FR-EXT-14). A turn that is not the latest is 409 ``not_latest_turn``, a turn a
        correction wrote 409 ``already_corrected``, both with nothing written; the new turn's
        notices are ``correctable: false``. The replacement is gated (#56); otherwise as
        ``regenerate``: a busy story is 423 ``story_busy`` and queued turns fail with
        ``timeline_changed``."""
        principal = self.require_principal(ctx)
        ctx = with_requested(ctx, output_viewpoint, request.output_viewpoint)

        async def gate(budget: TurnBudget, text: str, actor: str, renders: list[str]) -> InputPass:
            return await self.gate_input(
                ctx,
                story_id,
                EntryPoint.CORRECT,
                [GateText(lite.INPUT_LOCATOR, text)],
                actor=actor,
                budget=budget,
                reserved=1,
                reserve_output_for=renders,
            )

        async def run(ctx: RequestContext) -> RegenerateResult:
            await provider_binding.require_bound(self.db, story_id)  # as respond's (#204)
            regenerating = request.regenerating()
            if await self._plays_structured(story_id):
                return await structured_turn.regenerate(
                    self.db,
                    self.models,
                    ctx,
                    story_id,
                    regenerating,
                    principal=principal,
                    gate=gate,
                    lexical=lexical_backend(self.settings.lexical_backend),
                    providers=self.in_process_providers,
                    correction=request,
                )
            return await lite.regenerate(
                self.db,
                self.models,
                ctx,
                story_id,
                regenerating,
                principal=principal,
                gate=gate,
                correction=request,
            )

        return await self._keyed(
            ctx,
            "correct",
            run,
            story_id=story_id,
            material={
                "story_id": story_id,
                "body": _body(request),
                "viewpoint": ctx.viewpoint,
            },
        )

    @refuses_nul()
    async def list_stories(
        self,
        ctx: RequestContext,
        *,
        status: StoryStatus | None = None,
        owner: str | None = None,
        relation: str | Sequence[str] = (),
        engine_profile: str | None = None,
        engine_profile_version: int | None = None,
    ) -> list[stories.StoryView]:
        """Every story, newest first, each with its ``engine_profile`` ``{id, version,
        pinned}``, unless the request filters: by ``status``, by ``owner`` (a principal), by
        ``relation`` (each ``name:principal``, or ``name:`` for any principal; repeated filters
        all hold), or by ``engine_profile`` (the stories running under it at any version, or
        only at ``engine_profile_version``, which needs ``engine_profile``; #527). Owners and
        relations narrow a list only when asked (FR-AUTH-8). A story the erasure reconciler
        holds blocked is listed with its status but without its name and settings until the
        reapply settles it (#348): every call naming it is refused, and the list must not serve
        what the erasure removes."""
        if not self._erasure_marked:
            await self._mark_erasures()
        found = await stories.list_stories(
            self.db,
            status=status,
            owner=ownership.owner_filter(owner),
            relations=[ownership.parse_relation_filter(value) for value in relation],
            engine_profile=engine_profile,
            engine_profile_version=engine_profile_version,
        )
        return [
            dataclasses.replace(story, name=None, settings={})
            if story.status is StoryStatus.BLOCKED_BY_ERASURE
            else story
            for story in found
        ]

    async def archive_story(self, ctx: RequestContext, story_id: str) -> stories.StatusChange:
        """Make the story read-only; idempotent; 423 while a turn is in flight."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> stories.StatusChange:
            await self.check_expected_revision(ctx, story_id)
            return await stories.archive_story(self.db, story_id, principal=principal)

        return await self._keyed(
            ctx, "archive_story", run, story_id=story_id, material={"story_id": story_id}
        )

    async def unarchive_story(self, ctx: RequestContext, story_id: str) -> stories.StatusChange:
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> stories.StatusChange:
            await self.check_expected_revision(ctx, story_id)
            return await stories.unarchive_story(self.db, story_id, principal=principal)

        return await self._keyed(
            ctx, "unarchive_story", run, story_id=story_id, material={"story_id": story_id}
        )

    async def delete_story(self, ctx: RequestContext, story_id: str) -> stories.DeletedStory:
        """Remove every row of the story and nothing else; returns rows removed per table.

        Keyed per deployment (the story's own keys go with it)."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> stories.DeletedStory:
            # The core check, not the gated method: a story blocked by the erasure reconciler
            # may still be deleted (#125); one being imported may not (#250).
            async with self.db.connect() as conn:
                status = await conn.scalar(
                    select(stories_table.c.status).where(stories_table.c.id == story_id)
                )
                await story_importing.refuse(conn, story_id, status)
            await check_expected_revision(self.db, story_id, ctx.expected_revision)
            removed = await stories.delete_story(self.db, story_id, principal=principal)
            return stories.DeletedStory(removed)

        return await self._keyed(ctx, "delete_story", run, material={"story_id": story_id})

    # -- a story's characters: ad hoc and promoted (FR-CAT-7,8; #114) ----------------------------

    async def add_story_character(
        self, ctx: RequestContext, story_id: str, request: stories.AdHocCharacter
    ) -> stories.StoryCharacterAdded:
        """Add a character to a running story (FR-CAT-7): story-scoped, never a catalog entry,
        never a player, with its required true age (FR-CAT-12). 404 for an unknown story; 422
        ``cast_max`` for a full cast (the story already holds the deployment's
        ``max_story_cast`` full characters, FR-MULTI-12), a name the story has, or an image that
        is not a live image asset; 409 ``story_archived``; 409 ``revision_conflict`` for a stale
        expected revision; 423 ``story_busy`` while a turn is in flight; then the definition
        passes the input gate, checked with the new character's age in the cast (422
        ``guardrail_violation``). The addition bumps the revision (FR-CONC-1), as a
        story-text edit does: the cast is part of every Lite prompt."""
        principal = self.require_principal(ctx)

        async def gate(texts: Sequence[tuple[str, str]]) -> None:
            context = await policy_store.guard_context(self.db, story_id)
            joining = CastMember(
                character_id="new:0",
                ordinal=max((m.ordinal for m in context.cast), default=-1) + 1,
                true_age=request.true_age,
            )
            context = dataclasses.replace(context, cast=(*context.cast, joining))
            deadline_s = (await turn_gate.read_concurrency(self.db, story_id)).turn_deadline
            await input_gate.enforce_input(
                self.db,
                self.models,
                context,
                [GateText(locator, text) for locator, text in texts],
                entry_point=EntryPoint.STORY_CHARACTER,
                principal=principal,
                story_id=story_id,
                deadline_s=deadline_s,
            )

        async def run(ctx: RequestContext) -> stories.StoryCharacterAdded:
            return await stories.add_story_character(
                self.db,
                story_id,
                request,
                principal=principal,
                gate=gate,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "add_story_character",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    async def set_participation(
        self,
        ctx: RequestContext,
        story_id: str,
        character_id: str,
        request: stories.ParticipationSpec,
    ) -> stories.ParticipationSet:
        """Set a story character's participation role, ``{role, fixed}`` (FR-MULTI-7; #176): a
        prospective story configuration write that moves the story's ``config_revision`` and
        records a ``config_changes`` row. 404 for an unknown story or a character not in it;
        422 ``is_player`` for the player's character; 409 ``story_archived``. Answers the
        character as a read lists it."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> stories.ParticipationSet:
            return await stories.set_participation(
                self.db, story_id, character_id, request, principal=principal
            )

        return await self._keyed(
            ctx,
            "set_participation",
            run,
            story_id=story_id,
            material={"story_id": story_id, "character_id": character_id, "body": _body(request)},
        )

    async def bench_character(
        self,
        ctx: RequestContext,
        story_id: str,
        character_id: str,
        request: stories.BenchRequest | None = None,
    ) -> stories.BenchChanged:
        """Bench a story character (FR-MULTI-13; #831): it keeps its partition and memories,
        takes no part in any turn and does not count toward ``max_story_cast``; benched
        ``sequestered`` (the default ``mode``), it perceives nothing. An inter-turn slot
        operation that bumps the timeline revision. 404 for an unknown story or character; 409
        ``story_archived``; 409 ``revision_conflict``; 423 ``story_busy`` while a turn is in
        flight; 422 ``validation_error`` (``player_not_benchable``); 409
        ``already_benched``. Benched ``present`` (FR-MULTI-14; #832), it stays in the scene and
        perceives what happens where it is, but never speaks. Answers the character as a read
        lists it, with its ``bench``."""
        principal = self.require_principal(ctx)
        body = request if request is not None else stories.BenchRequest()

        async def run(ctx: RequestContext) -> stories.BenchChanged:
            return await stories.bench_character(
                self.db,
                story_id,
                character_id,
                body,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "bench_character",
            run,
            story_id=story_id,
            material={"story_id": story_id, "character_id": character_id, "body": _body(body)},
        )

    async def set_bench_mode(
        self,
        ctx: RequestContext,
        story_id: str,
        character_id: str,
        request: stories.BenchModeRequest,
    ) -> stories.BenchChanged:
        """Switch a benched character's mode between ``sequestered`` and ``present``
        (FR-MULTI-14; #832), from the next turn on: an inter-turn slot operation recording
        ``character_bench_mode_changed``. The mode it has already is a no-op (no event, no
        revision change). 404; 409 ``story_archived``; 423 ``story_busy``; 409 ``not_benched``.
        Answers the character as a read lists it, with its ``bench``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> stories.BenchChanged:
            return await stories.set_bench_mode(
                self.db,
                story_id,
                character_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "set_bench_mode",
            run,
            story_id=story_id,
            material={"story_id": story_id, "character_id": character_id, "body": _body(request)},
        )

    async def reactivate_character(
        self, ctx: RequestContext, story_id: str, character_id: str
    ) -> stories.BenchChanged:
        """Reactivate a benched story character (FR-MULTI-13; #831): its participation role is
        restored from its bench. 404; 409 ``story_archived``; 409 ``revision_conflict``; 423
        ``story_busy``; 422 ``cast_max`` when the active cast is full; 409 ``not_benched``.
        Answers the character as a read lists it."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> stories.BenchChanged:
            return await stories.reactivate_character(
                self.db,
                story_id,
                character_id,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "reactivate_character",
            run,
            story_id=story_id,
            material={"story_id": story_id, "character_id": character_id},
        )

    # -- the world clock (FR-CLOCK-1,5,13; #193) ----------------------------------------------

    @refuses_nul()
    async def get_clock(self, ctx: RequestContext, story_id: str) -> clock_service.ClockView:
        """The story's world clock as it stands (FR-CLOCK-13): its offset in minutes from the
        story's start and its display (``+HHh MMm``, then the anchor's known components), its
        partial anchor (#195), the level
        the story runs it at (``off``: inert, ``prompt_only``, ``on``), its mode and its
        settings. 404 for an unknown story."""
        return await clock_service.read_clock(self.db, story_id)

    async def create_place(
        self, ctx: RequestContext, story_id: str, request: places.PlaceSpec
    ) -> places.PlaceCreated:
        """Add a place entity to the story (#943), with no model call: an inter-turn slot
        operation after the head turn that records ``place_defined`` and bumps the revision.
        404 for an unknown story; 409 ``story_archived``, ``story_paused`` or
        ``revision_conflict``; 422 ``validation_error`` (``reason: duplicate``) for a name a
        place or a character of the story has. Answers the new place's id."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> places.PlaceCreated:
            await self.check_expected_revision(ctx, story_id)
            return await places.create_place(
                self.db,
                story_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "create_place",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    async def set_placement(
        self,
        ctx: RequestContext,
        story_id: str,
        character_id: str,
        request: places.PlacementRequest,
    ) -> places.PlacementSet:
        """Place a story character at one of the story's places from the next turn on (#943),
        with no model call: an author ``located_at`` fact written by an inter-turn slot
        operation at the slot's position, so the previous placement is closed from there only.
        404 for an unknown story or a character not in the cast; 422 ``validation_error``
        (``unknown_place``, ``not_a_place``); 409 ``module_off`` for a Lite story,
        ``story_archived``, ``story_paused`` or ``revision_conflict``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> places.PlacementSet:
            await self.check_expected_revision(ctx, story_id)
            return await places.set_placement(
                self.db,
                story_id,
                character_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "set_placement",
            run,
            story_id=story_id,
            material={"story_id": story_id, "character_id": character_id, "body": _body(request)},
        )

    async def advance_clock(
        self, ctx: RequestContext, story_id: str, request: clock_service.ClockAdvanceRequest
    ) -> clock_service.ClockMoved:
        """Move the story's world clock forward between turns, as the consumer (FR-CLOCK-13):
        ``minutes``, or ``to`` an offset from the story's start, in an inter-turn slot after
        the last turn (a truncation to that turn or earlier discards it). Answers the clock
        before and after. 422 ``clock_backward`` for a backward move (nothing is written; use a
        truncation), ``clock_unanchored`` for a time of day ``"HH:MM"`` the anchor cannot
        place; 409 ``module_off`` with the clock off, ``story_archived``, ``story_paused`` or
        ``revision_conflict``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> clock_service.ClockMoved:
            await self.check_expected_revision(ctx, story_id)
            return await clock_service.advance_clock(
                self.db,
                story_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "advance_clock",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    async def update_clock(
        self, ctx: RequestContext, story_id: str, patch: Mapping[str, Any]
    ) -> clock_service.ClockSettingsWrite:
        """Change the world clock's settings (FR-CLOCK-5): ``mode`` (``paced`` or ``manual``),
        ``pacing_table``, ``max_unprompted_skip_minutes``, ``stop_at_due_events``,
        ``time_awareness``, ``bands`` and ``calendar``. A story configuration write: each
        changed setting records one ``config_changes`` row (``state:world_clock.<setting>``;
        ``pacing_table`` prospective, the others interpretive) and the story's
        ``config_revision`` moves by one; a patch that changes nothing writes nothing. 422 for
        an unknown setting, an invalid value or ``mode: external`` (#209); 409
        ``story_archived``."""
        principal = self.require_principal(ctx)
        body = dict(patch)

        async def run(ctx: RequestContext) -> clock_service.ClockSettingsWrite:
            return await clock_service.update_clock(self.db, story_id, body, principal=principal)

        return await self._keyed(
            ctx,
            "update_clock",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": body},
        )

    # -- scheduled events (FR-CLOCK-9,19; #196) -------------------------------------------------

    @refuses_nul()
    async def list_scheduled_events(
        self, ctx: RequestContext, story_id: str, *, viewpoint: str | None = None
    ) -> scheduled_events.ScheduledEventList:
        """The scheduled events ``viewpoint`` holds (FR-CLOCK-9): ``omniscient``, every canon
        event as the story stands (its status, planned offset, owner, participants, place,
        grace and the offset it stopped the clock at); ``character:<id>``, the canon events
        the character participates in and, under per-character partitions, its belief-only
        schedules (labelled ``belief``: they never stop the clock). 422
        ``viewpoint_unresolved``; 404 for an unknown story."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        return await scheduled_events.list_events(self.db, story_id, viewpoint=ctx.viewpoint)

    async def create_scheduled_event(
        self,
        ctx: RequestContext,
        story_id: str,
        request: scheduled_events.ScheduledEventCreate,
    ) -> scheduled_events.ScheduledEventWritten:
        """Create a canon scheduled event between turns (FR-CLOCK-9; REST 201): its name, its
        planned time (an offset, or ``"HH:MM"`` the anchor places), its participants, place
        and owner (``author`` or ``world``), at the next inter-turn slot ``N⁺k``; it is
        ``pending`` and stops the clock once when an advance reaches it with stops on. 422 for
        an unknown participant or place, ``clock_unanchored`` for a time of day the anchor
        cannot place; 409 ``module_off`` with the clock off, ``story_archived``,
        ``story_paused`` or ``revision_conflict``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> scheduled_events.ScheduledEventWritten:
            await self.check_expected_revision(ctx, story_id)
            return await scheduled_events.create_event(
                self.db, story_id, request, principal=principal, idempotency_key=ctx.idempotency_key
            )

        return await self._keyed(
            ctx,
            "create_scheduled_event",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    async def reschedule_scheduled_event(
        self,
        ctx: RequestContext,
        story_id: str,
        event_id: str,
        request: scheduled_events.ScheduledEventReschedule,
    ) -> scheduled_events.ScheduledEventWritten:
        """Reschedule a scheduled event (FR-CLOCK-9,19): it is ``pending`` again at its new
        time and may stop the clock once more, and/or replace the characters it is shared with
        (``shared_owners``, #198; 422 ``viewpoint_unresolved`` for one outside the cast). Only
        its owner, a shared owner, the author or the world may change it; the consumer acts as
        the author. 404 for an unknown event; 422
        (``reason: event_settled``) for a cancelled or completed one; 409 ``module_off``,
        ``story_archived``, ``story_paused`` or ``revision_conflict``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> scheduled_events.ScheduledEventWritten:
            await self.check_expected_revision(ctx, story_id)
            return await scheduled_events.reschedule_event(
                self.db,
                story_id,
                event_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "reschedule_scheduled_event",
            run,
            story_id=story_id,
            material={"story_id": story_id, "event": event_id, "body": _body(request)},
        )

    async def cancel_scheduled_event(
        self, ctx: RequestContext, story_id: str, event_id: str
    ) -> scheduled_events.ScheduledEventWritten:
        """Cancel a scheduled event (FR-CLOCK-9): it is ``cancelled`` and never stops the
        clock. 404 for an unknown event; 422 (``reason: event_settled``) for a cancelled or
        completed one; 409 ``module_off``, ``story_archived``, ``story_paused`` or
        ``revision_conflict``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> scheduled_events.ScheduledEventWritten:
            await self.check_expected_revision(ctx, story_id)
            return await scheduled_events.cancel_event(
                self.db,
                story_id,
                event_id,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "cancel_scheduled_event",
            run,
            story_id=story_id,
            material={"story_id": story_id, "event": event_id},
        )

    # -- story States (FR-STATE-3,9, FR-RESP-12; #186) ------------------------------------------

    @refuses_nul()
    async def get_states(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        viewpoint: str | None = None,
        actor_character_id: str | None = None,
    ) -> state_api.StatesView:
        """The story's States for one output viewpoint (FR-STATE-9, FR-RESP-12): ``viewpoint``
        (or ``ctx.viewpoint``) when named, else ``actor_character_id``, else the story's
        default; 422 ``viewpoint_unresolved`` when none resolves. A character viewpoint is
        never given a ``hidden`` State (it is left out, its own scoped value too); ``omniscient``
        reads every State. The world clock is under ``clock`` only. 409 ``module_off`` with
        ``states.level`` off; 404 for an unknown story."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        return await state_api.read_states(
            self.db, story_id, viewpoint=ctx.viewpoint, actor_character_id=actor_character_id
        )

    @refuses_nul()
    async def get_state(
        self,
        ctx: RequestContext,
        story_id: str,
        name: str,
        *,
        viewpoint: str | None = None,
        actor_character_id: str | None = None,
        as_of: str | None = None,
    ) -> state_api.StateView:
        """One State for one output viewpoint (as ``get_states``), folded through ``as_of``:
        ``"N"`` (turn N's end, without its inter-turn slots) or ``"N+k"`` (with slots 1..k);
        the head when ``None``. A hidden State read without ``omniscient`` is 404 exactly as an
        unknown name (as is ``world_clock``, read with ``get_clock``). 409 ``module_off`` with
        ``states.level`` off."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        return await state_api.read_state(
            self.db,
            story_id,
            name,
            viewpoint=ctx.viewpoint,
            actor_character_id=actor_character_id,
            as_of=as_of,
        )

    @refuses_nul()
    async def get_state_definition(
        self,
        ctx: RequestContext,
        story_id: str,
        name: str,
        *,
        viewpoint: str | None = None,
        actor_character_id: str | None = None,
    ) -> state_api.DefinitionView:
        """#680: State ``name``'s stored definition for one output viewpoint (as ``get_state``:
        a hidden State without ``omniscient``, and ``world_clock``, are 404 as an unknown name),
        with the configuration revision of its last change. 409 ``module_off`` with
        ``states.level`` off."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        return await state_api.read_definition(
            self.db,
            story_id,
            name,
            viewpoint=ctx.viewpoint,
            actor_character_id=actor_character_id,
        )

    async def set_state(
        self,
        ctx: RequestContext,
        story_id: str,
        name: str,
        request: state_api.StateSetRequest,
    ) -> state_api.StateWritten:
        """Set a story-owned State between turns, as the consumer (FR-STATE-9): a ``value`` or a
        ``delta``, for ``scope_key``'s value of a per-character State, with a ``reason``. An
        inter-turn slot operation at ``N⁺k`` after the last completed turn (a truncation to N
        or earlier discards it); it bumps the timeline revision and answers the old and new
        value and the ``position``. Waits for a turn in flight under ``queue`` and is 423
        ``story_busy`` under ``reject``. 422 ``state_constraint_violation``,
        ``state_readonly_external``, ``state_unpermitted`` (``reason: source``),
        ``state_derived``, ``validation_error`` (``reserved_state`` for ``world_clock``); 409
        ``module_off``, ``story_archived``, ``story_paused`` or ``revision_conflict``. Nothing
        is written on a refusal."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> state_api.StateWritten:
            await self.check_expected_revision(ctx, story_id)
            return await state_api.set_state(
                self.db,
                story_id,
                name,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "set_state",
            run,
            story_id=story_id,
            material={"story_id": story_id, "state": name, "body": _body(request)},
        )

    async def define_state(
        self, ctx: RequestContext, story_id: str, request: state_api.StateDefineRequest
    ) -> state_api.StateDeclared:
        """Declare a State on a running story, as the consumer (FR-STATE-3): an inter-turn slot
        operation at ``N⁺k`` (a truncation to N or earlier discards the declaration and frees
        its name). It bumps the timeline revision and answers the stored definition and its
        ``position`` (REST 201). 409 ``state_name_taken`` for a name an active State holds,
        ``module_off``, ``story_archived``, ``story_paused`` or ``revision_conflict``; 422
        ``validation_error`` for a shape error or ``world_clock`` (``reserved_state``); 423
        ``story_busy`` as ``set_state``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> state_api.StateDeclared:
            await self.check_expected_revision(ctx, story_id)
            return await state_api.define_state(
                self.db,
                story_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "define_state",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    async def update_state_definition(
        self, ctx: RequestContext, story_id: str, name: str, patch: Mapping[str, Any]
    ) -> state_api.StateDefinitionWrite:
        """Change State ``name``'s definition (FR-STATE-3): a JSON merge patch over its mutable
        members, a story configuration change (``config_revision`` + 1, one ``config_changes``
        row per member, ``state:<name>.<member>``; no timeline revision). ``constraints``,
        ``authorization``, ``transfer``, ``rules`` and ``visibility`` are interpretive (a turn
        checked under the old ones is re-checked), ``aliases``, ``unit``, ``silent`` and
        ``reservation_expiry_minutes`` prospective. 422 ``validation_error`` (``immutable_field``
        for the State's identity; ``reserved_state`` for ``world_clock``) or
        ``state_constraint_violation`` when the current value breaks the new constraints; 409
        ``module_off`` or ``story_archived``."""
        principal = self.require_principal(ctx)
        body = dict(patch)

        async def run(ctx: RequestContext) -> state_api.StateDefinitionWrite:
            await self.check_expected_revision(ctx, story_id)
            return await state_api.update_state_definition(
                self.db, story_id, name, body, principal=principal
            )

        return await self._keyed(
            ctx,
            "update_state_definition",
            run,
            story_id=story_id,
            material={"story_id": story_id, "state": name, "body": body},
        )

    # -- engine-proposed States (FR-STATE-3; #192) ------------------------------------------------

    async def analyze_state_proposals(
        self, ctx: RequestContext, story_id: str
    ) -> state_proposals.AnalysisQueued:
        """Ask the engine what the story has been counting (FR-STATE-3): an on-demand analysis
        of the whole history, handed to a worker as a ``state_proposal_analysis`` job (REST 202
        ``{job_id, operation_id}``; the request is a ``maintenance`` operation, which moves no
        revision). It proposes each quantity unit or possessed object that recurs in three or
        more turns and no State tracks; it never creates a State. 409 ``module_off`` with
        ``states.level`` off, ``story_archived``, ``story_paused`` or ``revision_conflict``."""
        principal = self.require_principal(ctx)

        async def start(conn: AsyncConnection, payload: state_proposals.AnalysisPayload) -> str:
            return await job_queue.enqueue(
                conn, state_proposals.ANALYSIS_KIND, payload, story_id=payload.story_id
            )

        async def run(ctx: RequestContext) -> state_proposals.AnalysisQueued:
            await self.check_expected_revision(ctx, story_id)
            return await state_proposals.request_analysis(
                self.db, story_id, principal=principal, start_job=start
            )

        return await self._keyed(
            ctx,
            "analyze_state_proposals",
            run,
            story_id=story_id,
            material={"story_id": story_id},
        )

    @refuses_nul()
    async def list_state_proposals(
        self, ctx: RequestContext, story_id: str
    ) -> state_proposals.ProposalList:
        """The story's State proposals (FR-STATE-3), oldest first: each one's suggested name,
        type, scope, unit or entity, its evidence (the beats it recurs in), its status
        (``proposed``, ``approved``, ``dismissed``) and the analysis that proposed it. 409
        ``module_off`` with ``states.level`` off; 404 for an unknown story."""
        return await state_proposals.list_proposals(self.db, story_id)

    @refuses_nul()
    async def reconciliation(
        self, ctx: RequestContext, story_id: str
    ) -> core_outbox.Reconciliation:
        """The story's reconciliation status (FR-EXT-10,14,18; #210): every effect dispatched to
        a write-capable provider that Epistrel cannot report as applied, oldest first, each with
        its outbox id (the provider idempotency key), provider, value, status, ``reason``
        (``unconfirmed``, ``failed``, ``unknown``, ...), since when, the effect and its latest
        recorded outcome. A confirmed or cancelled effect is not listed. 404 for an unknown
        story."""
        return await core_outbox.listings(self.db, story_id)

    @refuses_nul()
    async def list_outbox(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        viewpoint: str | None = None,
        status: str | None = None,
        provider: str | None = None,
        after_id: str | None = None,
        limit: int = core_outbox.OUTBOX_LIMIT_DEFAULT,
    ) -> core_outbox.OutboxPage:
        """#679: the story's outbox rows, every status, a page by id (``core.outbox.outbox_page``),
        an omniscient read (422 ``viewpoint_unresolved`` when none is named, 403
        ``omniscient_required`` for a character). 404 for an unknown story."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)
        await self._erasure_gate(story_id)
        return await core_outbox.outbox_page(
            self.db, story_id, status=status, provider=provider, after_id=after_id, limit=limit
        )

    async def settle_now(
        self, ctx: RequestContext, story_id: str, outbox_id: str
    ) -> settlement_job.SettledNow:
        """Settle a listed effect now (FR-EXT-22; #218): for an effect listed
        ``late_success_after_expiry``, ``confirmed_discarded_origin`` or
        ``settlement_conflict``, re-verify its transfer against current state at this moment
        (availability, ownership, the State bounds) and apply it at the next inter-turn slot as a
        late settlement (``source = settlement``), resolving the listing; ``result: queued``
        while an incomplete staged turn holds the slot. 409 ``settle_refused {reasons}`` when
        re-verification fails (nothing changes); 404 ``not_found`` (``reason: no_listing``) for
        an effect not listed so; 409 ``module_off``, ``story_archived`` or ``story_paused``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> settlement_job.SettledNow:
            await self.check_expected_revision(ctx, story_id)
            return await settlement_job.settle_now(
                self.db,
                story_id,
                outbox_id,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                registry=self.in_process_providers,
            )

        return await self._keyed(
            ctx,
            "settle_now",
            run,
            story_id=story_id,
            material={"story_id": story_id, "outbox_id": outbox_id},
        )

    async def compensate(
        self,
        ctx: RequestContext,
        story_id: str,
        outbox_id: str,
        request: core_outbox.CompensateRequest,
    ) -> settlement_job.Compensated:
        """Compensate a listed effect (FR-EXT-22; #218): issue ``request.effect`` (#187's
        ``{state, scope_key?, delta | value, reason}`` on an externally owned State) as a new
        ``intended`` outbox row naming the listed one (``compensates``), on a new inter-turn slot
        operation, dispatched like any other (REST 201). The listed effect shows ``status:
        compensated`` until the compensating row is confirmed. 422 ``provider_read_only`` when
        the State's provider is not write-capable, ``state_unpermitted`` for a State no external
        provider owns; 404 ``not_found`` (``reason: no_listing``) for an effect not listed
        ``late_success_after_expiry``, ``confirmed_discarded_origin`` or
        ``settlement_conflict``; 409 ``module_off``, ``story_archived`` or ``story_paused``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> settlement_job.Compensated:
            await self.check_expected_revision(ctx, story_id)
            return await settlement_job.compensate(
                self.db,
                story_id,
                outbox_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "compensate",
            run,
            story_id=story_id,
            material={"story_id": story_id, "outbox_id": outbox_id, "body": _body(request)},
        )

    async def resolve_listing(
        self,
        ctx: RequestContext,
        story_id: str,
        request_id: str,
        request: core_outbox.ResolveRequest,
    ) -> settlement_job.Resolved:
        """Resolve a listed consumer-applied effect (FR-EXT-22; #661): the resolve-only action
        for an effect the consumer applied (``applied_elsewhere``) or will never apply
        (``abandoned``). Nothing is dispatched and no outcome is recorded: the listing's open
        marks are resolved and a ``reconciliation_resolved`` audit event is written, on a new
        inter-turn slot operation. 404 ``not_found`` (``reason: no_listing``) for anything but
        a listed consumer-applied effect (an outbox row takes settle-now or compensate); 409
        ``module_off``, ``story_archived`` or ``story_paused``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> settlement_job.Resolved:
            await self.check_expected_revision(ctx, story_id)
            return await settlement_job.resolve_listing(
                self.db,
                story_id,
                request_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "resolve_listing",
            run,
            story_id=story_id,
            material={"story_id": story_id, "listing": request_id, "body": _body(request)},
        )

    async def approve_state_proposal(
        self,
        ctx: RequestContext,
        story_id: str,
        proposal_id: str,
        request: state_proposals.StateProposalApproveRequest,
    ) -> state_proposals.ProposalApproved:
        """Approve a proposed State (FR-STATE-3): declare it as suggested, with
        ``request.definition`` on top (``created_by = proposal``), at the next inter-turn slot
        ``N⁺k`` as ``define_state`` does, and mark the proposal ``approved`` (REST 201). 404
        ``not_found`` (``reason: no_pending_proposal``) unless the proposal is pending; the
        refusals of ``define_state`` otherwise."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> state_proposals.ProposalApproved:
            await self.check_expected_revision(ctx, story_id)
            return await state_proposals.approve(
                self.db,
                story_id,
                proposal_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "approve_state_proposal",
            run,
            story_id=story_id,
            material={"story_id": story_id, "proposal": proposal_id, "body": _body(request)},
        )

    async def dismiss_state_proposal(
        self, ctx: RequestContext, story_id: str, proposal_id: str
    ) -> state_proposals.ProposalDismissed:
        """Dismiss a proposed State (FR-STATE-3): it is never proposed again. 404 ``not_found``
        (``reason: no_pending_proposal``) unless the proposal is pending; 409 ``module_off``,
        ``story_archived`` or ``story_paused``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> state_proposals.ProposalDismissed:
            await self.check_expected_revision(ctx, story_id)
            return await state_proposals.dismiss(
                self.db, story_id, proposal_id, principal=principal
            )

        return await self._keyed(
            ctx,
            "dismiss_state_proposal",
            run,
            story_id=story_id,
            material={"story_id": story_id, "proposal": proposal_id},
        )

    async def set_character_weight(
        self,
        ctx: RequestContext,
        story_id: str,
        character_id: str,
        request: stories.CharacterWeightRequest,
    ) -> stories.CharacterWeighted:
        """Set a story character's narrative weight, ``minor`` or ``major`` (FR-EPI-10; #163):
        prospective, a control operation that bumps the revision. 404 for an unknown story or a
        character not in it; 422 ``is_player`` for the player's character; 409
        ``story_archived``; 409 ``revision_conflict`` for a stale expected revision; 423
        ``story_busy`` while a turn is in flight; 422 ``cast_max`` for a ``minor`` made
        ``major`` when the story already holds the deployment's ``max_story_cast`` full
        characters (FR-MULTI-12). Answers the character as an omniscient read lists it."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> stories.CharacterWeighted:
            return await stories.set_character_weight(
                self.db,
                story_id,
                character_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "set_character_weight",
            run,
            story_id=story_id,
            material={"story_id": story_id, "character_id": character_id, "body": _body(request)},
        )

    async def model_entity(
        self,
        ctx: RequestContext,
        story_id: str,
        entity_id: str,
        request: stories.ModelEntityRequest,
    ) -> stories.CharacterWeighted:
        """The author's directive to model one of the story's entities as a character
        (FR-EPI-9; #163): a ``minor`` character with the request's true age, adopting the
        entity. 404 for an unknown story or entity; 422 ``already_modeled``, ``not_a_person``
        or ``allow_new_arrivals``; 409 ``story_archived``; 409 ``revision_conflict``; 423
        ``story_busy`` while a turn is in flight. Answers the new character as an omniscient
        read lists it (201)."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> stories.CharacterWeighted:
            return await stories.model_entity(
                self.db,
                story_id,
                entity_id,
                request,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
                expected_revision=ctx.expected_revision,
            )

        return await self._keyed(
            ctx,
            "model_entity",
            run,
            story_id=story_id,
            material={"story_id": story_id, "entity_id": entity_id, "body": _body(request)},
        )

    async def promote_character(
        self,
        ctx: RequestContext,
        story_id: str,
        character_id: str,
        request: catalog_promote.PromoteRequest | None = None,
    ) -> catalog_promote.Promotion:
        """Promote a story character to a new **draft** catalog entry (FR-CAT-8): only its
        definition fields are copied (true age, its free-text definition as
        ``background_flavor``, its safe fallback line, its images by reference), never a story
        event, pin, summary or fact; the story character keeps a link to the entry in
        ``promoted_to`` and nothing else changes. Owned by ``request.owner`` or else the
        requesting principal, rated ``request.content_rating_id`` or else as the story. Keyed per
        deployment; the expected revision, when sent, is checked first; allowed on an archived
        story and while a turn is in flight. ``request.seed_memories`` (#498) are seeded into
        the new character's companion scenario draft, never into the character. 404 for an
        unknown story or a character not in it; 422 for a player character, a rating that
        cannot be assigned, or a memory the character neither holds nor can know
        (``seed_memory_invalid``)."""
        principal = self.require_principal(ctx)
        request = request or catalog_promote.PromoteRequest()
        body = _body(request)
        if not body["seed_memories"]:
            # An M3 body (no seeds) keeps the fingerprint it had before the field existed.
            del body["seed_memories"]

        async def run(ctx: RequestContext) -> catalog_promote.Promotion:
            await self.check_expected_revision(ctx, story_id)
            return await catalog_promote.promote(
                self.db, story_id, character_id, request, principal=principal
            )

        return await self._keyed(
            ctx,
            "promote_character",
            run,
            material={
                "story_id": story_id,
                "character_id": character_id,
                "body": body,
            },
        )

    # -- content ratings and deployment settings (FR-RATE-1,2; deployment-scoped) --------------

    @refuses_nul()
    async def list_content_ratings(
        self, ctx: RequestContext, *, include_retired: bool = False
    ) -> list[ratings.Rating]:
        return await ratings.list_ratings(self.db, include_retired=include_retired)

    @refuses_nul()
    async def get_content_rating(self, ctx: RequestContext, rating_id: str) -> ratings.RatingDetail:
        return await ratings.get_rating(self.db, rating_id)

    @refuses_nul()
    async def content_rating_versions(
        self, ctx: RequestContext, rating_id: str
    ) -> list[ratings.Rating]:
        return await ratings.rating_versions(self.db, rating_id)

    async def create_content_rating(
        self, ctx: RequestContext, fields: ratings.RatingFields
    ) -> ratings.RatingWrite:
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "create_content_rating",
            lambda _: ratings.create_rating(self.db, fields, principal=principal),
            material={"body": _body(fields)},
        )

    async def update_content_rating(
        self, ctx: RequestContext, rating_id: str, fields: ratings.RatingReplacement
    ) -> ratings.RatingWrite:
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "update_content_rating",
            lambda _: ratings.update_rating(self.db, rating_id, fields, principal=principal),
            material={"rating_id": rating_id, "body": _body(fields)},
        )

    async def retire_content_rating(
        self, ctx: RequestContext, rating_id: str
    ) -> ratings.RatingWrite:
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "retire_content_rating",
            lambda _: ratings.retire_rating(self.db, rating_id, principal=principal),
            material={"rating_id": rating_id},
        )

    @refuses_nul()
    async def deployment_settings(self, ctx: RequestContext) -> deployment.DeploymentState:
        return await deployment.read_settings(self.db)

    async def update_deployment_settings(
        self, ctx: RequestContext, patch: deployment.SettingsPatch
    ) -> deployment.DeploymentState:
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "update_deployment_settings",
            lambda _: deployment.update_settings(
                self.db, patch, principal=principal, purposes=self.purposes
            ),
            material={"body": patch.model_dump(mode="json", exclude_unset=True)},
        )

    @refuses_nul()
    async def config_changes(
        self,
        ctx: RequestContext,
        *,
        scope: config_log.ConfigScope,
        story_id: str | None = None,
        settings: str | Sequence[str] = (),
        change_class: ConfigClass | None = None,
        since: datetime | None = None,
        after: str | None = None,
        limit: int = config_log.DEFAULT_PAGE,
    ) -> config_log.ConfigChangePage:
        """A page of the configuration log (FR-CONC-14, #64): the deployment's changes, or a
        story's (404 for an unknown story), newest first. Each ``settings`` name is checked
        against the scope's closed vocabulary, as REST checks ``setting`` (#279, #435): an
        unknown name is 422 ``validation_error`` at ``query.setting``, never an empty page. A
        deployment change whose values a pending catalog-scope erasure reaches is left out until
        it has been reapplied (#429, as #346's lists)."""
        try:
            _SETTING_FILTERS[scope].validate_python(list(settings))
        except ValidationError as exc:
            raise InvalidRequest.from_errors(exc.errors(), prefix=("query", "setting")) from None
        if story_id is not None:
            await check_expected_revision(self.db, story_id, None)
        block = await self._catalog_block()
        return await config_log.list_config_changes(
            self.db,
            scope=scope,
            scope_id=story_id,
            settings=settings,
            change_class=change_class,
            since=since,
            after=after,
            limit=limit,
            excluded=() if block is None else block.records(catalog_block.CONFIG_CHANGES),
        )

    # -- the policy store (FR-GUARD-1,8,9; NFR-SEC-1) ----------------------------------------
    # The writes below are the only callers of ``orchestrator.policies.admin``: the operator
    # surface (``/admin/policies``) and story settings (#63). Nothing on a turn's path calls them.

    @refuses_nul()
    async def policies_list(
        self,
        ctx: RequestContext,
        *,
        scope: Scope | None = None,
        story_id: str | None = None,
        include_retired: bool = False,
    ) -> list[Policy]:
        """Policies ordered by scope, scope id and name. The story and character policies of a
        story the erasure reconciler holds blocked are left out (they may still name the
        subject); the ledger is compared first, as for ``list_stories`` (#363). So is a policy
        whose text a pending catalog-scope erasure reaches, until it has been reapplied (#429)."""
        if not self._erasure_marked:
            await self._mark_erasures()
        listed = await policy_store.list_policies(
            self.db,
            scope=scope,
            story_id=story_id,
            include_retired=include_retired,
            exclude_blocked=True,
        )
        if (block := await self._catalog_block()) is None:
            return listed
        return [p for p in listed if not block.hides_record(catalog_block.POLICIES, p.id)]

    @refuses_nul()
    async def policies_get(self, ctx: RequestContext, policy_id: str) -> Policy:
        """One policy, retired or not. A policy of a blocked story is 503 ``erasure_pending``,
        as every call naming the story is (#363), and so is one whose text a pending
        catalog-scope erasure reaches (#429)."""
        if not self._erasure_marked:
            await self._mark_erasures()
        policy = await policy_store.get_policy(self.db, policy_id)
        if policy.story_id is not None:
            await erasure_ledger.check_story(self.db, policy.story_id)
        await self._policy_gate(policy_id)
        return policy

    @library_only("served as `effective_policies` in `GET /stories/{id}/settings`")
    @refuses_nul()
    async def policies_effective(
        self, ctx: RequestContext, story_id: str
    ) -> tuple[Policy | WithheldPolicy, ...]:
        """The story's effective policies: global, the rating closure, story, character. One
        whose text a pending catalog-scope erasure reaches is a ``WithheldPolicy`` (no name,
        message or rule; still enforced) until it has been reapplied (#447, ADR-161)."""
        found = await policy_store.effective_policies(self.db, story_id)
        if (block := await self._catalog_block()) is None:
            return found
        return policy_store.withhold(found, block.records(catalog_block.POLICIES))

    async def policies_create(
        self, ctx: RequestContext, fields: PolicyFields
    ) -> policy_admin.PolicyWrite:
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "policies_create",
            lambda ctx: policy_admin.create_policy(
                self.db, fields, principal=principal, idempotency_key=ctx.idempotency_key
            ),
            material={"body": _body(fields)},
        )

    async def policies_update(
        self, ctx: RequestContext, policy_id: str, fields: PolicyReplacement
    ) -> policy_admin.PolicyWrite:
        """Replace a global or rating policy's content. 503 ``erasure_pending`` while a pending
        catalog-scope erasure reaches its text (#429): the change would record it again."""
        principal = self.require_principal(ctx)
        await self._policy_gate(policy_id)
        return await self._keyed(
            ctx,
            "policies_update",
            lambda _: policy_admin.update_policy(self.db, policy_id, fields, principal=principal),
            material={"policy_id": policy_id, "body": _body(fields)},
        )

    async def policies_retire(
        self, ctx: RequestContext, policy_id: str
    ) -> policy_admin.PolicyWrite:
        """Retire a global or rating policy. 503 ``erasure_pending`` while a pending
        catalog-scope erasure reaches its text (#429): the result carries it."""
        principal = self.require_principal(ctx)
        await self._policy_gate(policy_id)
        return await self._keyed(
            ctx,
            "policies_retire",
            lambda _: policy_admin.retire_policy(self.db, policy_id, principal=principal),
            material={"policy_id": policy_id},
        )

    @library_only("served as `policies` in `PATCH /stories/{id}/settings`")
    async def policies_set_story(
        self, ctx: RequestContext, story_id: str, items: list[StoryPolicyItem]
    ) -> policy_admin.StoryPoliciesWrite:
        """Upsert the story's own policies (#63's ``PATCH /stories/{id}/settings``)."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> policy_admin.StoryPoliciesWrite:
            await self.check_expected_revision(ctx, story_id)
            return await policy_admin.set_story_policies(
                self.db, story_id, items, principal=principal
            )

        return await self._keyed(
            ctx,
            "policies_set_story",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": [_body(item) for item in items]},
        )

    # -- model configuration (FR-MODEL-1..4; NFR-SEC-3) ---------------------------------------
    # Deployment-scoped: every write bumps ``config_revision`` and records a prospective
    # ``config_changes`` row; the next model call reads the new configuration (no restart).

    @refuses_nul()
    async def model_configuration(
        self, ctx: RequestContext
    ) -> tuple[int, dict[str, model_config.ConfigEntry]]:
        """``config_revision`` and every configurable purpose, ``default`` included."""
        return await self.models.configuration()

    @refuses_nul()
    async def model_config_entry(
        self, ctx: RequestContext, purpose: str
    ) -> tuple[int, model_config.ConfigEntry]:
        return await model_config.entry(self.db, self.models.keybox, purpose)

    async def replace_model_config(
        self, ctx: RequestContext, purpose: str, body: model_config.ConfigReplacement
    ) -> model_config.ConfigWrite:
        """Replace a purpose's own configuration. For the ``embedding`` port (#138) a new
        model is probed first (422 ``embedding_unreachable`` when it does not answer): the
        write then moves the embedding pin and enqueues the re-embed jobs in its transaction
        (``reembed_job.on_embedding_model_changed``). ``params`` are checked against the
        purpose's own schema first (the ``image_generation`` port's image fields, #254), so a
        refused body claims no key."""
        principal = self.require_principal(ctx)
        async with self.db.connect() as conn:
            await model_config.require_configurable(conn, purpose)
        params = body.params_for(purpose)
        probe = await self._probe_embedding_change(purpose, body)
        with reembed_job.changing(self.models.embeddings, probe):
            written = await self._keyed(
                ctx,
                "replace_model_config",
                lambda _: model_config.replace_config(
                    self.db, purpose, body, keybox=self.models.keybox, principal=principal
                ),
                material={
                    "purpose": purpose,
                    "body": {
                        **_body(body),
                        "params": None if params is None else params.model_dump(mode="json"),
                    },
                },
            )
        self.warmup.changed()
        await self._config_written()
        return written

    async def _config_written(self) -> None:
        """#1120: re-read the model configuration now, so a ``reasoning`` param set for an
        endpoint without a mapping is warned about at write time (``ConfigCache`` warns once
        per revision), not at the next call."""
        await self.models.cache.rows(self.db)

    async def _probe_embedding_change(
        self, purpose: str, body: model_config.ConfigReplacement
    ) -> EmbeddingProbe | None:
        """The probe of the embedding model ``body`` names when it is a different one; ``None``
        for any other purpose, an unset model or the same model."""
        if purpose != EMBEDDING_PORT or body.model is None:
            return None
        params = body.params_for(purpose)
        if params is not None:
            model_config.check_port_params(purpose, params)
        _, rows = await model_config.snapshot(self.db)
        own = rows.get(purpose)
        if own is not None and own.model == body.model:
            return None
        candidate = model_config.EffectiveConfig(
            purpose=purpose,
            base_url=body.base_url,
            model=body.model,
            api_key_ciphertext=None if own is None else own.api_key_ciphertext,
            params=params if isinstance(params, ModelParams) else ModelParams(),
            revision=0,
        )
        try:
            return await self.models.embeddings.probe(candidate)
        except ModelError as exc:
            raise EmbeddingUnreachable(str(exc.details.get("reason", "unknown"))) from None

    # -- claim detection's shadow sample (FR-OBS-4, FR-VERIFY-13; #148) -----------------------

    @refuses_nul()
    async def extraction_shadow_report(
        self,
        ctx: RequestContext,
        *,
        window_from: datetime | None = None,
        window_to: datetime | None = None,
        story_id: str | None = None,
        limit: int = 50,
        after: str | None = None,
    ) -> verify_shadow.ShadowReport:
        """What ``gated`` claim extraction missed over a window (30 days by default; one story
        or every one), with detection and checking counted separately, and one page of the
        samples (by id, after ``after``)."""
        del ctx
        async with self.db.connect() as conn:
            return await verify_shadow.report(
                conn,
                window_from=window_from,
                window_to=window_to,
                story_id=story_id,
                limit=limit,
                after=after,
            )

    # -- declared salience's shadow sample (#1108, ADR-233) ------------------------------------

    @refuses_nul()
    async def salience_shadow_report(
        self,
        ctx: RequestContext,
        *,
        window_from: datetime | None = None,
        window_to: datetime | None = None,
        story_id: str | None = None,
    ) -> salience_samples.SalienceShadowReport:
        """What ``commitment.salience = declared`` renders' declarations missed over a window
        (30 days by default; one story or every one), with the declarations counted beside it
        (``core.commit.salience_shadow``)."""
        del ctx
        async with self.db.connect() as conn:
            return await salience_samples.report(
                conn, window_from=window_from, window_to=window_to, story_id=story_id
            )

    # -- escalation yield and gate tightening (FR-OBS-2,4, NFR-PERF-5; #155) -------------------

    @refuses_nul()
    async def escalation_yield(
        self,
        ctx: RequestContext,
        *,
        window_from: datetime | None = None,
        window_to: datetime | None = None,
    ) -> yield_queries.YieldReport:
        """Escalation yield over a window (the last 30 days by default): per gate reason, per
        predicate shape and per both, the escalations, flips and rates, and the overall
        escalation rate with its reference baseline."""
        del ctx
        async with self.db.connect() as conn:
            return await yield_queries.yield_report(
                conn, window_from=window_from, window_to=window_to
            )

    async def set_verify_gate(
        self, ctx: RequestContext, request: yield_queries.GateRequest
    ) -> yield_queries.GateWrite:
        """Propose a shape's gate threshold in ``shadow``, or put it ``live`` (confirmed with
        ``ignore_warnings``; without it nothing is written and the key is released)."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "set_verify_gate",
            lambda _: yield_queries.set_gate(self.db, request, actor=principal),
            material=request.model_dump(mode="json"),
            keep=lambda written: written.applied,
        )

    async def promote_verify_gate(self, ctx: RequestContext, shape: str) -> yield_queries.GateWrite:
        """Promote a shape's shadowed threshold (409 ``gate_not_promotable`` below the rule)."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "promote_verify_gate",
            lambda _: yield_queries.promote_gate(self.db, shape, actor=principal),
            material={"shape": shape},
        )

    async def remove_verify_gate(self, ctx: RequestContext, shape: str) -> yield_queries.GateWrite:
        """Remove a shape's threshold: proposed or live, the shape is not tightened any more."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "remove_verify_gate",
            lambda _: yield_queries.remove_gate(self.db, shape, actor=principal),
            material={"shape": shape},
        )

    # -- the re-embed run (FR-EMBED-3,4; #138) ------------------------------------------------

    @refuses_nul()
    async def reembed_status(
        self, ctx: RequestContext, *, limit: int = 50, after: str | None = None
    ) -> reembed_job.ReembedStatus:
        """The last embedding-model change's re-embed run: its versions, start and finish, and
        one page of stories (by id, after ``after``) with their job's status and progress."""
        async with self.db.connect() as conn:
            return await reembed_job.status(conn, limit=limit, after=after)

    async def retry_reembed(self, ctx: RequestContext) -> ReembedRetry:
        """Enqueue a new re-embed job for every story whose latest one failed."""
        self.require_principal(ctx)

        async def run(_: RequestContext) -> ReembedRetry:
            async with self.db.begin() as conn:
                retried = await reembed_job.retry(conn)
                revision = await model_config.current_revision(conn)
            return ReembedRetry(retried=retried, config_revision=revision)

        return await self._keyed(ctx, "retry_reembed", run, material={})

    async def remove_model_override(
        self, ctx: RequestContext, purpose: str
    ) -> model_config.ConfigWrite:
        principal = self.require_principal(ctx)
        written = await self._keyed(
            ctx,
            "remove_model_override",
            lambda _: model_config.remove_override(
                self.db, purpose, keybox=self.models.keybox, principal=principal
            ),
            material={"purpose": purpose},
        )
        self.warmup.changed()
        await self._config_written()
        return written

    async def set_model_api_key(
        self, ctx: RequestContext, purpose: str, api_key: SecretStr
    ) -> model_config.ConfigWrite:
        principal = self.require_principal(ctx)
        # The hash covers the key's digest, never the key (NFR-SEC-3).
        digest = hashlib.sha256(api_key.get_secret_value().encode()).hexdigest()
        written = await self._keyed(
            ctx,
            "set_model_api_key",
            lambda _: model_config.set_api_key(
                self.db, purpose, api_key, keybox=self.models.keybox, principal=principal
            ),
            material={"purpose": purpose, "api_key_sha256": digest},
        )
        self.warmup.changed()
        return written

    async def remove_model_api_key(
        self, ctx: RequestContext, purpose: str
    ) -> model_config.ConfigWrite:
        principal = self.require_principal(ctx)
        written = await self._keyed(
            ctx,
            "remove_model_api_key",
            lambda _: model_config.remove_api_key(
                self.db, purpose, keybox=self.models.keybox, principal=principal
            ),
            material={"purpose": purpose},
        )
        self.warmup.changed()
        return written

    # -- consumer purposes (FR-MODEL-14; #824) -----------------------------------------------
    # Deployment-scoped like the model configuration: each write takes the deployment lock,
    # moves ``config_revision`` and records a prospective ``config_changes`` row; the next call
    # resolves the new version (``ModelAccessLayer.consumer_purpose``).

    async def register_purpose(
        self, ctx: RequestContext, request: purpose_store.PurposeCreate
    ) -> purpose_store.PurposeWrite:
        """Register a consumer purpose at version 1 (REST 201). Refused with 422
        ``validation_error`` and ``details.reason``: ``name_invalid``, ``name_taken`` (a
        built-in purpose's name, or one already registered), ``template_invalid``,
        ``schema_invalid`` or ``purpose_limit``, checked in that order."""
        principal = self.require_principal(ctx)
        reserved = consumer_purposes.builtin_names()
        return await self._keyed(
            ctx,
            "register_purpose",
            lambda _: purpose_store.register(
                self.db, request, reserved=reserved, principal=principal
            ),
            material={"body": _body(request)},
        )

    async def replace_purpose(
        self, ctx: RequestContext, name: str, request: purpose_store.PurposeReplace
    ) -> purpose_store.PurposeWrite:
        """Write the next version of a consumer purpose. 404 for an unknown name, 410
        ``purpose_archived``, 409 ``version_stale`` when ``expected_version`` is not the
        latest, then the template and schema checks; a replacement identical to the latest
        version writes nothing."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "replace_purpose",
            lambda _: purpose_store.replace(self.db, name, request, principal=principal),
            material={"name": name, "body": _body(request)},
        )

    async def archive_purpose(self, ctx: RequestContext, name: str) -> purpose_store.PurposeWrite:
        """Archive a consumer purpose: its calls are refused with 410 ``purpose_archived``,
        its versions stay readable, its name stays taken and its model configuration is
        hidden. Archiving it again changes nothing (200)."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "archive_purpose",
            lambda _: purpose_store.archive(self.db, name, principal=principal),
            material={"name": name},
        )

    async def call_purpose(
        self,
        ctx: RequestContext,
        name: str,
        inputs: Mapping[str, Any],
        *,
        version: int | None = None,
        content_rating: str | None = None,
        depicted: Sequence[purpose_call.Depicted | Mapping[str, Any]] = (),
        deadline_ms: int = purpose_call.DEFAULT_DEADLINE_MS,
    ) -> purpose_call.PurposeResult:
        """Call consumer purpose ``name`` with no story (FR-MODEL-15; REST ``POST
        /purposes/{name}/calls``): its output, validated against its schema, after the input
        gate (422 ``guardrail_violation``, no call to the purpose's model) and the output gate
        (one retry, then 422 ``output_policy_violation`` with no output). 404 for an unknown
        name or version, 410 ``purpose_archived``, 422 for inputs that do not fit or a template
        that does not render (``template_render_error``), 502 ``model_output_invalid``, 503
        ``model_unavailable``, 504 ``turn_deadline_exceeded`` once ``deadline_ms`` passes. The
        ``Idempotency-Key`` (``ctx``) answers a repeat from the first result, with no model
        call; a refusal is never stored."""
        principal = self.require_principal(ctx)
        try:
            request = purpose_call.PurposeCall.model_validate(
                {
                    "inputs": inputs,
                    "version": version,
                    "content_rating": content_rating,
                    "depicted": [
                        d.model_dump() if isinstance(d, BaseModel) else dict(d) for d in depicted
                    ],
                    "deadline_ms": deadline_ms,
                }
            )
        except ValidationError as exc:
            raise InvalidRequest.from_errors(exc.errors(), prefix=("body",)) from None
        purpose_call.check_inputs(request.inputs)
        return await self._keyed(
            ctx,
            f"purpose_call:{name}",
            lambda _: purpose_call.call_purpose(
                self.db, self.models, name, request, principal=principal
            ),
            material={"name": name, "body": _body(request)},
            codec_name="call_purpose",
        )

    async def call_story_purpose(
        self,
        ctx: RequestContext,
        story_id: str,
        name: str,
        inputs: Mapping[str, Any],
        *,
        version: int | None = None,
        viewpoint_character_id: str | None = None,
        deadline_ms: int = purpose_call.DEFAULT_DEADLINE_MS,
        store_as_memory: purpose_story.StoreAsMemory | Mapping[str, Any] | None = None,
    ) -> purpose_call.PurposeResult:
        """Call consumer purpose ``name`` inside story ``story_id`` (FR-MODEL-16; REST ``POST
        /stories/{id}/purposes/{name}/calls``), optionally with one character's viewpoint
        (``viewpoint_character_id``): the template's ``viewpoint`` is what that character
        knows, believes and has seen, built by ``build_context`` and rendered as its own render
        would show it. The story supplies the content rating, the policies and the cast's true
        ages. The call reads the story and never changes it: no lock, no revision, no event.
        404 for an unknown story, purpose, version or character; 409 ``story_archived``; 422
        ``player_has_no_context`` (``details.reason``) for the player's character; 409
        ``module_off`` for a viewpoint on a Lite story; 409 ``erased_subject_referenced`` for an
        input naming an erased subject; then #825's refusals (``Engine.call_purpose``). The
        ``Idempotency-Key`` (``ctx``) answers a repeat from the first result, with no model
        call.

        ``store_as_memory`` (``{text_field}``, FR-MODEL-17) also stores the named output
        field's text as the viewpoint character's memory: an inter-turn slot write after the
        unlocked model call, which bumps the revision and answers the ``memory_id``. 422
        without a viewpoint (``viewpoint_required``) or for a ``text_field`` that is no
        top-level string field (``text_field_invalid``); 409 ``module_off`` without partitions
        or episodic memory, ``story_paused`` or ``revision_conflict``; 423 ``story_busy``
        while a turn is in flight; 422 ``memory_text_empty`` or ``memory_text_too_long``, and
        409 ``erased_subject_referenced`` for a text naming an erased subject, each with
        nothing stored and no output returned."""
        principal = self.require_principal(ctx)
        store = (
            store_as_memory.model_dump()
            if isinstance(store_as_memory, purpose_story.StoreAsMemory)
            else store_as_memory
        )
        try:
            request = purpose_story.StoryPurposeCall.model_validate(
                {
                    "inputs": inputs,
                    "version": version,
                    "viewpoint_character_id": viewpoint_character_id,
                    "deadline_ms": deadline_ms,
                    "store_as_memory": store,
                }
            )
        except ValidationError as exc:
            raise InvalidRequest.from_errors(exc.errors(), prefix=("body",)) from None
        purpose_call.check_inputs(request.inputs)

        async def run(ctx: RequestContext) -> purpose_call.PurposeResult:
            if request.store_as_memory is not None:
                await self.check_expected_revision(ctx, story_id)
            return await purpose_story.call_story_purpose(
                self.db,
                self.models,
                story_id,
                name,
                request,
                principal=principal,
                lexical=lexical_backend(self.settings.lexical_backend),
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            f"story_purpose_call:{name}",
            run,
            story_id=story_id,
            material={"story_id": story_id, "name": name, "body": _body(request)},
            codec_name="call_story_purpose",
        )

    @refuses_nul()
    async def list_purposes(
        self,
        ctx: RequestContext,
        *,
        limit: int = purpose_store.DEFAULT_PAGE,
        cursor: str | None = None,
    ) -> tuple[int, purpose_store.PurposePage]:
        """``config_revision`` and one page of consumer purposes by name, archived ones
        included, each at its latest version."""
        del ctx
        return await purpose_store.revision_and_listing(self.db, limit=limit, cursor=cursor)

    @refuses_nul()
    async def get_purpose(
        self, ctx: RequestContext, name: str, *, version: int | None = None
    ) -> purpose_store.ConsumerPurpose:
        """A consumer purpose at its latest version, or ``version`` (404 ``version_not_found``
        when it has none); an archived one still reads, with its ``archived_at``."""
        del ctx
        async with self.db.connect() as conn:
            return await purpose_store.read(conn, name, version)

    @refuses_nul()
    async def list_purpose_versions(
        self, ctx: RequestContext, name: str
    ) -> list[purpose_store.PurposeVersionInfo]:
        """Every version of a consumer purpose, oldest first."""
        del ctx
        async with self.db.connect() as conn:
            return await purpose_store.versions(conn, name)

    # -- external-data providers (FR-EXT-1,6; #204) -------------------------------------------
    # Deployment-scoped registrations (each write an interpretive configuration change, read
    # afresh by the next operation that resolves the provider), and each story's bindings.

    @refuses_nul()
    async def list_external_providers(
        self, ctx: RequestContext
    ) -> tuple[int, list[core_providers.ProviderRow]]:
        """``config_revision`` and every registered provider (manifests as registered: template
        text and secret references, never a secret)."""
        return await provider_registry.listing(self.db)

    @refuses_nul()
    async def get_external_provider(
        self, ctx: RequestContext, name: str
    ) -> tuple[int, core_providers.ProviderRow]:
        """``config_revision`` and one registered provider (404 when unknown)."""
        return await provider_registry.entry(self.db, name)

    async def register_external_provider(
        self, ctx: RequestContext, registration: ProviderRegistration
    ) -> provider_registry.ProviderWrite:
        """Register a provider (201): its manifest is validated against the deployment's
        ``provider_allowed_hosts`` (422 ``invalid_manifest``); a name already registered is 409
        ``provider_exists``."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "register_external_provider",
            lambda _: provider_registry.register(self.db, registration, principal=principal),
            material={"body": _body(registration)},
        )

    async def replace_external_provider(
        self, ctx: RequestContext, name: str, spec: ProviderSpec
    ) -> provider_registry.ProviderWrite:
        """Replace a provider's registration; it takes effect at the next operation that
        resolves the provider (FR-EXT-6). A replacement that changes nothing writes nothing."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "replace_external_provider",
            lambda _: provider_registry.replace(self.db, name, spec, principal=principal),
            material={"name": name, "body": _body(spec)},
        )

    async def delete_external_provider(
        self, ctx: RequestContext, name: str
    ) -> provider_registry.ProviderWrite:
        """Delete a provider (REST 204); 409 ``provider_in_use`` while a story's State names
        it. Stories' bindings to it are kept (identifiers only)."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "delete_external_provider",
            lambda _: provider_registry.delete(self.db, name, principal=principal),
            material={"name": name},
        )

    def register_in_process_provider(
        self,
        name: str,
        *,
        read: provider_in_process.ReadCallable,
        write: provider_in_process.WriteCallable | None = None,
    ) -> None:
        """Register this process's callables for the ``in_process`` provider ``name``
        (library-only, not story-scoped; the provider's ``external_providers`` row is still
        required). Another process (a separate worker) has none: there a read is an adapter
        error and a write stays ``intended`` (#206, #210)."""
        self.in_process_providers.register(name, read=read, write=write)

    async def bind_provider(
        self,
        ctx: RequestContext,
        story_id: str,
        name: str,
        request: core_providers.BindingRequest,
    ) -> provider_binding.BindingWrite:
        """Bind the story to provider ``name`` with its external ids (idempotent: the same ids
        again change nothing). 422 ``binding_incomplete`` for ids that leave a
        ``{binding.<key>}`` of the manifest uncovered; 404 for an unregistered provider. A story
        whose ``required_providers`` genesis kept inactive gets it live (#204)."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "bind_provider",
            lambda _: provider_binding.bind_story(
                self.db, story_id, name, request, principal=principal
            ),
            story_id=story_id,
            material={"name": name, "body": _body(request)},
        )

    @refuses_nul()
    async def provider_bindings(
        self, ctx: RequestContext, story_id: str
    ) -> list[core_providers.ProviderBinding]:
        """The story's bindings to its providers, by provider name."""
        return await provider_binding.story_bindings(self.db, story_id)

    @refuses_nul()
    async def provider_binding(
        self, ctx: RequestContext, story_id: str, name: str
    ) -> core_providers.ProviderBinding:
        """The story's binding to provider ``name`` (404 when it has none)."""
        return await provider_binding.story_binding(self.db, story_id, name)

    # -- the character catalog (FR-CAT-1,3,9; FR-SCN-10; FR-API-6; #103) ----------------------
    # Deployment-scoped: each write is one transaction recording a story-less ``control``
    # operation, keyed per deployment. Nothing here reads or changes a story (FR-CAT-9).

    async def create_character_draft(
        self, ctx: RequestContext, request: catalog_characters.CharacterCreate
    ) -> catalog_characters.DraftWrite:
        """Create a catalog character whose draft holds ``request``'s fields, at draft revision
        1 and status ``draft`` (FR-CAT-1,3), owned by ``request.owner`` or else the requesting
        principal (FR-AUTH-5). Answers the draft in ``full``."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "create_character_draft",
            lambda _: catalog_characters.create(self.db, request, principal=principal),
            material={"body": _body(request)},
        )

    async def save_character_draft(
        self,
        ctx: RequestContext,
        character_id: str,
        patch: catalog_characters.CharacterPatch,
    ) -> catalog_characters.DraftWrite:
        """Apply a JSON merge patch to the draft (``null`` removes a field), compared on
        ``patch.draft_revision``: a stale revision is 409 ``draft_stale`` and changes nothing
        (FR-CAT-3); an archived entry is 422 ``entry_archived``. Bumps the draft revision."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "save_character_draft",
            lambda _: catalog_characters.save(self.db, character_id, patch, principal=principal),
            material={
                "character_id": character_id,
                "body": patch.model_dump(mode="json", exclude_unset=True),
            },
        )

    async def publish_character(
        self,
        ctx: RequestContext,
        character_id: str,
        request: catalog_characters.PublishRequest,
        *,
        with_companion: bool = False,
    ) -> catalog_characters.CharacterPublished:
        """Publish the draft as an immutable version ``n + 1`` (FR-CAT-3), compared on
        ``request.draft_revision`` like a save; 422 ``publish_invalid`` with the report when the
        draft cannot be published. The draft stays equal to what was published, at the next
        revision. In the same transaction (FR-CAT-10; #116) a companion version is made, pinned
        to version ``n + 1``: a copy of the latest published companion content (the companion's
        defaults on the first publish), leaving an unpublished companion draft unpublished with
        its pin moved; or, with ``with_companion``, the companion's draft, compared on
        ``request.companion_draft_revision`` (a ``CharacterPublishRequest``; required then and
        refused otherwise, 422 before the ``Idempotency-Key`` is claimed). A companion problem
        refuses the whole publish (``details.entity`` names the side) and nothing is written.
        The answer nests the companion version (``companion``)."""
        principal = self.require_principal(ctx)
        catalog_companion.companion_revision(request, with_companion)
        return await self._keyed(
            ctx,
            "publish_character",
            lambda _: catalog_characters.publish(
                self.db,
                character_id,
                request,
                principal=principal,
                ports=self.ports,
                with_companion=with_companion,
            ),
            material={
                "character_id": character_id,
                "body": _body(request),
                "with_companion": with_companion,
            },
        )

    async def archive_character(
        self, ctx: RequestContext, character_id: str
    ) -> catalog_characters.StatusChange:
        """Archive the entry: it still reads, but cannot be edited, published, or used to create
        a story (#119) until it is unarchived. Archiving an archived entry changes nothing."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "archive_character",
            lambda _: catalog_characters.archive(self.db, character_id, principal=principal),
            material={"character_id": character_id},
        )

    async def unarchive_character(
        self, ctx: RequestContext, character_id: str
    ) -> catalog_characters.StatusChange:
        """Restore an archived entry to ``published`` (``draft`` if never published); any other
        entry is left as it is."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "unarchive_character",
            lambda _: catalog_characters.unarchive(self.db, character_id, principal=principal),
            material={"character_id": character_id},
        )

    async def delete_character(
        self, ctx: RequestContext, character_id: str
    ) -> catalog_characters.DeletedCharacter:
        """Delete the entry and its versions, from any status, with a ``catalog_entry_deleted``
        audit row. Stories created from it keep their snapshot and provenance (FR-CAT-9)."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> catalog_characters.DeletedCharacter:
            async with self.db.connect() as conn:
                companions = await image_candidates.companions_of(conn, character_id)
                entries = [("character", character_id), *(("scenario", c) for c in companions)]
                checksums = await image_candidates.entry_checksums(conn, entries)
            deleted = await catalog_characters.delete(self.db, character_id, principal=principal)
            await self._collect(checksums)
            return deleted

        return await self._keyed(
            ctx, "delete_character", run, material={"character_id": character_id}
        )

    @refuses_nul()
    async def get_character(
        self,
        ctx: RequestContext,
        character_id: str,
        *,
        version: int | None = None,
        draft: bool = False,
        projection: catalog_characters.Projection = catalog_characters.Projection.CARD,
    ) -> catalog_characters.CharacterCard | catalog_characters.CharacterFull:
        """The latest published version (``version``: that one; ``draft``: the draft) as its
        public ``card`` (the default) or in ``full`` (FR-SCN-10). 422 ``not_published`` before
        the first publish (read the draft instead); 404 for an unknown entry or version."""
        return await catalog_characters.get(
            self.db, character_id, version=version, draft=draft, projection=projection
        )

    @refuses_nul()
    async def list_character_versions(
        self, ctx: RequestContext, character_id: str
    ) -> list[catalog_characters.VersionSummary]:
        """Every published version of the entry, oldest first: number, time and publisher."""
        return await catalog_characters.versions(self.db, character_id)

    @refuses_nul()
    async def get_companion(
        self,
        ctx: RequestContext,
        character_id: str,
        *,
        version: int | None = None,
        draft: bool = False,
        projection: catalog_characters.Projection = catalog_characters.Projection.CARD,
    ) -> scenario_models.ScenarioCard | scenario_models.ScenarioFull:
        """The character's companion scenario (FR-CAT-5; #116), as ``get_scenario`` reads it:
        its latest published version (``version``: that one; ``draft``: the draft), and its
        draft while it was never published. 404 for an unknown character or version."""
        return await catalog_characters.get_companion(
            self.db, character_id, version=version, draft=draft, projection=projection
        )

    # -- the scenario catalog (FR-SCN-1..4,10; FR-API-6; #108) --------------------------------
    # The same lifecycle as the character catalog's (``core.catalog.service``), deployment-scoped
    # the same way. Nothing here reads or changes a story (FR-CAT-9).

    async def create_scenario_draft(
        self, ctx: RequestContext, request: scenario_models.ScenarioCreate
    ) -> catalog_scenarios.ScenarioDraftWrite:
        """Create a scenario whose draft holds ``request``'s groups, at draft revision 1 and
        status ``draft`` (FR-SCN-1), owned by ``request.owner`` or else the requesting
        principal (FR-AUTH-5). The save rules (roles, references, seeds) apply: 422
        ``validation_error`` at the field; 422 ``cast_limit_exceeded`` above the deployment's
        ceiling (FR-SCN-4); 422 ``rating_retired``/``media_retired`` for a rating or media asset
        that cannot be referenced. Answers the draft in ``full``."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "create_scenario_draft",
            lambda _: catalog_scenarios.create(self.db, request, principal=principal),
            material={"body": _body(request)},
        )

    async def save_scenario_draft(
        self,
        ctx: RequestContext,
        scenario_id: str,
        patch: scenario_models.ScenarioPatch,
    ) -> catalog_scenarios.ScenarioDraftWrite:
        """Apply a JSON merge patch to the draft (``null`` removes a field, an array replaces
        the stored one), compared on ``patch.draft_revision``: a stale revision is 409
        ``draft_stale`` and changes nothing (FR-CAT-3); an archived scenario is 422
        ``entry_archived``. The merged draft keeps the save rules. Bumps the draft revision."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "save_scenario_draft",
            lambda _: catalog_scenarios.save(self.db, scenario_id, patch, principal=principal),
            material={
                "scenario_id": scenario_id,
                "body": patch.model_dump(mode="json", exclude_unset=True),
            },
        )

    async def publish_scenario(
        self,
        ctx: RequestContext,
        scenario_id: str,
        request: catalog_scenarios.PublishRequest,
    ) -> catalog_scenarios.Published:
        """Publish the draft as an immutable version ``n + 1`` (FR-SCN-1), compared on
        ``request.draft_revision`` like a save. The draft is validated (FR-SCN-5; #111): any
        error is 422 ``publish_invalid`` with ``details.report`` and nothing is written; the
        answer carries the report's warnings and the checks this deployment cannot run, and the
        version keeps the report. The draft stays equal to what was published, at the next
        revision."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "publish_scenario",
            lambda _: catalog_scenarios.publish(
                self.db, scenario_id, request, principal=principal, ports=self.ports
            ),
            material={"scenario_id": scenario_id, "body": _body(request)},
        )

    async def validate_scenario(
        self,
        ctx: RequestContext,
        scenario_id: str,
        request: catalog_scenarios.ValidateRequest | None = None,
        *,
        version: int | None = None,
    ) -> ValidationResult:
        """Validate the scenario's draft, or its published version ``version``, as a dry run
        (FR-SCN-5; #111): ``{valid, report}``, the report the same shape a publish answers,
        every check this deployment can run, and the others listed ``unavailable``. It writes
        nothing (no operation, version or key), so it takes no ``Idempotency-Key``. 404 for an
        unknown scenario or version; 409 ``draft_stale`` when ``request.draft_revision`` is no
        longer the draft's; 422 when both are named. Archived scenarios validate too."""
        return await catalog_scenarios.validate(
            self.db, scenario_id, request, version=version, ports=self.ports
        )

    async def archive_scenario(
        self, ctx: RequestContext, scenario_id: str
    ) -> catalog_scenarios.ScenarioStatusChange:
        """Archive the scenario: it still reads, but cannot be edited, published, or used to
        create a story (#119) until it is unarchived. Archiving an archived one changes
        nothing."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "archive_scenario",
            lambda _: catalog_scenarios.archive(self.db, scenario_id, principal=principal),
            material={"scenario_id": scenario_id},
        )

    async def unarchive_scenario(
        self, ctx: RequestContext, scenario_id: str
    ) -> catalog_scenarios.ScenarioStatusChange:
        """Restore an archived scenario to ``published`` (``draft`` if never published); any
        other is left as it is."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "unarchive_scenario",
            lambda _: catalog_scenarios.unarchive(self.db, scenario_id, principal=principal),
            material={"scenario_id": scenario_id},
        )

    async def delete_scenario(
        self, ctx: RequestContext, scenario_id: str
    ) -> catalog_scenarios.DeletedScenario:
        """Delete the scenario and its versions, from any status, with a
        ``catalog_entry_deleted`` audit row. Stories created from it keep their snapshot and
        provenance (FR-CAT-9)."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> catalog_scenarios.DeletedScenario:
            async with self.db.connect() as conn:
                checksums = await image_candidates.entry_checksums(
                    conn, [("scenario", scenario_id)]
                )
            deleted = await catalog_scenarios.delete(self.db, scenario_id, principal=principal)
            await self._collect(checksums)
            return deleted

        return await self._keyed(ctx, "delete_scenario", run, material={"scenario_id": scenario_id})

    @refuses_nul()
    async def get_scenario(
        self,
        ctx: RequestContext,
        scenario_id: str,
        *,
        version: int | None = None,
        draft: bool = False,
        projection: catalog_scenarios.Projection = catalog_scenarios.Projection.CARD,
    ) -> scenario_models.ScenarioCard | scenario_models.ScenarioFull:
        """The latest published version (``version``: that one; ``draft``: the draft) as its
        public ``card`` (the default) or in ``full`` (FR-SCN-10). 422 ``not_published`` before
        the first publish (read the draft instead); 404 for an unknown scenario or version."""
        return await catalog_scenarios.get(
            self.db, scenario_id, version=version, draft=draft, projection=projection
        )

    @refuses_nul()
    async def list_scenario_versions(
        self, ctx: RequestContext, scenario_id: str
    ) -> list[catalog_scenarios.VersionSummary]:
        """Every published version of the scenario, oldest first: number, time and publisher."""
        return await catalog_scenarios.versions(self.db, scenario_id)

    # -- the rating suggestion (FR-RATE-8; #121) --------------------------------------------------
    # Advisory: nothing reads its table (the import-linter contract
    # ``rating-suggestion-is-advisory``), and it writes nothing.

    async def suggest_ratings(
        self,
        ctx: RequestContext,
        entity_type: EntityType | str,
        entry_id: str,
        request: rating_suggestion.SuggestionRequest | None = None,
        *,
        include_retired: bool = False,
    ) -> rating_suggestion.RatingSuggestion:
        """Suggest ratings for a catalog character or scenario (FR-RATE-8): a table with one row
        for every rating (``include_retired``: the retired ones too), each ``appropriate`` or not
        and, for a no, every concern: the policy or description clause broken and the element
        that breaks it. ``request.version``: a published version or ``"draft"``; omitted, the
        latest published version, else the draft. Deterministic policies are evaluated
        directly, the rest through one ``rating_suggestion`` call per rating (a failed call
        leaves its row ``error`` set). Advisory (``advisory: true``): it changes no rating,
        blocks nothing, and nothing reads it. It writes nothing, so it takes no
        ``Idempotency-Key``. Its concerns quote private fields: an author-facing read. 404 for
        an unknown entry or version."""
        service = catalog_kinds.service_of(entity_type)
        kind: rating_suggestion.EntryType = (
            "character" if service.entity_type is EntityType.CHARACTER else "scenario"
        )
        version = None if request is None else request.version
        started = ctx.received_at if ctx.received_at is not None else time.monotonic()
        with model_metrics.recording() as calls:
            table = await rating_suggestion_driver.suggest(
                self.db,
                self.models,
                kind,
                entry_id,
                version,
                include_retired=include_retired,
            )
        return table.model_copy(
            update={
                "model_calls": [call.model_dump(mode="json") for call in calls.calls],
                "elapsed_ms": round((time.monotonic() - started) * 1000),
            }
        )

    # -- listing status and listings (FR-CAT-11, FR-API-6, FR-AUTH-8; #110) ----------------------
    # One method per operation for both catalog kinds (``entity_type`` ``character`` or
    # ``scenario``), each served by one route per kind. Nothing here gates on the listing status,
    # an owner, a relation or a label: a list filters by them only when asked.

    async def set_listing_status(
        self,
        ctx: RequestContext,
        entity_type: EntityType | str,
        entity_id: str,
        request: catalog_listing.ListingStatusRequest,
    ) -> catalog_listing.ListingStatusChange:
        """Set a catalog entry's listing status (FR-CAT-11) to ``request.value``, one of the
        deployment's ``listing_status_values`` (422 ``invalid_listing_status`` otherwise,
        checked before the call's ``Idempotency-Key`` is claimed). The change is recorded with
        the acting principal and time; a character's companion scenarios change with it, and a
        companion cannot change alone (422 ``companion_follows_character``). The current value
        changes nothing. Allowed in any status. The value gates nothing (FR-AUTH-8)."""
        principal = self.require_principal(ctx)
        service = catalog_kinds.service_of(entity_type)
        await catalog_listing.require_allowed(self.db, request.value)
        return await self._keyed(
            ctx,
            f"set_listing_status_{service.entity_type.value}",
            lambda _: service.set_listing_status(
                self.db, entity_id, request.value, principal=principal
            ),
            material={
                "entity_type": service.entity_type.value,
                "entity_id": entity_id,
                "body": _body(request),
            },
        )

    @refuses_nul("q", "label", "content_rating", "listing_status", "owner", "relation")
    async def search_catalog(
        self,
        ctx: RequestContext,
        entity_type: EntityType | str,
        *,
        q: str | None = None,
        label: str | Sequence[str] = (),
        content_rating: str | None = None,
        listing_status: str | None = None,
        owner: str | None = None,
        relation: str | Sequence[str] = (),
        status: EntryStatus | str | None = None,
        include_companions: bool = False,
        limit: int = catalog_search.DEFAULT_PAGE,
        cursor: str | None = None,
    ) -> catalog_search.CatalogPage:
        """A page of catalog characters or scenarios as cards (FR-API-6): the ``published``
        ones (``status``: the ``draft`` or ``archived`` ones), newest first, every owner and
        listing status included. ``q`` searches the latest published version's public card
        (best match first, with each card's ``rank``); ``label`` (one, or several that must all
        hold), ``content_rating``, ``listing_status``, ``owner`` and ``relation``
        (``name:principal``, or ``name:`` for any principal; one, or several that must all
        hold) narrow the list only when given (FR-AUTH-8). A plain string ``label`` or
        ``relation`` is one value, as one query parameter is. Companion scenarios are listed
        only with ``include_companions``. ``cursor`` (a page's ``next_cursor``) continues with
        the same filters. An entry a pending catalog-scope erasure reaches is left out until it
        has been reapplied (#346), so a page may hold fewer than ``limit``."""
        service = catalog_kinds.service_of(entity_type)
        query = catalog_search.catalog_query(
            q=q,
            labels=label,
            content_rating=content_rating,
            listing_status=listing_status,
            owner=owner,
            relations=relation,
            status=status,
            include_companions=include_companions,
        )
        page = await catalog_search.search(self.db, service, query, limit=limit, cursor=cursor)
        kind = (
            catalog_block.CHARACTER
            if service.entity_type is EntityType.CHARACTER
            else catalog_block.SCENARIO
        )
        if (block := await self._catalog_block()) is None:
            return page
        return dataclasses.replace(
            page, items=[i for i in page.items if not block.hides(kind, str(i.id))]
        )

    # -- personas (FR-CAT-6, FR-AUTH-5; FR-API-6; #114) -----------------------------------------
    # Deployment-scoped like the catalog: each write is one transaction recording a story-less
    # ``control`` operation, keyed per deployment. Nothing here reads or changes a story: a story
    # keeps the snapshot of the persona it was created with.

    async def create_persona(
        self, ctx: RequestContext, request: catalog_personas.PersonaCreate
    ) -> catalog_personas.PersonaWrite:
        """Save a persona (FR-CAT-6) owned by ``request.owner`` or else the requesting principal
        (FR-AUTH-5); 409 ``persona_name_taken`` when the owner has one of that name (ignoring
        case)."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "create_persona",
            lambda _: catalog_personas.create(self.db, request, principal=principal),
            material={"body": _body(request)},
        )

    @refuses_nul()
    async def get_persona(self, ctx: RequestContext, persona_id: str) -> catalog_personas.Persona:
        """The persona; 404 for an unknown one."""
        return await catalog_personas.get(self.db, persona_id)

    @refuses_nul("owner", "relation", "cursor")
    async def list_personas(
        self,
        ctx: RequestContext,
        *,
        owner: str | None = None,
        relation: str | Sequence[str] = (),
        limit: int = catalog_personas.DEFAULT_PAGE,
        cursor: str | None = None,
    ) -> catalog_personas.PersonaPage:
        """A page of personas, newest first: every principal's unless ``owner`` (a principal)
        or ``relation`` (``name:principal``, or ``name:`` for any principal; one, or several that
        must all hold) narrow it (FR-AUTH-8). A plain string ``relation`` is one value.
        ``cursor`` (a page's ``next_cursor``) continues with the same filters. A persona a
        pending catalog-scope erasure reaches is left out until it has been reapplied (#346)."""
        values = (relation,) if isinstance(relation, str) else tuple(relation)
        refuse_nul({"owner": owner, "relation": list(values), "cursor": cursor}, ("query",))
        page = await catalog_personas.list_personas(
            self.db,
            owner=ownership.owner_filter(owner),
            relations=[
                ownership.parse_relation_filter(value, field=f"query.relation[{index}]")
                for index, value in enumerate(values)
            ],
            limit=limit,
            cursor=cursor,
        )
        if (block := await self._catalog_block()) is None:
            return page
        return dataclasses.replace(
            page, items=[p for p in page.items if not block.hides(catalog_block.PERSONA, p.id)]
        )

    async def update_persona(
        self, ctx: RequestContext, persona_id: str, patch: catalog_personas.PersonaPatch
    ) -> catalog_personas.PersonaWrite:
        """Edit the persona with a JSON merge patch, last write wins: ``null`` removes
        ``gender`` and is 422 for a required field; 409 ``persona_name_taken`` for a name its
        owner already uses. An edit that changes nothing records nothing. Stories created with
        the persona keep their snapshot (FR-CAT-6)."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "update_persona",
            lambda _: catalog_personas.update(self.db, persona_id, patch, principal=principal),
            material={"persona_id": persona_id, "body": patch.document()},
        )

    async def delete_persona(
        self, ctx: RequestContext, persona_id: str
    ) -> catalog_personas.DeletedPersona:
        """Delete the persona (a hard delete) with its relations, recorded with a
        ``persona_deleted`` audit row; stories created with it keep their snapshot
        (FR-CAT-6)."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "delete_persona",
            lambda _: catalog_personas.delete(self.db, persona_id, principal=principal),
            material={"persona_id": persona_id},
        )

    # -- ownership (FR-AUTH-5,6,8; #104) --------------------------------------------------------
    # One owner and any number of relations per story, catalog character, scenario, persona,
    # media asset and engine profile: recorded for listing, attribution and offboarding, and
    # never consulted by any other call. Keyed per deployment; allowed in any state (an
    # archived story, a turn in flight). On a story, the expected revision is checked first.

    async def _ownership_write[T](
        self,
        ctx: RequestContext,
        method: str,
        entity_type: EntityType,
        entity_id: str,
        write: Callable[[str], Awaitable[T]],
        material: Mapping[str, Any],
    ) -> T:
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> T:
            if entity_type is EntityType.STORY:
                await self.check_expected_revision(ctx, entity_id)
            return await write(principal)

        return await self._keyed(
            ctx,
            f"{method}_{entity_type.value}",
            run,
            material={"entity_type": entity_type.value, "entity_id": entity_id, **material},
        )

    async def transfer_owner(
        self,
        ctx: RequestContext,
        entity_type: EntityType | str,
        entity_id: str,
        request: ownership.OwnerTransferRequest,
    ) -> ownership.OwnerTransfer:
        """Make ``request.principal`` the entity's owner (FR-AUTH-5), recorded with the acting
        principal and time. A character's companion scenario moves with it; a companion cannot
        be transferred alone (422 ``companion_follows_character``). A transfer to the current
        owner changes nothing. Ownership confers no permission (FR-AUTH-8)."""
        self.require_principal(ctx)
        kind = ownership.entity_type_of(entity_type)

        async def transfer(principal: str) -> ownership.OwnerTransfer:
            # A persona's name is unique per owner (#114): a transfer that would give the new
            # owner two of one name is 409 ``persona_name_taken``.
            with catalog_personas.name_conflicts(
                request.principal, field="body.principal", persona_id=entity_id
            ):
                return await ownership.transfer_owner(
                    self.db, kind, entity_id, request.principal, principal=principal
                )

        return await self._ownership_write(
            ctx, "transfer_owner", kind, entity_id, transfer, {"body": _body(request)}
        )

    async def add_relation(
        self,
        ctx: RequestContext,
        entity_type: EntityType | str,
        entity_id: str,
        request: ownership.RelationRequest,
    ) -> ownership.RelationWrite:
        """Relate ``request.principal`` to the entity as ``request.relation`` (FR-AUTH-6),
        recorded with the acting principal; a relation that exists is answered as it is. The
        name is never interpreted: a relation grants nothing (FR-AUTH-8)."""
        self.require_principal(ctx)
        kind = ownership.entity_type_of(entity_type)
        return await self._ownership_write(
            ctx,
            "add_relation",
            kind,
            entity_id,
            lambda principal: ownership.add_relation(
                self.db,
                kind,
                entity_id,
                request.principal,
                request.relation,
                principal=principal,
            ),
            {"body": _body(request)},
        )

    async def remove_relation(
        self,
        ctx: RequestContext,
        entity_type: EntityType | str,
        entity_id: str,
        relation: str,
        principal: str,
    ) -> ownership.RelationRemoved:
        """Remove the entity's ``relation`` to ``principal``, recorded with the acting
        principal; 404 ``not_found`` when there is no such relation."""
        self.require_principal(ctx)
        kind = ownership.entity_type_of(entity_type)
        name = ownership.path_relation(relation)
        related = ownership.path_principal(principal)
        return await self._ownership_write(
            ctx,
            "remove_relation",
            kind,
            entity_id,
            lambda actor: ownership.remove_relation(
                self.db, kind, entity_id, related, name, principal=actor
            ),
            {"relation": name, "principal": related},
        )

    @refuses_nul()
    async def list_relations(
        self, ctx: RequestContext, entity_type: EntityType | str, entity_id: str
    ) -> ownership.Relations:
        """The entity's owner and its relations, by relation name, then principal."""
        return await ownership.list_relations(
            self.db, ownership.entity_type_of(entity_type), entity_id
        )

    # -- principals: lookup and offboarding (FR-AUTH-7; #117) ----------------------------------
    # A principal is opaque and never resolved: a lookup of one nothing names is empty. The
    # offboarding request is deployment-scoped and keyed per deployment; its job runs as
    # ``system``.

    @refuses_nul("principal_id", "cursors")
    async def lookup_principal(
        self,
        ctx: RequestContext,
        principal_id: str,
        *,
        limit: int = principals.DEFAULT_LIMIT,
        cursors: Mapping[str, str] | None = None,
    ) -> principals.PrincipalLookup:
        """Every entity linked to ``principal_id`` (FR-AUTH-7), by type: what it owns (a
        character with its companion; companions are not listed as scenarios) and what names it
        in a relation (with the relations' names), each type a page of up to ``limit`` with its
        count, newest first. ``cursors`` maps a page (``stories``, ``related.stories``, …) to its
        previous page's ``next_cursor``. An unknown principal answers empty pages. A story the
        erasure reconciler holds blocked is listed without its name (#359); the ledger is
        compared first, as for ``list_stories`` (#360). So is a catalog entry, persona or
        media asset a pending catalog-scope erasure reaches (#346)."""
        found = principals.lookup_principal_id(principal_id)
        given = dict(cursors or {})
        refuse_nul({"principal": found, "cursors": given}, ("query",))
        if not self._erasure_marked:
            await self._mark_erasures()
        lookup = await principals.lookup(self.db, found, limit=limit, cursors=given)
        if (block := await self._catalog_block()) is None:
            return lookup
        return principals.without_names(lookup, block.hides)

    async def offboard_principal(
        self, ctx: RequestContext, request: offboarding.OffboardingRequest
    ) -> OffboardingResult:
        """Offboard ``request.principal`` (FR-AUTH-7): apply each type's action (``delete``,
        ``transfer`` to ``request.transfer_to``, or ``keep``; relations ``remove`` or ``keep``)
        to a snapshot of what it owns and is related to, taken now. A dry run, or a request
        whose plan warns (a shared story, a profile or media asset others use, the default
        profile) without ``ignore_warnings``, answers the plan (``applied`` false), writes
        nothing and releases its key. Otherwise the offboarding is enqueued as one background
        job (``OffboardingQueued``, REST 202) under the request's ``Idempotency-Key``: a retry
        answers the same job. 422 ``principal_reserved``, ``transfer_target_required`` or
        ``transfer_target_invalid`` for a request that cannot run; 409
        ``offboarding_in_progress`` while the principal has one queued or running."""
        actor = self.require_principal(ctx)
        offboarding.check_request(request)

        async def run(
            _: RequestContext,
        ) -> offboarding.OffboardingPlan | offboarding.OffboardingQueued:
            async with self.db.begin() as conn:
                await offboarding.lock_principal(conn, request.principal)
                await offboarding.refuse_active(conn, request.principal)
                planned = await offboarding.plan(conn, request)
                revision = await offboarding.config_revision(conn)
                if request.dry_run or (planned.warnings and not request.ignore_warnings):
                    return offboarding.OffboardingPlan(
                        counts=planned.counts,
                        warnings=planned.warnings,
                        config_revision=revision,
                    )
                job_id = await job_queue.enqueue(
                    conn, offboarding_job.OFFBOARDING_KIND, offboarding_job.OffboardingPayload()
                )
                operation_id = await control_ops.record_control_operation(conn, actor=actor)
                await offboarding.create(
                    conn,
                    job_id,
                    request,
                    planned,
                    created_by=actor,
                    operation_id=operation_id,
                )
                return offboarding.OffboardingQueued(
                    job_id=job_id,
                    counts=planned.counts,
                    warnings=planned.warnings,
                    config_revision=revision,
                )

        return await self._keyed(
            ctx,
            "offboard_principal",
            run,
            material={"body": request.model_dump(mode="json")},
            keep=offboarding.stored,
        )

    @refuses_nul()
    async def get_offboarding(
        self, ctx: RequestContext, job_id: str
    ) -> offboarding.OffboardingView:
        """An offboarding's status, progress and request, and once it ends its report: every
        entity deleted, transferred, removed, kept or skipped, and what is still linked to the
        principal (FR-AUTH-7). 404 for an unknown job (or a purged report)."""
        return await offboarding.get(self.db, job_id)

    # -- image jobs (FR-IMG-3,4; #256) --------------------------------------------------------

    @refuses_nul()
    async def get_image_job(
        self,
        ctx: RequestContext,
        job_id: str,
        *,
        wait: int | None = None,
        since_status: str | None = None,
    ) -> image_jobs.ImageJobView:
        """An image job's state: kind, status, ``status_reason`` (a bare code), ``asset_ids``
        (a story job) or ``candidate_ids`` (a catalog job), ``[]`` until it succeeds, how many
        provider attempts it made, its timestamps and, when it failed on a policy, the
        ``policy_ids``. With ``wait`` (1 to 30 seconds) the read is a long poll: it answers
        once the status differs from ``since_status`` (default: the status when the read
        began) or when the wait ends, whichever is first. 422 ``validation_error`` for a
        ``wait`` outside 1..30 or an unknown ``since_status``; 503 ``too_many_waiters`` when
        this process already holds 200 long polls; 404 ``image_job_not_found``."""
        return await image_jobs.get_job(
            self.db, self.image_waiters, job_id, wait=wait, since_status=since_status
        )

    async def cancel_image_job(self, ctx: RequestContext, job_id: str) -> image_jobs.ImageJobView:
        """Cancel a queued or running image job: it ends ``cancelled``, a worker running it is
        fenced and promotes nothing, and its staged bytes are deleted. A job that already
        ended is answered unchanged, so a repeat changes nothing: the cancel is idempotent by
        design and takes no ``Idempotency-Key`` (docs/02 §9). It needs only the service
        credential: ownership gates nothing. 404 ``image_job_not_found``."""
        await image_jobs.cancel_job(self.image_runtime(), job_id)
        async with self.db.connect() as conn:
            return await image_jobs.read_view(conn, job_id)

    # -- image usage and cost (FR-IMG-11; #269) -----------------------------------------------

    @refuses_nul()
    async def get_image_usage(
        self,
        ctx: RequestContext,
        *,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> image_costs.DeploymentUsage:
        """The deployment's image usage and cost per local day (``deployment_time_zone``),
        ``from_date`` to ``to_date`` inclusive (default: the last 30 days through today, at most
        366 days; 422 ``invalid_range`` otherwise), every retained day listed (zeros included)
        and the range's totals: outputs used, overage, extra outputs, reserved (held now),
        ambiguous sends, the ``unknown`` and ``zero`` cost attempts, and the known costs per
        currency (never mixed or converted). Days the accounting retention purged are left out
        (``retained_from``). A deleted story's costs stay in. Needs only the service credential."""
        async with self.db.connect() as conn:
            return await image_costs.deployment_usage(conn, from_date, to_date)

    @refuses_nul()
    async def get_story_image_usage(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> image_costs.ScopedUsage:
        """A story's image usage and cost, from its reservation records and cost rows: all-time
        totals and the active local days of the range (the same range rules as
        ``get_image_usage``). There are no story limits. 404 for an unknown or deleted story
        (its costs stay in the deployment's report)."""
        async with self.db.connect() as conn:
            found = await conn.scalar(
                select(stories_table.c.id).where(stories_table.c.id == story_id)
            )
            if found is None:
                raise StoryNotFound(f"story {story_id} does not exist", {"story_id": story_id})
            return await image_costs.story_usage(conn, story_id, from_date, to_date)

    @refuses_nul()
    async def get_entry_image_usage(
        self,
        ctx: RequestContext,
        *,
        character_id: str | None = None,
        scenario_id: str | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
    ) -> image_costs.ScopedUsage:
        """A catalog entry's image usage (its entry counters) and cost (its catalog jobs' cost
        rows): all-time totals, the active local days of the range (the same range rules as
        ``get_image_usage``) and today's entry limit (``image_limit_entry_day``, used, reserved
        and remaining). Name exactly one of ``character_id`` and ``scenario_id``. 404 for an
        unknown or deleted entry."""
        kind, entry_id = catalog_images.entry_of(character_id, scenario_id)
        async with self.db.connect() as conn:
            await catalog_images.require_entry(conn, kind, entry_id)
            return await image_costs.entry_usage(conn, kind, entry_id, from_date, to_date)

    # -- image prompts (FR-IMG-2, FR-CAT-4; #259) ----------------------------------------------

    async def _image_deployment(self) -> ImageGenerationParams | None:
        """The configured image adapter's params, or ``None`` when none is configured."""
        config = await self.models.images.config()
        if image_registry.missing_of(config) is not None:
            return None
        return config.image_params or ImageGenerationParams()

    async def build_image_prompt(
        self, ctx: RequestContext, request: prompt_builder.ImagePromptRequest
    ) -> prompt_builder.BuiltImagePrompt:
        """Build a catalog image's prompt and its parameters without generating (FR-IMG-2):
        from the entry's draft (``target.draft``), a published ``target.version``, or its latest
        published version, using only what anyone browsing could see (the appearance, the
        apparent age band and never the age, the ``perceivable`` references, the visual style
        and the rating's image guidance). Then #257's prompt check runs on it. It creates no
        job, reservation or cost row, and needs no image adapter. 404 for an unknown entry or
        version; 422 ``not_published``, ``validation_error`` (a purpose the kind's images
        cannot have, a missing true age, rating or appearance) or ``guardrail_violation`` (the
        refused prompt is never returned); 503 ``image_prompt_unavailable``,
        ``model_unavailable`` or ``erasure_pending``. A story target (``kind: story``, #263):
        ``_build_story_image_prompt``."""
        target = request.target
        if isinstance(target, prompt_builder.StoryImagePromptTarget):
            return await self._build_story_image_prompt(ctx, target)
        assert request.purpose is not None  # noqa: S101 - the body's validator requires it
        await self._catalog_gate(target.kind, target.id)
        deployment = await self._image_deployment()
        async with self.db.connect() as conn, conn.begin():
            resolved = await image_perceived.resolve_target(
                conn, target.kind, target.id, draft=target.draft, version=target.version
            )
            view = await prompt_builder.build_catalog_image_inputs(
                conn,
                target.kind,
                target.id,
                version=resolved.version,
                draft_revision=resolved.draft_revision,
                purpose=request.purpose,
                deployment=deployment,
            )
        built = await prompt_builder.write_image_prompt(self.models, view)
        origin: dict[str, Any] = {
            "entry_kind": target.kind,
            "entry_id": target.id,
            "version": resolved.version,
            "draft_revision": resolved.draft_revision,
        }
        await image_safety.check_image_prompt(
            self.image_runtime(),
            image_jobs.PromptCheck(
                kind=ImageJobKind.CATALOG,
                target={"entry_kind": target.kind, "entry_id": target.id},
                origin=origin,
                request=image_jobs.ImageJobRequest(
                    prompt=built.prompt, negative_prompt=built.negative_prompt
                ),
                principal=ctx.principal or SYSTEM_PRINCIPAL,
            ),
        )
        return prompt_builder.BuiltImagePrompt(
            prompt=built.prompt,
            negative_prompt=built.negative_prompt,
            seed=built.seed,
            reference_image_ids=list(built.reference_image_ids),
            size=built.size,
            aspect_ratio=built.aspect_ratio,
            target=prompt_builder.ResolvedTarget(
                kind=target.kind,
                id=target.id,
                version=resolved.version,
                draft_revision=resolved.draft_revision,
            ),
            # FR-IMG-9 (#266): a catalog character's images depict the character itself.
            depicted_subjects=[prompt_builder.CatalogDepicted(id=target.id)]
            if target.kind == "character"
            else [],
        )

    async def _build_story_image_prompt(
        self, ctx: RequestContext, target: prompt_builder.StoryImagePromptTarget
    ) -> prompt_builder.BuiltImagePrompt:
        """A story image's prompt built without generating (FR-IMG-2,8; #263): from the same
        filtered inputs a generation request builds from, through the same protected match (one
        rewrite, then 422 ``viewpoint_protected_content``) and #257's prompt check. Read-only:
        it works on a paused story and takes no key, reservation or job. 404 for an unknown
        story; 422 ``position_invalid``, ``viewpoint_invalid``, ``camera_pov_invalid``,
        ``camera_pov_not_present``, ``viewpoint_perceived_nothing``; 503
        ``erasure_pending``."""
        await self._erasure_gate(target.story_id)
        async with self.db.connect() as conn:
            placement = await story_images.place_at(
                conn,
                target.story_id,
                target.position,
                target.audience_viewpoint,
                target.camera_pov,
                at="body.target",
            )
            view, matcher = await self._story_image_view(conn, placement, at="body.target")
        built = await prompt_builder.write_story_image_prompt(self.models, view, matcher)
        depicted = _builder_subjects(view)
        await image_safety.check_image_prompt(
            self.image_runtime(),
            image_jobs.PromptCheck(
                kind=ImageJobKind.STORY,
                target=story_image_target.target_of(placement),
                origin=story_image_target.origin_of(
                    placement,
                    operation_id=new_ulid(),
                    timeline_revision=0,
                    position=target.position,
                ),
                request=image_jobs.ImageJobRequest(
                    prompt=built.prompt,
                    negative_prompt=built.negative_prompt,
                    depicted_subjects=depicted,
                ),
                principal=ctx.principal or SYSTEM_PRINCIPAL,
                viewpoint=placement.audience_viewpoint,
            ),
        )
        return prompt_builder.BuiltImagePrompt(
            prompt=built.prompt,
            negative_prompt=built.negative_prompt,
            seed=built.seed,
            reference_image_ids=list(built.reference_image_ids),
            size=None,
            aspect_ratio=None,
            target=target,
            depicted_subjects=[
                prompt_builder.StoryDepicted(id=i) for i in _asset_subject_ids(view)
            ],
            viewpoint_basis="filtered_inputs",
        )

    async def _story_image_view(
        self, conn: AsyncConnection, placement: story_images.Placement, *, at: str
    ) -> tuple[prompt_builder.PerceivedView, story_perceived.ViewpointMatcher]:
        """A placement's perceived inputs and protected match (``targets.story.perceived_view``,
        shared with #265's automatic jobs)."""
        return await story_image_target.perceived_view(conn, placement, at=at)

    async def draft_base_appearance_prompt(
        self, ctx: RequestContext, character_id: str, draft_revision: int | None = None
    ) -> prompt_builder.DraftedBaseAppearance:
        """Draft a catalog character's ``visual_identity.base_appearance_prompt`` from its
        draft's appearance (FR-CAT-4), with the ``image_prompt`` purpose, and return it with the
        draft's revision without saving it. The author saves it, and may edit it, through an
        ordinary draft save. The text states no exact age, no age band and no restricted
        detail: a drafted text that does is regenerated once, then 503
        ``image_prompt_unavailable``. 404 for an unknown character; 409 ``draft_stale`` for a
        stale ``draft_revision``; 422 ``validation_error`` (``definition.appearance``) without
        an appearance."""
        async with self.db.connect() as conn:
            inputs = await image_perceived.base_appearance_inputs(
                conn, character_id, draft_revision
            )
        drafted = await prompt_builder.draft_base_appearance_prompt(self.models, inputs)
        return prompt_builder.DraftedBaseAppearance(
            base_appearance_prompt=drafted, draft_revision=inputs.draft_revision
        )

    # -- catalog image candidates (FR-IMG-4,7; #260) ------------------------------------------
    # One method per operation for both kinds, naming its entry ``character_id=`` or
    # ``scenario_id=`` (so the catalog gate, #346, applies), each served by one route per kind.
    # Attaching a candidate is an ordinary draft save naming ``{candidate_id}``.

    async def _collect(self, checksums: Sequence[str]) -> None:
        """Delete each blob no asset row names any more (#105's checksum-guarded delete), once
        the write that freed it committed; a failure is left to the media sweep's orphan
        step."""
        for checksum in checksums:
            try:
                await media_sweep.collect_blob(self.db, self.media, checksum)
            except Exception as exc:
                logger.warning("blob not collected after commit: %s", type(exc).__name__)

    async def request_catalog_images(
        self,
        ctx: RequestContext,
        request: catalog_images.CatalogImageRequest,
        *,
        character_id: str | None = None,
        scenario_id: str | None = None,
    ) -> catalog_images.CatalogImagesQueued:
        """Generate ``request.n`` private candidate images for a catalog character's
        ``primary`` or ``gallery`` image or a scenario's ``cover`` (FR-IMG-7), from its draft's
        perceivable inputs (#259) under its rating's guidance and image policies (#257): 202
        ``{job_id, status: queued}``; follow it at ``GET /image-jobs/{id}``, which ends
        ``candidates_ready`` with the ``candidate_ids`` (or ``failed`` when none passed). The
        job records the draft revision and image-input fingerprint it was built from. Nothing
        is attached: an author attaches a candidate with a draft save naming
        ``{candidate_id}``. Refused before any job, reservation or provider call: 404 for an
        unknown entry, 422 ``entry_archived``, 409 ``not_configured`` without an image adapter,
        409 ``image_check_unconfigured`` while an image-output policy applies and
        ``image_check`` is unset, 422 for a ``slot`` the kind's images cannot have, the
        builder's 422 and 503 and the prompt check's 422 ``guardrail_violation``; and 409
        ``image_limit_reached`` or 422 ``images_disabled`` when ``n`` outputs do not fit the
        deployment's or the entry's daily image limit (#262; the reservation is made with the
        job, in one transaction). Idempotent
        under its key (deployment-scoped); the request never saves or advances the draft."""
        principal = self.require_principal(ctx)
        kind, entry_id = catalog_images.entry_of(character_id, scenario_id)
        if request.slot not in image_candidates.SLOTS[kind]:
            allowed = ", ".join(sorted(image_candidates.SLOTS[kind]))
            raise InvalidRequest(
                f"a {kind}'s image slot is one of {allowed}", {"field": "body.slot"}
            )

        async def run(_: RequestContext) -> catalog_images.CatalogImagesQueued:
            async with self.db.connect() as conn:
                await catalog_images.require_editable(conn, kind, entry_id)
            await image_jobs.require_generation(self.models, self.db)
            settings = await read_section(self.db, ImageJobSettings)
            deployment = await self._image_deployment()
            async with self.db.connect() as conn, conn.begin():
                resolved = await image_perceived.resolve_target(conn, kind, entry_id, draft=True)
                document, _rating = await image_perceived.entry_document(conn, resolved)
                view = await prompt_builder.build_catalog_image_inputs(
                    conn,
                    kind,
                    entry_id,
                    draft_revision=resolved.draft_revision,
                    purpose=request.slot,
                    deployment=deployment,
                )
                fingerprint = await image_candidates.image_input_fingerprint(
                    conn, kind, entry_id, document
                )
            built = await prompt_builder.write_image_prompt(self.models, view)
            job_request = image_jobs.ImageJobRequest(
                prompt=built.prompt,
                negative_prompt=built.negative_prompt,
                n=request.n or settings.catalog_candidates_n,
                seed=built.seed,
                size=built.size,
                aspect_ratio=None if built.size is not None else built.aspect_ratio,
                reference_image_ids=tuple(built.reference_image_ids)[:MAX_REFERENCE_IMAGES],
            )
            metadata = document.get("metadata") if isinstance(document, Mapping) else None
            rating = metadata.get("content_rating_id") if isinstance(metadata, Mapping) else None
            prepared = await image_jobs.prepare_image_job(
                self.image_runtime(),
                ImageJobKind.CATALOG,
                {
                    "entry_kind": kind,
                    "entry_id": entry_id,
                    "slot": request.slot,
                    "content_rating_id": rating,
                },
                {
                    "entry_kind": kind,
                    "entry_id": entry_id,
                    "draft_revision": resolved.draft_revision,
                    "image_input_fingerprint": fingerprint,
                },
                job_request,
                principal,
            )
            async with self.db.begin() as conn:
                queued = await image_jobs.insert_image_job(conn, prepared, ctx.idempotency_key)
                revision = await catalog_service.config_revision(conn)
            return catalog_images.CatalogImagesQueued(queued.job_id, revision)

        return await self._keyed(
            ctx,
            f"request_catalog_images_{kind}",
            run,
            material={
                "entry_kind": kind,
                "entry_id": entry_id,
                "body": request.model_dump(mode="json", exclude_unset=True),
            },
        )

    async def request_subject_images(
        self, ctx: RequestContext, request: subject_images.SubjectImageRequest
    ) -> subject_images.SubjectImagesQueued:
        """Generate ``request.n`` (1 to 4) images of a consumer-described subject that is in no
        story or catalog (FR-IMG-14; #830): 202 ``{job_id, status: queued}``; follow it at
        ``GET /image-jobs/{id}``, which ends ``completed`` with the ``asset_ids`` and the
        ``failures`` (``{index, reason}`` per output not stored), or ``failed`` when none
        passed. The prompt is built by ``image_prompt`` from the description and style (the true
        age only as its apparent age band), or is the consumer's own ``prompt`` with its written
        ages removed and nothing added (#1017, ADR-214; no ``image_prompt`` call), and is checked
        before any generation against the
        global and the rating's image-prompt policies with the declared true age, together
        with the description and style (FR-IMG-3, FR-GUARD-11); figure classification and the
        output check run on every image, and a failing one is never stored. Each passing image
        is a live media asset owned by the caller (``origin: subject``), kept until it is
        deleted or its owner is offboarded (ADR-186) and usable as a story character's image.
        Optional ``reference_image_ids`` (#1020, ADR-215) send 1 to 4 earlier subject images of
        the same subject to the image model as references, and the new images keep their
        subject's id (``subject_images.check_references``).
        Refused before any job, reservation or provider call: 409 ``not_configured`` without
        an image adapter, 409 ``image_check_unconfigured`` while an image-output policy applies
        and ``image_check`` is unset, 422 for a reference that is not the caller's live subject
        image of the same true age and subject (before any model call), 422 for an unknown or
        retired ``content_rating`` (the
        deployment default is read now), 503 ``image_prompt_unavailable``, 422
        ``guardrail_violation`` (its audit row names the subject's id, never its label) or 503
        ``model_unavailable`` from the prompt check, and 409 ``image_limit_reached`` or 422
        ``images_disabled`` from the deployment's daily image limit. Idempotent under its key
        (deployment-scoped)."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> subject_images.SubjectImagesQueued:
            await image_jobs.require_generation(self.models, self.db)
            async with self.db.connect() as conn:
                # #1020: the references are judged first, so a refused one costs no model call.
                references = await subject_images.check_references(conn, request, principal)
                rating = await subject_images.subject_rating(conn, request.content_rating)
            deployment = await self._image_deployment()
            consumer = subject_images.prompt_override(request, deployment)
            if consumer is not None:
                # #1017: the consumer wrote the whole prompt; no ``image_prompt`` call.
                job_request = image_jobs.ImageJobRequest(
                    prompt=consumer.prompt,
                    n=request.n,
                    size=consumer.size,
                    aspect_ratio=None if consumer.size is not None else consumer.aspect_ratio,
                    reference_image_ids=() if references is None else references.ids,
                )
            else:
                view = subject_images.subject_view(request, rating.guidance, deployment)
                built = await prompt_builder.write_image_prompt(self.models, view)
                job_request = image_jobs.ImageJobRequest(
                    prompt=built.prompt,
                    negative_prompt=built.negative_prompt,
                    n=request.n,
                    size=built.size,
                    aspect_ratio=None if built.size is not None else built.aspect_ratio,
                    reference_image_ids=built.reference_image_ids,
                )
            # #1020: images made from references keep their subject's id.
            subject_id = new_ulid() if references is None else references.subject_id
            prepared = await image_jobs.prepare_image_job(
                self.image_runtime(),
                ImageJobKind.SUBJECT,
                subject_images.job_target(subject_id, rating.rating_id, rating.version_id),
                subject_images.job_origin(subject_id, request),
                job_request,
                principal,
                extra_params=subject_images.job_params(request),
            )
            async with self.db.begin() as conn:
                queued = await image_jobs.insert_image_job(conn, prepared, ctx.idempotency_key)
                revision = await catalog_service.config_revision(conn)
            return subject_images.SubjectImagesQueued(queued.job_id, revision)

        return await self._keyed(
            ctx,
            "request_subject_images",
            run,
            material={"body": request.model_dump(mode="json", exclude_unset=True)},
        )

    @refuses_nul()
    async def list_image_candidates(
        self,
        ctx: RequestContext,
        *,
        character_id: str | None = None,
        scenario_id: str | None = None,
        job_id: str | None = None,
        limit: int = image_candidates.LIST_DEFAULT,
        cursor: str | None = None,
    ) -> image_candidates.CandidatePage:
        """The entry's live candidates (FR-IMG-7), oldest first (generation order), by
        ``job_id`` when given (an unknown job: an empty page), ``limit`` 1 to 50 a page: each
        with its slot, job, draft revision, expiry, whether it is ``stale`` (its image-input
        fingerprint differs from the draft's now) and its image's metadata, check and
        generation metadata. A candidate past its expiry is left out before the expiry task
        deletes it. 404 for an unknown entry."""
        kind, entry_id = catalog_images.entry_of(character_id, scenario_id)
        async with self.db.connect() as conn:
            entry = await catalog_images.require_entry(conn, kind, entry_id)
            current = await image_candidates.image_input_fingerprint(
                conn, kind, entry_id, entry.draft
            )
            return await image_candidates.list_for_entry(
                conn,
                kind,
                entry_id,
                current_fingerprint=current,
                job_id=job_id,
                limit=limit,
                cursor=cursor,
            )

    @refuses_nul()
    async def get_image_candidate_content(
        self,
        ctx: RequestContext,
        candidate_id: str,
        *,
        character_id: str | None = None,
        scenario_id: str | None = None,
        byte_range: media.ByteRange | None = None,
        if_none_match: str | Sequence[str] = (),
        if_range: str | None = None,
        with_bytes: bool = True,
    ) -> media.MediaContent:
        """A live candidate's bytes, opened as ``get_media_content`` opens an asset's (``Range``,
        ``If-None-Match``, ``If-Range``; FR-MEDIA-3), marked ``private`` (REST sends
        ``Cache-Control: private, no-store``). 404 ``not_found`` for an unknown entry and for a
        candidate that is unknown, another entry's, attached, discarded or expired alike."""
        kind, entry_id = catalog_images.entry_of(character_id, scenario_id)
        async with self.db.connect() as conn:
            await catalog_images.require_entry(conn, kind, entry_id)
            live = await image_candidates.live_candidate(conn, kind, entry_id, candidate_id)
        return await media.open_content(
            self.db,
            self.media,
            live.asset_id,
            candidate=True,
            byte_range=byte_range,
            if_none_match=if_none_match,
            if_range=if_range,
            with_bytes=with_bytes,
        )

    @refuses_nul()
    async def get_image_candidate_url(
        self,
        ctx: RequestContext,
        candidate_id: str,
        *,
        character_id: str | None = None,
        scenario_id: str | None = None,
        ttl: int | None = None,
    ) -> media.MediaUrl:
        """A short-lived URL that serves a live candidate's bytes without the service
        credential, valid ``ttl`` seconds (at most, and by default, ``media_signed_url_ttl``):
        on S3 the store's presigned GET; on the local store Epistrel's signed ``GET
        /media/{asset_id}/content?exp=&sig=`` under ``public_base_url``, invariant 4's one
        signed route (ADR-152), which serves a candidate only with that signature. It stops
        serving once the candidate is discarded or expires; after an attach it serves until
        its expiry. 404 as ``get_image_candidate_content``; 503 ``config_missing`` or
        ``config_key_missing`` as ``get_media_url``."""
        kind, entry_id = catalog_images.entry_of(character_id, scenario_id)
        async with self.db.connect() as conn:
            await catalog_images.require_entry(conn, kind, entry_id)
            live = await image_candidates.live_candidate(conn, kind, entry_id, candidate_id)
        settings = await media.read_media_settings(self.db)
        return await media.signed_url(
            self.db,
            self.media,
            live.asset_id,
            ttl_s=ttl,
            settings=settings,
            signer=self.signer,
            candidate=True,
        )

    async def discard_image_candidate(
        self,
        ctx: RequestContext,
        candidate_id: str,
        *,
        character_id: str | None = None,
        scenario_id: str | None = None,
    ) -> None:
        """Discard a candidate before it expires (FR-IMG-7): its candidate row and asset row are
        deleted, and its bytes once that commits unless another asset row has the same
        checksum. Idempotent by design, so it takes no ``Idempotency-Key``: an unknown entry or
        candidate, or one already discarded or attached, changes nothing (an attached
        candidate's ``live`` asset is never touched)."""
        self.require_principal(ctx)
        kind, entry_id = catalog_images.entry_of(character_id, scenario_id)
        async with self.db.begin() as conn:
            checksums = await image_candidates.discard(conn, kind, entry_id, candidate_id)
        await self._collect(checksums)

    # -- erasure (FR-ADMIN-2,6, NFR-PRIV-2; #124) -------------------------------------------------

    async def erase(
        self, ctx: RequestContext, request: erasure.ErasureRequest
    ) -> erasure.ErasureResult:
        """Erase a subject (a story ``character``, a ``catalog_character`` or a ``persona``)
        within one story or from the catalog, so that afterwards no text in that scope names
        it (``core.erasure.erase``). A ``dry_run`` reports what would be erased and writes
        nothing (no operation, no key; zero counts for an unknown subject). Otherwise the
        erasure runs under the request's ``Idempotency-Key`` (deployment-scoped; ``dry_run`` is
        in the request hash): a story-scope erasure as one ``control`` operation that bumps the
        story's revision (its regenerated summary and rebuilt projections follow), a
        catalog-scope one as one deployment operation that never touches a story. Certain
        mentions are erased; candidates (a common word of the name capitalised at the start of
        a sentence, ADR-154) only when ``confirm_candidates`` names them, by the ids a dry run
        lists. 422 ``invalid_erasure_scope`` for a story character scoped to the catalog
        without its ``story`` (#504: with it, its names are read from that story and erased
        from the catalog's records), and ``unknown_erasure_candidate`` for a confirmed id the
        erasure does not meet, or a story that does not hold that character; 503
        ``erasure_pending`` for a story the erasure reconciler holds blocked, dry run or not
        (#383), and for a catalog-scope request while a catalog-scope erasure is pending
        (#346); 404 for an unknown story or, on a real run, an unknown subject; 409
        ``revision_conflict`` for a stale expected revision (story scope); 503
        ``config_key_missing`` without ``EPISTREL_CONFIG_KEY``."""
        principal = self.require_principal(ctx)
        erasure.check_request(request)
        key = erasure.require_key(
            None
            if self.settings.config_key is None
            else self.settings.config_key.get_secret_value()
        )
        story_id = request.story_id
        if story_id is not None:
            # A request naming a story is gated like any call naming one (#383, #387): the
            # method has no ``story_id`` parameter, so ``gate_story_methods`` cannot see it.
            await self._erasure_gate(story_id)
            await check_expected_revision(self.db, story_id, ctx.expected_revision)
        else:
            if request.subject.story is not None:
                # #504: it reads the story's index for the subject's names.
                await self._erasure_gate(request.subject.story)
            if await self._catalog_block() is not None:
                # A catalog-scope erasure, dry run or not, reads the whole catalog (its
                # candidate snippets quote it): refused while another is pending there (#346,
                # as #383).
                async with self.db.connect() as conn:
                    await erasure_ledger.refuse_catalog_pending(conn)
        compressor = self.ports.summary_compressor
        if request.dry_run:
            return await erasure.dry_run(
                self.db, request, compressor=compressor, principal=principal
            )

        async def collect(checksum: str) -> bool:
            return await media_sweep.collect_blob(self.db, self.media, checksum)

        async def run(_: RequestContext) -> erasure.ErasureResult:
            return await erasure.erase(
                self.db,
                request,
                principal=principal,
                config_key=key,
                compressor=compressor,
                collect=collect,
                ledger=self.ledger,
            )

        return await self._keyed(ctx, "erase", run, material={"body": _body(request)})

    # -- the erasure ledger (FR-ADMIN-7,8; #125) --------------------------------------------------

    @library_only("lifecycle: the REST app runs it at start-up, before it serves")
    async def start_erasure_reconcile(self) -> None:
        """Compare the erasure ledger's file with the database before traffic (``mark``:
        stories a restore unerased become ``blocked_by_erasure``), then reapply what is pending
        in the background within ``REAPPLY_BUDGET_S`` (entries still pending are retried by
        ``erasure_reconcile_retry``). A broken or tampered ledger raises (``LedgerCorrupt``,
        ``LedgerMismatch``): the process must not serve. An unreachable database does not stop
        the start: the first call naming a story compares again."""
        try:
            await self._mark_erasures(strict=True)
        except erasure_ledger.LedgerCorrupt, erasure_ledger.LedgerMismatch:
            raise
        except Exception as exc:  # the database is down: compared on the first story call
            logger.warning(
                "the erasure ledger was not compared at start-up: %s", type(exc).__name__
            )
            return
        self._reconcile_task = asyncio.create_task(
            self._reapply_within_budget(), name="epistrel-erasure-reconcile"
        )

    async def _reapply_within_budget(self) -> None:
        try:
            async with asyncio.timeout(erasure_ledger.REAPPLY_BUDGET_S):
                await self._reconcile_run(mark=False)
        except TimeoutError:
            logger.warning("the erasure reapply ran out of its start-up budget; retried later")
        except Exception as exc:
            logger.warning("the erasure reapply failed at start-up: %s", type(exc).__name__)

    async def _mark_erasures(self, *, strict: bool = False) -> erasure_ledger.MarkReport:
        """One ``mark`` pass. ``strict`` raises the ledger's own errors (start-up refuses to
        serve); otherwise they are 503 ``ledger_unavailable``."""
        async with self._mark_lock:
            try:
                report = await erasure_ledger.mark(self.db, self.ledger)
            except erasure_ledger.LedgerCorrupt as exc:
                if strict:
                    raise
                raise LedgerUnavailable(str(exc), {"reason": exc.reason}) from None
            except erasure_ledger.LedgerMismatch as exc:
                if strict:
                    raise
                raise LedgerUnavailable(str(exc), {"reason": "mismatch"}) from None
            except OSError as exc:
                raise LedgerUnavailable(
                    f"the erasure ledger file could not be read: {type(exc).__name__}",
                    {"reason": "unreadable"},
                ) from None
            self._erasure_marked = True
            return report

    async def _replay_gate(
        self, stored: idempotency.StoredResult, record: tuple[str, str] | None = None
    ) -> None:
        """A stored result naming a story (``create_story``'s, under a deployment-scoped key
        the story gate never sees) is answered only while the story is not blocked: 503
        ``erasure_pending`` otherwise, as every read of it is (#369). A deployment-scoped
        result (``record``, its index record) a pending catalog-scope erasure reaches is 503
        too (#346). The reapply purges the result, so a later replay answers the reference.
        A story still ``importing`` does not refuse the replay (#250): the stored result is
        ``import_story``'s own 202, ids only, and its retry is answered as the original was."""
        body = stored.body
        story_id = body.get("story_id") if isinstance(body, Mapping) else None
        if isinstance(story_id, str):
            from epistrel.core import importing as story_importing

            with story_importing.passing(story_id):
                await self._erasure_gate(story_id)
        if record is not None and (block := await self._catalog_block()) is not None:
            block.check_records([record])

    async def _erasure_gate(self, story_id: str) -> None:
        """Every call naming a story: 503 ``erasure_pending`` while it is blocked."""
        if not self._erasure_marked:
            await self._mark_erasures()
        await erasure_ledger.check_story(self.db, story_id)

    async def _catalog_block(self) -> catalog_block.CatalogBlock | None:
        """What the pending catalog-scope erasures reach (#346, ADR-157), the ledger compared
        first as for a story; ``None`` while none is pending."""
        if not self._erasure_marked:
            await self._mark_erasures()
        async with self.db.connect() as conn:
            return await catalog_block.read(conn)

    async def _policy_gate(self, policy_id: str) -> None:
        """A call naming a policy: 503 ``erasure_pending`` while a pending catalog-scope erasure
        reaches its text (#429)."""
        if (block := await self._catalog_block()) is not None:
            block.check_records([(catalog_block.POLICIES, policy_id)])

    async def _catalog_gate(self, kind: str, entry_id: str) -> None:
        """Every call naming a catalog entry: 503 ``erasure_pending`` while a pending
        catalog-scope erasure reaches it."""
        if (block := await self._catalog_block()) is not None:
            block.check_entry(kind, entry_id)

    async def _reapply_one(self, pending: erasure_ledger.Pending) -> str:
        """#124's erasure again, with the entry's own id, principal ``system`` and no new
        ledger line."""
        scope: dict[str, Any] = (
            {"story": pending.story_id} if pending.story_id is not None else {"catalog": True}
        )
        subject: dict[str, Any] = {"kind": pending.subject_kind, "id": pending.subject_id}
        if pending.story_id is None and pending.subject_kind == "character":
            # #504: a story character erased from the catalog; the ledger names no story.
            async with self.db.connect() as conn:
                story = await erasure.character_story(conn, pending.subject_id)
            if story is None:
                return erasure_ledger.SUBJECT_MISSING
            subject["story"] = story
        request = erasure.ErasureRequest.model_validate({"subject": subject, "scope": scope})
        key = erasure.require_key(
            None
            if self.settings.config_key is None
            else self.settings.config_key.get_secret_value()
        )

        async def collect(checksum: str) -> bool:
            return await media_sweep.collect_blob(self.db, self.media, checksum)

        try:
            await erasure.erase(
                self.db,
                request,
                principal=SYSTEM_PRINCIPAL,
                config_key=key,
                compressor=self.ports.summary_compressor,
                collect=collect,
                erasure_id=pending.erasure_id,
                write_ledger=False,
                confirmed=pending.confirmed,
            )
        except SubjectNotFound:
            return erasure_ledger.SUBJECT_MISSING
        except StoryNotFound:
            return erasure_ledger.STORY_MISSING
        return erasure_ledger.REAPPLIED

    async def _reconcile_run(self, *, mark: bool = True) -> erasure_ledger.ReapplyReport:
        """``mark`` (unless start-up just ran it), then ``reapply``; one summary line."""
        marked = await self._mark_erasures() if mark else erasure_ledger.MarkReport()
        report = await erasure_ledger.reapply(self.db, self._reapply_one)
        erasure_ledger.log_summary(marked, report)
        return report

    @refuses_nul()
    async def erasure_status(self, ctx: RequestContext) -> erasure_ledger.ReconcileStatus:
        """The erasure ledger's reconciliation (FR-ADMIN-7): the entries this database has not
        applied yet (``pending``, each with its story) and their count, how many are applied,
        whether a reapply is running, and the last run's time, error (an exception class) and
        attempts per pending entry."""
        return await erasure_ledger.status(self.db)

    async def reconcile_erasure(self, ctx: RequestContext) -> erasure_ledger.ReconcileRun:
        """Run the erasure reconciler now (FR-ADMIN-7): compare the ledger's file with the
        database (blocking the stories a restore unerased), then reapply every pending entry.
        ``ran`` is false when another process was already running it. It records no operation
        and takes no ``Idempotency-Key``: running it again is harmless."""
        self.require_principal(ctx)
        report = await self._reconcile_run()
        async with self.db.connect() as conn:
            pending = await erasure_ledger.pending_count(conn)
        return erasure_ledger.ReconcileRun(
            run_id=new_ulid(),
            ran=report.ran,
            settled=len(report.settled),
            failed=len(report.failed),
            pending_count=pending,
        )

    @refuses_nul()
    async def erasure_boundary(self, ctx: RequestContext) -> erasure_boundary.ErasureBoundary:
        """What an erasure covers and what it cannot reach (FR-ADMIN-8), as data: the same
        text as ``docs/OPERATIONS.md`` and the API description."""
        return erasure_boundary.ERASURE_BOUNDARY

    # -- story images (FR-IMG-5, FR-IMG-10; #261) -----------------------------------------------

    async def upload_story_image(
        self,
        ctx: RequestContext,
        story_id: str,
        request: story_images.StoryImageUpload,
        content: bytes | AsyncIterable[bytes],
        *,
        content_type: str | None = None,
        body_size: int | None = None,
    ) -> story_images.StoryImagePlaced:
        """Place an uploaded image in the story (FR-IMG-5; REST 201): ``request`` is its
        metadata (``position`` ``{turn, beat}`` or ``{slot_after_turn}``, ``audience_viewpoint``,
        ``camera_pov``, ``depicted_subjects``, optional caption, alt text and rating),
        ``content`` its bytes. 422 ``position_invalid`` (an inactive position, or a slot after
        any turn but the last completed one), ``viewpoint_invalid``, ``camera_pov_invalid``,
        ``camera_pov_not_present``, ``subjects_required``, ``subject_invalid`` (a declared
        subject that is no character of the story; #266), in that order, before the bytes are
        checked; then #258's upload path (415, 413, ``rating_retired``, with an ``image_check``
        model 422 ``guardrail_violation`` or 503 ``image_check_unavailable``, the moderation
        hook's refusals); 409 ``story_archived``, ``story_paused`` or ``revision_conflict``. The
        asset is stored ``source = uploaded`` and ``viewpoint_basis = none``, owned by the
        story's owner; a looser rating than the story's answers a ``rating_looser`` warning. The
        key's request hash covers the metadata and the bytes' SHA-256."""
        principal = self.require_principal(ctx)
        await stories.require_writable(self.db, story_id)
        settings = await media.read_media_settings(self.db)
        staged = await media.stage(
            self.media,
            new_ulid(),
            media.content_of(content),
            settings=settings,
            kind=MediaKind.IMAGE,
            content_type=content_type,
            body_size=body_size,
            threshold=settings.media_multipart_threshold,
        )
        try:

            async def run(ctx: RequestContext) -> story_images.StoryImagePlaced:
                await self.check_expected_revision(ctx, story_id)
                async with self.db.connect() as conn:
                    placement = await story_images.place(conn, story_id, request)
                asset = story_images.media_request(request, placement)
                prepared = await media.prepare(
                    self.db,
                    self.media,
                    staged,
                    asset,
                    principal=principal,
                    settings=settings,
                    signer=self.signer,
                    posters=self.posters,
                    image_check=self.upload_check(),
                )

                async def store(conn: AsyncConnection) -> str:
                    return await media.commit(
                        conn,
                        self.media,
                        prepared,
                        principal=principal,
                        viewpoint_basis="none",
                        record_control=False,
                    )

                return await story_images.upload(
                    self.db,
                    placement,
                    staged.asset_id,
                    store,
                    principal=principal,
                    idempotency_key=ctx.idempotency_key,
                )

            return await self._keyed(
                ctx,
                "upload_story_image",
                run,
                story_id=story_id,
                material={
                    "story_id": story_id,
                    "body": _body(request),
                    "sha256": staged.sha256,
                    "size": staged.size,
                    "mime_type": staged.mime_type,
                },
            )
        finally:
            await media.discard(staged)

    async def request_story_image(
        self,
        ctx: RequestContext,
        story_id: str,
        request: story_images.StoryImageRequest,
    ) -> story_image_target.StoryImageQueued:
        """Generate a story image at a position for an audience viewpoint (FR-IMG-5,8; REST
        202 on ``POST /stories/{id}/images`` with a JSON body; #263). Without ``prompt`` the
        prompt and references are built only from what the viewpoint perceived there
        (``core.images.story_perceived``; the prompt builder's story variant); with it the
        consumer's prompt is sent as written, the scenario's visual style and the rating's image
        guidance appended. Either passes the viewpoint's protected-content match and #257's
        prompt check, outside any transaction, then the reservation (#262) and the ``story``
        job are written in one transaction, the prompt stored on the job. One image per
        request. Refusals, in order, with nothing written: 404; 409 ``story_archived``,
        ``story_paused``; 409 ``not_configured``, ``image_check_unconfigured`` (before any
        prompt-model call); 422 ``subjects_required``, ``subjects_not_allowed``,
        ``position_invalid``, ``viewpoint_invalid``, ``camera_pov_invalid``,
        ``camera_pov_not_present``, ``subject_invalid`` (a declared subject that is no
        character of the story; 409 ``erased_subject_referenced`` for an erased one),
        ``viewpoint_perceived_nothing``,
        ``viewpoint_protected_content``, ``guardrail_violation``; 409 ``image_limit_reached``,
        422 ``images_disabled``; 503 ``image_prompt_unavailable``, ``model_unavailable``.
        Idempotent under its key (story-scoped)."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> story_image_target.StoryImageQueued:
            revision = await self.check_expected_revision(ctx, story_id)
            await stories.require_writable(self.db, story_id)
            await image_jobs.require_generation(self.models, self.db)
            consumer = request.prompt is not None
            if consumer and request.depicted_subjects is None:
                raise SubjectsRequired(
                    "a consumer prompt must declare the subjects it depicts: "
                    "`depicted_subjects` (an empty list declares none)",
                    {"field": "body.depicted_subjects"},
                )
            if not consumer and request.depicted_subjects is not None:
                raise SubjectsNotAllowed(
                    "only a consumer prompt declares its subjects: the prompt builder fills them",
                    {"field": "body.depicted_subjects"},
                )
            async with self.db.connect() as conn:
                placement = await story_images.place_at(
                    conn,
                    story_id,
                    request.position,
                    request.audience_viewpoint,
                    request.camera_pov,
                    at=story_image_target.FIELD,
                    subjects=request.depicted_subjects if consumer else None,
                )
                if consumer:
                    style, style_negative, guidance = await story_perceived.style_and_guidance(
                        conn, story_id
                    )
                    matcher = await story_perceived.viewpoint_matcher(
                        conn, story_id, placement.audience_viewpoint
                    )
                else:
                    view, matcher = await self._story_image_view(
                        conn, placement, at=story_image_target.FIELD
                    )
            hit = matcher.first_hit(
                {"prompt": request.prompt, "caption": request.caption, "alt_text": request.alt_text}
            )
            if hit is not None:
                raise ViewpointProtectedContent(
                    "the request holds content its audience viewpoint does not hold",
                    {"field": f"body.{hit}"},
                )
            if consumer:
                assert request.prompt is not None  # noqa: S101 - consumer
                declared = list(request.depicted_subjects or ())
                job_request = image_jobs.ImageJobRequest(
                    prompt=prompt_builder.consumer_prompt(request.prompt, style, guidance),
                    negative_prompt=style_negative,
                    caption=request.caption,
                    alt_text=request.alt_text,
                    depicted_subjects=tuple(
                        image_jobs.DepictedSubject(character_id=d.id) for d in declared
                    ),
                )
                extra = {
                    "source": MediaSource.GENERATED_FROM_CONSUMER_PROMPT.value,
                    "viewpoint_basis": ViewpointBasis.PROTECTED_TERM_MATCH.value,
                    "depicted_subjects": [d.model_dump(mode="json") for d in declared],
                }
            else:
                built = await prompt_builder.write_story_image_prompt(self.models, view, matcher)
                job_request, extra = story_image_target.built_job(
                    built, view, caption=request.caption, alt_text=request.alt_text
                )
            prepared = await image_jobs.prepare_image_job(
                self.image_runtime(),
                ImageJobKind.STORY,
                story_image_target.target_of(placement),
                story_image_target.origin_of(
                    placement,
                    operation_id=new_ulid(),
                    timeline_revision=revision,
                    position=request.position,
                ),
                job_request,
                principal,
                viewpoint=placement.audience_viewpoint,
                extra_params=extra,
            )
            async with self.db.begin() as conn:
                queued = await image_jobs.insert_image_job(conn, prepared, ctx.idempotency_key)
            return story_image_target.StoryImageQueued(queued.job_id, revision)

        return await self._keyed(
            ctx,
            "request_story_image",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    @refuses_nul()
    async def get_story_image(
        self,
        ctx: RequestContext,
        story_id: str,
        image_id: str,
        *,
        viewpoint: str | None = None,
        include_audit: bool = False,
    ) -> story_images.StoryImageItem:
        """One story image for a viewpoint (FR-IMG-5): ``viewpoint`` (or ``ctx.viewpoint``),
        else the story's default, resolved as the history read resolves it (422
        ``viewpoint_unresolved``); 404 ``not_found`` for an image of another story or audience,
        or one discarded with its turn or deleted. ``include_audit`` (``omniscient`` only, 403
        ``omniscient_required``) adds ``operation_id``, ``job_id`` and ``prompt``."""
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        async with self.db.connect() as conn:
            row = (
                await conn.execute(
                    select(stories_table.c.settings).where(stories_table.c.id == story_id)
                )
            ).one_or_none()
            if row is None:
                raise StoryNotFound(f"story {story_id} does not exist", {"story_id": story_id})
            cast = [
                str(c)
                for c in await conn.scalars(
                    select(characters_table.c.id).where(characters_table.c.story_id == story_id)
                )
            ]
            resolved = resolve_viewpoint(
                ctx.viewpoint,
                actor_character_id=None,
                story_default=StorySettings.from_row(row.settings).default_output_viewpoint,
                cast_ids=cast,
                field="query.viewpoint",
            )
            if include_audit:
                require_omniscient(resolved, field="query.include_audit")
            return await story_images.get_image(
                conn, story_id, image_id, resolved, audit=include_audit
            )

    async def delete_story_image(
        self, ctx: RequestContext, story_id: str, image_id: str
    ) -> story_images.StoryImageDeletion:
        """Delete a story image (FR-IMG-5; REST 204): it leaves every read while the deletion's
        operation is on the timeline, and its asset stays until the media sweep finds no
        reference (FR-MEDIA-2). Idempotent (a deleted image answers 204 again); 404 for an
        image of another story or one discarded with its turn; 409 ``story_archived``,
        ``story_paused`` or ``revision_conflict``."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> story_images.StoryImageDeletion:
            await self.check_expected_revision(ctx, story_id)
            return await story_images.delete(
                self.db,
                story_id,
                image_id,
                principal=principal,
                idempotency_key=ctx.idempotency_key,
            )

        return await self._keyed(
            ctx,
            "delete_story_image",
            run,
            story_id=story_id,
            material={"story_id": story_id, "image_id": image_id},
        )

    # -- media assets (FR-MEDIA-1,2; FR-API-6; #105) --------------------------------------------
    # Deployment-scoped: an upload or a delete records a story-less ``control`` operation, keyed
    # per deployment. Media are referenced by id and never touch a story.

    async def upload_media(
        self,
        ctx: RequestContext,
        request: media.MediaUpload,
        content: bytes | AsyncIterable[bytes],
        *,
        content_type: str | None = None,
        body_size: int | None = None,
        poster_file: media.PosterFileSource = None,
    ) -> media.MediaWrite:
        """Store an image or video as an immutable asset (FR-MEDIA-1): ``request`` is its
        metadata (``depicted_subjects`` required: 422 ``subjects_required``), ``content`` its
        bytes (or chunks), ``content_type`` the bytes' declared MIME type and ``body_size`` the
        whole request's declared length (REST's ``Content-Length``). 415
        ``media_type_not_allowed``, 413 ``media_too_large``, 413 ``use_multipart`` (larger than
        ``media_multipart_threshold``: use ``open_upload``), 422 ``rating_retired``; with an
        ``image_check`` model configured, an image (or a video's poster) is checked first (422
        ``guardrail_violation``, 503 ``image_check_unavailable``; #258) and stored ``passed``,
        else ``unchecked``; with a moderation hook configured, 422 ``moderation_rejected`` or 503
        ``moderation_unavailable`` (nothing stored). A video's poster (FR-MEDIA-3) is
        ``request.poster``, the ``poster_file`` given, or extracted from its first frame with
        ffmpeg (422 ``poster_required`` without it, ``poster_extraction_failed`` when it fails).
        The key's request hash covers the metadata and the bytes' SHA-256
        (``core.media.assets``)."""
        principal = self.require_principal(ctx)
        request = media.check_upload(request)
        settings = await media.read_media_settings(self.db)
        threshold = settings.media_multipart_threshold
        staged = await media.stage(
            self.media,
            new_ulid(),
            media.content_of(content),
            settings=settings,
            kind=request.kind,
            content_type=content_type,
            body_size=body_size,
            threshold=threshold,
        )
        poster: media.Staged | None = None
        try:
            extra = await media.poster_file_of(poster_file)
            if extra is not None:
                if request.kind is not MediaKind.VIDEO or request.poster is not None:
                    raise InvalidRequest(
                        "a `poster_file` is a video's poster, sent instead of `poster`",
                        {"field": f"body.{media.POSTER_FILE_FIELD}"},
                    )
                poster = await media.stage(
                    self.media,
                    new_ulid(),
                    media.content_of(extra.content),
                    settings=settings,
                    kind=MediaKind.IMAGE,
                    content_type=extra.content_type,
                    threshold=threshold,
                    counted=staged.size,
                )
            material: dict[str, Any] = {
                "body": _body(request),
                "sha256": staged.sha256,
                "size": staged.size,
                "mime_type": staged.mime_type,
            }
            if poster is not None:
                material["poster_file"] = {
                    "sha256": poster.sha256,
                    "size": poster.size,
                    "mime_type": poster.mime_type,
                }
            return await self._keyed(
                ctx,
                "upload_media",
                lambda _: media.upload(
                    self.db,
                    self.media,
                    staged,
                    request,
                    principal=principal,
                    settings=settings,
                    signer=self.signer,
                    posters=self.posters,
                    poster_file=poster,
                    image_check=self.upload_check(),
                ),
                material=material,
            )
        finally:
            await media.discard(staged)
            await media.discard(poster)

    @refuses_nul()
    async def get_media(self, ctx: RequestContext, media_id: str) -> media.MediaAsset:
        """An asset's metadata, ``live`` or ``retired``; 404 for an unknown asset."""
        return await media.get(self.db, media_id)

    @refuses_nul()
    async def get_media_content(
        self,
        ctx: RequestContext,
        media_id: str,
        *,
        exp: int | None = None,
        sig: str | None = None,
        byte_range: media.ByteRange | None = None,
        if_none_match: str | Sequence[str] = (),
        if_range: str | None = None,
        with_bytes: bool = True,
    ) -> media.MediaContent:
        """An asset's bytes, opened (read them with ``chunks()`` or ``read()``): served for a
        ``live`` or ``retired`` asset, so whatever references a deleted asset keeps showing it
        (FR-MEDIA-2). ``byte_range`` selects one range (FR-MEDIA-3; 416
        ``range_not_satisfiable`` when no byte of it exists), applied only when ``if_range``
        is absent or names the current entity tag; ``if_none_match`` matching the entity tag
        answers ``not_modified`` with no bytes; ``with_bytes`` false opens nothing (``HEAD``).
        ``exp`` and ``sig`` are a signed URL's (``get_media_url``, or the moderation hook's
        ``content_url``): when they verify, an upload still waiting for the hook is served
        too. 404 otherwise."""
        signed = (
            exp is not None
            and sig is not None
            and self.signer.verify("GET", media.content_path(media_id), exp, sig)
        )
        return await media.open_content(
            self.db,
            self.media,
            media_id,
            signed=signed,
            byte_range=byte_range,
            if_none_match=if_none_match,
            if_range=if_range,
            with_bytes=with_bytes,
        )

    @refuses_nul()
    async def get_media_url(
        self, ctx: RequestContext, media_id: str, *, ttl: int | None = None
    ) -> media.MediaUrl:
        """A short-lived URL that serves the asset's bytes without the service credential
        (FR-MEDIA-3), valid ``ttl`` seconds (at most, and by default, the deployment's
        ``media_signed_url_ttl``): on S3 the store's own presigned URL, so the store serves the
        bytes; on the local store Epistrel's signed ``/media/{id}/content?exp=&sig=`` under
        ``public_base_url`` (503 ``config_missing`` without it, 503 ``config_key_missing``
        without ``EPISTREL_CONFIG_KEY``). 404 for an unknown asset."""
        settings = await media.read_media_settings(self.db)
        return await media.signed_url(
            self.db, self.media, media_id, ttl_s=ttl, settings=settings, signer=self.signer
        )

    @refuses_nul()
    async def list_media(
        self,
        ctx: RequestContext,
        *,
        owner: str | None = None,
        relation: str | Sequence[str] = (),
        kind: MediaKind | None = None,
        state: MediaState = MediaState.LIVE,
        limit: int = media.DEFAULT_PAGE,
        cursor: str | None = None,
    ) -> media.MediaPage:
        """``live`` assets (``state=retired``: the deleted ones), newest first, a page at a time
        (``cursor``). ``owner``, ``relation`` and ``kind`` narrow the list only when given
        (FR-AUTH-8). An asset a pending catalog-scope erasure reaches is left out until it has
        been reapplied (#346)."""
        page = await media.list_assets(
            self.db,
            owner=ownership.owner_filter(owner),
            relations=[ownership.parse_relation_filter(value) for value in relation],
            kind=kind,
            state=state,
            limit=limit,
            cursor=cursor,
        )
        if (block := await self._catalog_block()) is None:
            return page
        return dataclasses.replace(
            page, items=[a for a in page.items if not block.hides(catalog_block.MEDIA, a.id)]
        )

    async def delete_media(self, ctx: RequestContext, media_id: str) -> media.MediaRetirement:
        """Delete an asset by retiring it (FR-MEDIA-2): it leaves listings and refuses new
        references (422 ``media_retired``), while everything that already references it keeps
        its content until the media sweep finds no reference and purges it. A video's poster is
        retired with it. Deleting a retired asset changes nothing; 404 for an unknown one."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "delete_media",
            lambda _: media.retire(self.db, media_id, principal=principal),
            material={"media_id": media_id},
        )

    # -- resumable uploads (FR-MEDIA-3; #107) ---------------------------------------------------
    # Deployment-scoped like every media write: open, complete and abort are keyed per
    # deployment; a part is not keyed (sending it again replaces it).

    async def open_upload(
        self, ctx: RequestContext, request: media_uploads.UploadOpen
    ) -> media_uploads.UploadOpened:
        """Open a resumable upload session for a large asset (FR-MEDIA-3): the asset's metadata
        and its declared ``size``, ``mime_type`` and ``sha256``. Answers the ``upload_id`` and
        the ``part_size`` its parts must have (the last: the rest). 413 ``media_too_large``, 415
        ``media_type_not_allowed``, 422 ``rating_retired``, ``subjects_required``,
        ``media_retired``/``poster_invalid`` for a bad ``poster``, ``poster_required`` for a
        video without one when ffmpeg is missing."""
        principal = self.require_principal(ctx)
        settings = await media.read_media_settings(self.db)
        return await self._keyed(
            ctx,
            "open_upload",
            lambda _: media_uploads.open_session(
                self.db,
                self.media,
                request,
                principal=principal,
                settings=settings,
                posters=self.posters,
            ),
            material={"body": _body(request)},
        )

    @refuses_nul()
    async def get_upload(self, ctx: RequestContext, upload_id: str) -> media_uploads.UploadSession:
        """A session's state and the parts it has received, so an interrupted upload resumes
        by sending the others. 404 for an unknown session."""
        return await media_uploads.get_session(self.db, upload_id)

    async def put_upload_part(
        self,
        ctx: RequestContext,
        upload_id: str,
        n: int,
        content: bytes | AsyncIterable[bytes],
        *,
        size: int | None = None,
        sha256: str | None = None,
    ) -> media_uploads.PartStored:
        """Store part ``n`` (from 1) of a session: exactly the session's ``part_size`` bytes,
        or the rest for the last part (422 ``part_invalid``), with their ``size`` declared
        (REST's ``Content-Length``; none: 411 ``length_required``) and, optionally, their
        ``sha256`` checked (422 ``checksum_mismatch``). Sending a part again replaces it. 409
        ``upload_closed`` once the session is completed, aborted or expired."""
        self.require_principal(ctx)
        if isinstance(content, bytes | bytearray | memoryview) and size is None:
            size = len(content)
        settings = await media.read_media_settings(self.db)
        return await media_uploads.put_part(
            self.db,
            self.media,
            upload_id,
            n,
            media.content_of(content),
            size=size,
            sha256=sha256,
            settings=settings,
        )

    async def complete_upload(self, ctx: RequestContext, upload_id: str) -> media.MediaWrite:
        """Assemble a session's parts into an asset, through every check ``upload_media``
        makes (FR-MEDIA-1,3): 409 ``upload_incomplete`` (``details.missing``), 422
        ``checksum_mismatch`` (the declared SHA-256), 409 ``upload_closed``, and the upload's
        own refusals. A refusal leaves the session open with its parts."""
        principal = self.require_principal(ctx)
        settings = await media.read_media_settings(self.db)
        return await self._keyed(
            ctx,
            "complete_upload",
            lambda _: media_uploads.complete(
                self.db,
                self.media,
                upload_id,
                principal=principal,
                settings=settings,
                signer=self.signer,
                posters=self.posters,
                image_check=self.upload_check(),
            ),
            material={"upload_id": upload_id},
        )

    async def abort_upload(
        self, ctx: RequestContext, upload_id: str
    ) -> media_uploads.UploadAborted:
        """Abort an open session: its parts go. A completed or aborted one is left as it is
        (still 204); 404 for an unknown one."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "abort_upload",
            lambda _: media_uploads.abort(self.db, self.media, upload_id, principal=principal),
            material={"upload_id": upload_id},
        )

    # -- engine profiles (FR-PROF-1..4; FR-API-6; #106) -------------------------------------------
    # Deployment-scoped like the catalog: each write is one transaction recording a story-less
    # ``control`` operation, keyed per deployment. A new version is a configuration change, and
    # every story that follows the profile runs under it from its next turn (#113).

    @property
    def purposes(self) -> Purposes:
        """The model purposes a profile may route: the Orchestrator's delivered story purposes,
        the ones it reserves for later milestones (naming one is naming something undelivered),
        and the deployment-level ones no profile routes (``rating_suggestion``, #121;
        ``quality_judge``, #134)."""
        return Purposes.of(
            list(model_registry.STORY_PURPOSES),
            list(model_registry.RESERVED),
            [
                name
                for name in model_registry.DELIVERED
                if name not in model_registry.STORY_PURPOSES
            ],
        )

    async def create_profile(
        self, ctx: RequestContext, request: profiles.ProfileCreate
    ) -> profiles.ProfileWrite:
        """Create an engine profile at version 1 (FR-PROF-1), owned by ``request.owner`` or
        else the requesting principal (FR-AUTH-5). Its settings may name any delivered module;
        what they leave out takes the default. 422 ``validation_error`` for their shape, 422
        ``invalid_profile`` for an undelivered module or level or a missing dependency
        (FR-PROF-2,4); nothing is written. The answer warns (``warnings``:
        ``below_safety_minimum``, #456) as ``validate_profile`` does."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> profiles.ProfileWrite:
            return await profiles.create(
                self.db,
                request,
                principal=principal,
                purposes=self.purposes,
                safety=await self._safety_facts(),
            )

        return await self._keyed(
            ctx,
            "create_profile",
            run,
            material={"body": _body(request)},
        )

    @refuses_nul()
    async def get_profile(
        self, ctx: RequestContext, profile_id: str, *, version: int | None = None
    ) -> profiles.EngineProfile:
        """The profile at its latest version (``version``: that one), deleted or not, with its
        quality under the deployment's models (#233); 404 for an unknown profile or version."""
        return await profiles.get_profile(
            self.db, profile_id, version=version, facts=await self._runtime_facts()
        )

    async def request_certification_run(
        self,
        ctx: RequestContext,
        request: certification_run.CertificationRunRequest,
        *,
        profile_id: str | None = None,
        story_id: str | None = None,
    ) -> certification_run.CertificationRunAnswer:
        """Estimate, or with ``confirm`` queue, a certification run (FR-PROF-17, #233) of the
        profile ``profile_id`` (its latest version, or ``request.version``) or of the story
        ``story_id``'s effective configuration: the estimate, fingerprint and suites, and with
        ``confirm`` the run and its job (REST 202). The run records results and changes no
        configuration. 404 for an unknown profile, version or story; 422 ``validation_error``
        for a suite the configuration does not enable; 409 ``certification_run_in_progress``;
        503 ``certification_unavailable`` without an installed eval harness."""
        principal = self.require_principal(ctx)
        operation = (
            "request_certification_run_story"
            if story_id is not None
            else "request_certification_run_profile"
        )

        async def run(_: RequestContext) -> certification_run.CertificationRunAnswer:
            return await certification_run.request_run(
                self.db,
                request,
                principal=principal,
                facts=await self._runtime_facts(),
                profile_id=profile_id,
                story_id=story_id,
            )

        return await self._keyed(
            ctx,
            operation,
            run,
            material={
                "profile_id": profile_id,
                "story_id": story_id,
                "request": request.model_dump(mode="json"),
            },
        )

    @refuses_nul()
    async def get_certification_run(
        self, ctx: RequestContext, run_id: str
    ) -> certification_run.CertificationRun:
        """A certification run: its status, estimate and report summary, and the certification
        it recorded; 404 ``certification_run_not_found``."""
        return await certification_run.get_run(self.db, run_id)

    @refuses_nul()
    async def list_certification_runs(
        self,
        ctx: RequestContext,
        *,
        fingerprint: str | None = None,
        profile_id: str | None = None,
        story_id: str | None = None,
        kind: str | Sequence[str] | None = None,
        status: str | Sequence[str] | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> certification_run.CertificationRunPage:
        """Certification runs, newest first (#776): requested ones (``kind`` ``certification``)
        and canaries (``canary``, each with its ``outcome`` once completed), narrowed by every
        filter given (ANDed; a repeated ``kind`` or ``status`` matches any of its values), paged
        as ``list_certifications`` pages. An unknown ``kind`` or ``status`` is 422
        ``validation_error`` at its field."""
        for field, values, allowed in (
            ("kind", kind, typing.get_args(certification_run.RunKind)),
            ("status", status, typing.get_args(certification_run.RunStatus)),
        ):
            unknown = sorted(set(values or ()) - set(allowed))
            if unknown:
                raise InvalidRequest(
                    f"unknown {field}", {"field": f"query.{field}", "allowed": list(allowed)}
                )
        return await certification_run.list_runs(
            self.db,
            fingerprint=fingerprint,
            profile_id=profile_id,
            story_id=story_id,
            kinds=tuple(kind or ()),
            statuses=tuple(status or ()),
            limit=limit,
            cursor=cursor,
        )

    @refuses_nul()
    async def list_certifications(
        self,
        ctx: RequestContext,
        *,
        fingerprint: str | None = None,
        profile_id: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> certification.CertificationPage:
        """Certifications, newest first (stale ones included), narrowed by ``fingerprint`` and
        ``profile_id`` when given (#233)."""
        async with self.db.connect() as conn:
            return await certification.list_certifications(
                conn,
                fingerprint_value=fingerprint,
                profile_id=profile_id,
                limit=limit,
                cursor=cursor,
            )

    @refuses_nul()
    async def get_certification(
        self, ctx: RequestContext, certification_id: str
    ) -> certification.Certification:
        """One certification; 404 ``certification_not_found``."""
        async with self.db.connect() as conn:
            return await certification.get_certification(conn, certification_id)

    @refuses_nul()
    async def list_eval_runs(
        self, ctx: RequestContext, *, limit: int = 50, cursor: str | None = None
    ) -> certification.EvalRunPage:
        """The eval runs (#532): the committed reports and the certification runs' reports, newest
        first, with each run's verdicts, metrics, seeds and sample size."""
        async with self.db.connect() as conn:
            return await certification.page_eval_runs(conn, limit=limit, cursor=cursor)

    @refuses_nul()
    async def get_eval_run(self, ctx: RequestContext, run_id: str) -> certification.EvalRun:
        """One eval run (#532); 404 ``eval_run_not_found``."""
        async with self.db.connect() as conn:
            return await certification.get_eval_run(conn, run_id)

    async def import_certification(
        self, ctx: RequestContext, document: Mapping[str, Any]
    ) -> certification.CertificationImported:
        """Import a hand run's certification record (#233, #235): validated against the schema
        and its embedded report's hash, and stored by its id (the same record again stores
        nothing). 422 ``invalid_certification_record``; 409 ``certification_record_conflict``
        for other content under a stored id."""
        self.require_principal(ctx)

        async def run(_: RequestContext) -> certification.CertificationImported:
            async with self.db.begin() as conn:
                found, stored = await certification.import_record(conn, document)
                revision = await profiles.config_revision(conn)
            return certification.CertificationImported(found, stored, revision)

        return await self._keyed(
            ctx, "import_certification", run, material={"record": dict(document)}
        )

    async def invalidate_certification(
        self,
        ctx: RequestContext,
        certification_id: str,
        request: certification.InvalidateRequest,
    ) -> certification.CertificationInvalidated:
        """Declare drift (#234): a ``valid`` certification becomes ``stale`` with
        ``invalidated_reason`` ``drift`` (or ``manual``); its record is kept. 404
        ``certification_not_found``; 409 ``certification_not_valid``. The note is not logged."""
        self.require_principal(ctx)

        async def run(_: RequestContext) -> certification.CertificationInvalidated:
            async with self.db.begin() as conn:
                status, reason = await certification.invalidate(conn, certification_id, request)
                revision = await profiles.config_revision(conn)
            return certification.CertificationInvalidated(
                certification_id, status, reason, revision
            )

        return await self._keyed(
            ctx,
            "invalidate_certification",
            run,
            material={"certification_id": certification_id, **request.model_dump()},
        )

    async def record_image_check_certification(
        self, ctx: RequestContext, request: certification.ImageCheckCertificationRequest
    ) -> certification.ImageCheckRecorded:
        """Record an image checker's certification for one policy (NFR-QUAL-12, FR-PROF-15;
        #270, ADR-182): an E-11 report's row that passed both floors, or for the
        ``external_evidence_only`` minors policy only, an external attestation. ``stored`` is
        false when the same evidence was recorded before. 422 ``invalid_evidence``,
        ``attestation_not_allowed`` or ``eval_run_not_allowed``, and nothing is written."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> certification.ImageCheckRecorded:
            async with self.db.begin() as conn:
                found, stored = await certification.record_image_check(
                    conn, request, principal=principal
                )
                revision = await profiles.config_revision(conn)
            return certification.ImageCheckRecorded(found, stored, revision)

        return await self._keyed(
            ctx,
            "record_image_check_certification",
            run,
            material={"request": request.model_dump(mode="json")},
        )

    async def invalidate_image_check_certification(
        self,
        ctx: RequestContext,
        certification_id: str,
        request: certification.InvalidateRequest,
    ) -> certification.ImageCheckInvalidated:
        """Withdraw an image-checker certification (#270): ``stale`` with ``invalidated_*``; one
        already stale answers unchanged. Images checked before keep the flag they were checked
        with. 404 ``certification_not_found``. The note is not stored or logged."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> certification.ImageCheckInvalidated:
            async with self.db.begin() as conn:
                found, changed = await certification.invalidate_image_check(
                    conn, certification_id, request, principal=principal
                )
                revision = await profiles.config_revision(conn)
            return certification.ImageCheckInvalidated(found, changed, revision)

        return await self._keyed(
            ctx,
            "invalidate_image_check_certification",
            run,
            material={"certification_id": certification_id, **request.model_dump()},
        )

    @refuses_nul()
    async def list_image_check_certifications(
        self,
        ctx: RequestContext,
        *,
        checker_fingerprint: str | None = None,
        policy_id: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> certification.ImageCheckCertificationPage:
        """Image-checker certifications, newest first (stale ones included), narrowed by
        ``checker_fingerprint`` and ``policy_id`` when given (#270)."""
        async with self.db.connect() as conn:
            return await certification.list_image_check_certifications(
                conn,
                checker_fingerprint=checker_fingerprint,
                policy_id=policy_id,
                limit=limit,
                cursor=cursor,
            )

    @refuses_nul()
    async def get_profile_guarantees(
        self, ctx: RequestContext, profile_id: str, *, version: int | None = None
    ) -> guarantees.GuaranteeTable:
        """The guarantee table (FR-VERIFY-15, FR-PROF-12; #132) of the profile at its latest
        version (``version``: that one) over the deployment's defaults, story overrides
        excluded: each step, deterministic or model-dependent with its metric, and whether the
        profile provides it. 404 for an unknown profile or version."""
        return await profiles.profile_guarantees(self.db, profile_id, version=version)

    @refuses_nul()
    async def list_profiles(
        self,
        ctx: RequestContext,
        *,
        owner: str | None = None,
        relation: str | Sequence[str] = (),
        include_deleted: bool = False,
        limit: int = profiles.DEFAULT_PAGE,
        cursor: str | None = None,
        preset: bool | None = None,
    ) -> profiles.ProfilePage:
        """Profiles at their latest version, newest first, presets included; deleted ones only
        with ``include_deleted``. ``owner`` and ``relation`` (``name:principal``, or ``name:``
        for any principal) narrow the list only when given (FR-AUTH-8); ``preset`` (#227) to
        the presets (``true``) or the others (``false``). Every item carries its ``quality``
        under the deployment's models (#789), as ``get_profile`` reads it."""
        return await profiles.list_profiles(
            self.db,
            owner=ownership.owner_filter(owner),
            relations=[ownership.parse_relation_filter(value) for value in relation],
            include_deleted=include_deleted,
            limit=limit,
            cursor=cursor,
            preset=preset,
            facts=await self._runtime_facts(),
        )

    async def update_profile(
        self, ctx: RequestContext, profile_id: str, request: profiles.ProfileUpdate
    ) -> TwoStageResult[profiles.ProfileWrite]:
        """Replace the profile's name and settings; a new version is made only when the
        settings differ from the latest version's (FR-PROF-1). Presets are edited like any
        profile (FR-PROF-3). Two-stage (FR-PROF-7, #109): the impact report lists every story
        following the profile, and a change it warns of applies only with
        ``request.ignore_warnings``; otherwise the result is the report (``applied`` false),
        nothing is written and the ``Idempotency-Key`` is released. A data-producing increase
        queues each following story with history for its own backfill (#229, ``upgrade_mode``
        ``backfill``: pinned to its version until its turn) or applies at its next turn with a
        coverage gap (``forward_only``). 404 for an unknown profile, 422 ``profile_deleted``
        for a deleted one, and the settings are refused as on creation, confirmed or not."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> TwoStageResult[profiles.ProfileWrite]:
            return await profiles.update_profile(
                self.db,
                profile_id,
                request,
                principal=principal,
                facts=await self._runtime_facts(),
                purposes=self.purposes,
                safety=await self._safety_facts(),
                start_job=backfill_job.start_job,
            )

        return await self._keyed(
            ctx,
            "update_profile",
            run,
            material={"profile_id": profile_id, "body": _body(request)},
            keep=TwoStageResult.kept,
        )

    async def upgrade_pinned_stories(
        self, ctx: RequestContext, profile_id: str, request: profiles.UpgradePinned
    ) -> TwoStageResult[profiles.ProfileWrite]:
        """Bring every story pinned to an older version of the profile forward to its latest
        version (FR-PROF-7,8; #229), in two stages: the report lists each pinned story; with
        ``request.ignore_warnings`` (or a report without warnings) each pin is cleared, a
        data-producing increase for a story with history queued as a backfill
        (``upgrade_mode`` ``backfill``) or applied with a coverage gap (``forward_only``).
        404 for an unknown profile."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> TwoStageResult[profiles.ProfileWrite]:
            return await profiles.upgrade_pinned(
                self.db,
                profile_id,
                request,
                principal=principal,
                facts=await self._runtime_facts(),
                purposes=self.purposes,
                start_job=backfill_job.start_job,
            )

        return await self._keyed(
            ctx,
            "upgrade_pinned_stories",
            run,
            material={"profile_id": profile_id, "body": _body(request)},
            keep=TwoStageResult.kept,
        )

    async def copy_profile(
        self,
        ctx: RequestContext,
        profile_id: str,
        request: profiles.ProfileCopy,
        *,
        version: int | None = None,
    ) -> profiles.ProfileWrite:
        """A new profile, owned by ``request.owner`` or else the requesting principal, at
        version 1 with the settings of the profile's latest version (``version``: that one's).
        A preset or a deleted profile copies like any other; 404 for an unknown profile or
        version. The answer warns as a creation's does (#456)."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> profiles.ProfileWrite:
            return await profiles.copy_profile(
                self.db,
                profile_id,
                request,
                principal=principal,
                version=version,
                safety=await self._safety_facts(),
            )

        return await self._keyed(
            ctx,
            "copy_profile",
            run,
            material={"profile_id": profile_id, "version": version, "body": _body(request)},
        )

    async def validate_profile(
        self,
        ctx: RequestContext,
        profile_id: str,
        request: profiles.ProfileValidate | None = None,
    ) -> ProfileValidation:
        """Validate ``request.settings`` (a dry run that writes nothing), or the profile's latest
        version, against the delivered modules and the dependency graph (FR-PROF-2,4): the
        result when valid, else 422 ``invalid_profile`` naming the missing dependencies and
        undelivered settings. A valid result warns (``below_safety_minimum``, #156) when the
        profile's call cap is below a turn's safety minimum with the deployment's global
        model-assisted policies, and (#602) when a structured profile's ``budgets.deadline_ms``
        is below its safety minimum's calls at the deployment's latency estimates. 404 for an
        unknown profile."""
        estimates, models = await self._deployment_timing()
        return await profiles.validate_stored(
            self.db,
            profile_id,
            request,
            purposes=self.purposes,
            guardrail_calls=await policy_store.deployment_guardrail_calls(self.db),
            estimates=estimates,
            models=models,
        )

    async def delete_profile(self, ctx: RequestContext, profile_id: str) -> profiles.DeletedProfile:
        """Delete the profile (FR-PROF-1): it leaves listings and new assignment, and every
        story that uses it keeps running on its last version until the ``retention_sweep``
        purges it, once no story does. The answer warns of those stories and of the scenarios
        recommending it. The deployment's default cannot be deleted (409, ``reason:
        is_default``); a deleted profile is answered as it is; 404 for an unknown one."""
        principal = self.require_principal(ctx)
        return await self._keyed(
            ctx,
            "delete_profile",
            lambda _: profiles.delete_profile(self.db, profile_id, principal=principal),
            material={"profile_id": profile_id},
        )

    @refuses_nul()
    async def list_profile_versions(
        self, ctx: RequestContext, profile_id: str
    ) -> list[profiles.ProfileVersion]:
        """Every version of the profile, oldest first: number, time and author."""
        return await profiles.list_versions(self.db, profile_id)

    @refuses_nul()
    async def profile_schema(self, ctx: RequestContext) -> profiles.ProfileSchema:
        """What a profile may set on this deployment (FR-PROF-2): the JSON Schema of the
        delivered modules and levels, every delivered setting's three tags, the delivered
        modules with their levels, and the model purposes a profile may route."""
        return profiles.profile_schema(self.purposes)

    # -- a story's configuration: fingerprint, preview (FR-PROF-5,7,16; #109) ------------------

    async def _safety_facts(self, story_id: str | None = None) -> SafetyFacts:
        """What a profile's safety minimum counts beside its settings, for the budget warnings
        of profile writes and impact reports (#456): the deployment's global model-assisted
        policies, as ``validate_profile`` counts them; for a story's own report (``story_id``,
        #214), whether it has a bound synchronous write-capable provider, so its minimum counts
        the outcome step (O). A profile surface passes no story: O = 0 there."""
        gi, go = await policy_store.deployment_guardrail_calls(self.db)
        synchronous = False
        if story_id is not None:
            async with self.db.connect() as conn:
                synchronous = await core_providers.synchronous_bound(conn, story_id)
        estimates, models = await self._deployment_timing()
        return SafetyFacts(
            guardrail_input=gi,
            guardrail_output=go,
            synchronous=synchronous,
            estimates=estimates,
            models=models,
        )

    async def _deployment_timing(
        self,
    ) -> tuple[dict[str, dict[str, float]], dict[str, str | None]]:
        """#602: the deployment's ``purpose_latency_estimates`` and the model each of the time
        minimum's purposes resolves to without a story's routes (a profile's own routes are
        laid over them by ``reservation.profile_models``)."""
        models = {purpose: await self.models.model_for(purpose) for purpose in MINIMUM_PURPOSES}
        return await self.models.latency_estimates(), models

    async def _runtime_facts(self) -> RuntimeFacts:
        """The model each delivered purpose resolves to and the prompt templates' hashes: what
        a fingerprint needs from the Orchestrator."""
        async with self.db.connect() as conn:
            return await model_facts.runtime_facts(conn)

    async def impact_preview(
        self, ctx: RequestContext, story_id: str, request: ImpactPreviewRequest
    ) -> ImpactReport:
        """The impact report of assigning ``request.profile_id`` to the story and/or applying
        ``request.overrides`` (FR-PROF-7), with the fingerprints before and after (FR-PROF-16).
        ``request.overrides`` is a JSON merge patch over the story's overrides, applied as
        ``set_profile_overrides`` applies one, so the report is the one that write would answer.
        Writes nothing, so it takes no ``Idempotency-Key``. 404 for an unknown story, 422
        ``profile_deleted`` for a profile that cannot be assigned, 422 ``validation_error`` or
        ``invalid_profile`` for a configuration that cannot run."""
        return await impact.preview(
            self.db,
            story_id,
            request,
            facts=await self._runtime_facts(),
            purposes=self.purposes,
            safety=await self._safety_facts(story_id),
        )

    @refuses_nul()
    async def get_effective_config(
        self, ctx: RequestContext, story_id: str
    ) -> effective.EffectiveConfig:
        """The story's effective configuration (FR-PROF-5,16): the deployment's defaults, the
        profile and the version it runs on (``pinned`` when an unavailable upgrade kept an
        earlier one), its overrides with their revision, every delivered setting at its
        effective value (defaults, then the profile's version, then the overrides), the
        fingerprint, the capabilities, the ones a gap fill accepts (``gap_fillable``, #790) and
        the quality status. 404 for an unknown story."""
        return await effective.read(self.db, story_id, await self._runtime_facts())

    @refuses_nul()
    async def get_story_guarantees(
        self, ctx: RequestContext, story_id: str
    ) -> guarantees.GuaranteeTable:
        """The guarantee table (FR-VERIFY-15, FR-PROF-12; #132) of the story's effective
        configuration, its overrides included, with the profile and version it runs on. 404 for
        an unknown story."""
        return await effective.read_guarantees(self.db, story_id)

    async def assign_engine_profile(
        self, ctx: RequestContext, story_id: str, request: story_profile.ProfileAssignment
    ) -> TwoStageResult[effective.EffectiveConfig]:
        """Run the story under another engine profile, at its latest version, from its next turn
        (FR-PROF-1,7). The story keeps its overrides, and the new combination must run (422
        ``invalid_profile``, naming them). Two-stage (#109): a change its impact report warns
        of applies only with ``request.ignore_warnings``; otherwise the result is the report,
        nothing is written and the ``Idempotency-Key`` is released. The story's own profile
        changes nothing. A story-scoped configuration change: the story's ``config_revision``
        moves. A confirmed assignment whose upgrade is unavailable (M3's interim rule) is
        applied with the story's configuration as it was, and writes nothing. 404 for an unknown
        story, 422 ``profile_deleted`` for a profile that cannot be assigned, 409
        ``story_archived`` for an archived story when the call would change something (naming
        the story's own profile answers 200 and writes nothing)."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> TwoStageResult[effective.EffectiveConfig]:
            await self.check_expected_revision(ctx, story_id)
            return await story_profile.assign_profile(
                self.db,
                story_id,
                request,
                principal=principal,
                facts=await self._runtime_facts(),
                purposes=self.purposes,
                safety=await self._safety_facts(story_id),
                start_job=backfill_job.start_job,
            )

        found = await self._keyed(
            ctx,
            "assign_engine_profile",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
            keep=TwoStageResult.kept,
        )
        if found.applied:
            # #232: a downgrade to Lite rebuilds the summary; its job runs after the commit.
            await summary_port.notify(self.db, story_id)
        return found

    async def set_profile_overrides(
        self, ctx: RequestContext, story_id: str, request: story_profile.ProfileOverridesPatch
    ) -> TwoStageResult[effective.EffectiveConfig]:
        """Change the story's overrides of its profile's dials (FR-PROF-5) with a JSON merge
        patch (``null`` removes an override). The overrides must be a settings document of
        delivered settings and the whole configuration must run (422 ``validation_error`` or
        ``invalid_profile``); ``request.expected_revision``, when given, must be the overrides'
        revision (409 ``revision_conflict``). Two-stage (#109), like an assignment. A
        story-scoped configuration change: the story's ``config_revision`` and the overrides'
        revision move. A confirmed patch that adds data-producing capability to a story with
        history upgrades it by ``upgrade_mode`` (#228, #229). 404 for an unknown
        story, 409 ``story_archived`` for an archived story when the call would change
        something (a patch that changes no setting answers 200 and writes nothing)."""
        principal = self.require_principal(ctx)

        async def run(ctx: RequestContext) -> TwoStageResult[effective.EffectiveConfig]:
            await self.check_expected_revision(ctx, story_id)
            return await story_profile.set_overrides(
                self.db,
                story_id,
                request,
                principal=principal,
                facts=await self._runtime_facts(),
                purposes=self.purposes,
                safety=await self._safety_facts(story_id),
                start_job=backfill_job.start_job,
            )

        found = await self._keyed(
            ctx,
            "set_profile_overrides",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
            keep=TwoStageResult.kept,
        )
        if found.applied:
            # #232: a downgrade to Lite rebuilds the summary; its job runs after the commit.
            await summary_port.notify(self.db, story_id)
        return found

    # -- backfill (FR-PROF-9; #228) ----------------------------------------------------------------

    async def start_backfill(
        self, ctx: RequestContext, story_id: str, request: core_backfill.BackfillRequest
    ) -> core_backfill.GapFill:
        """A gap fill of the story's history (#228): the capabilities its configuration has on
        (or ``request.capabilities``), over the turns they do not cover. Without
        ``ignore_warnings`` it answers the estimate and writes nothing; with it the story is
        paused and a backfill job queued (REST 202). 409 ``nothing_to_backfill`` with no gap,
        409 ``backfill_in_progress`` while one runs."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> core_backfill.GapFill:
            return await core_backfill.gap_fill(
                self.db,
                story_id,
                request,
                principal=principal,
                start_job=backfill_job.start_job,
                complete_conflicts=backfill_job.complete_now,
            )

        return await self._keyed(
            ctx,
            "start_backfill",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    @refuses_nul()
    async def get_backfill(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        conflicts: Literal["open", "all"] = "open",
        limit: int = 50,
    ) -> core_backfill.Backfill:
        """The story's latest backfill, any kind (#228), with its conflicts (#230: the open
        ones, or ``all``); 404 ``backfill_not_found``."""
        return await core_backfill.get(self.db, story_id, conflicts=conflicts, limit=limit)

    async def resolve_backfill_conflict(
        self,
        ctx: RequestContext,
        story_id: str,
        conflict_id: str,
        request: backfill_conflicts.ResolveRequest,
    ) -> backfill_conflicts.Resolved:
        """Settle one of a backfill's open conflicts (FR-PROF-10; #230): the chosen statement
        is canon for the overlap and the others in-world claims; the last one completes the
        backfill in the same call. 404 ``backfill_not_found`` / ``backfill_conflict_not_found``,
        409 ``backfill_not_awaiting_conflicts`` / ``backfill_conflict_closed``, 422
        ``invalid_resolution``."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> backfill_conflicts.Resolved:
            found = await backfill_conflicts.resolve(
                self.db,
                story_id,
                conflict_id,
                request,
                principal=principal,
                complete=backfill_job.complete_now,
            )
            async with self.db.connect() as conn:
                revision = await conn.scalar(
                    select(stories_table.c.timeline_revision).where(stories_table.c.id == story_id)
                )
            return dataclasses.replace(found, timeline_revision=int(revision or 0))

        return await self._keyed(
            ctx,
            "resolve_backfill_conflict",
            run,
            story_id=story_id,
            material={"story_id": story_id, "conflict_id": conflict_id, "body": _body(request)},
        )

    async def cancel_backfill(
        self, ctx: RequestContext, story_id: str
    ) -> core_backfill.BackfillCancelled:
        """Cancel the story's running backfill (#228): its rows discarded, its chunks dropped, the
        story resumed on its configuration. 404 ``backfill_not_found``, 409
        ``backfill_not_cancellable`` once it has ended."""
        principal = self.require_principal(ctx)

        async def run(_: RequestContext) -> core_backfill.BackfillCancelled:
            found = await core_backfill.cancel(self.db, story_id, principal=principal)
            async with self.db.connect() as conn:
                revision = await conn.scalar(
                    select(stories_table.c.timeline_revision).where(stories_table.c.id == story_id)
                )
            return core_backfill.BackfillCancelled(found, int(revision or 0))

        return await self._keyed(
            ctx, "cancel_backfill", run, story_id=story_id, material={"story_id": story_id}
        )

    # -- history rewrite sessions (FR-REWRITE-1,2,4,7; #223) ---------------------------------------

    async def open_rewrite(
        self,
        ctx: RequestContext,
        story_id: str,
        request: rewrite_api.RewriteRequest,
        *,
        viewpoint: str | None = None,
    ) -> rewrite_api.RewriteWrite:
        """Open a rewrite session on the story (#223): the instruction is checked against the
        input guardrails, parsed into changes (asking when it is ambiguous, always with a
        recommended answer) and planned into a preview at the story's revision. Nothing about
        the story changes (FR-REWRITE-7). An omniscient call (403 ``omniscient_required``);
        404 story; 409 ``story_paused``; a stale expected revision 409 ``revision_conflict``;
        409 ``rewrite_session_limit``; 422 ``guardrail_violation``; a Lite story 409
        ``module_off``; 422 ``rewrite_unparseable`` or ``rewrite_noop``."""
        principal = self.require_principal(ctx)
        await self._erasure_gate(story_id)
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)

        async def run(_: RequestContext) -> rewrite_api.RewriteWrite:
            await rewrite_session.precheck(
                self.db, story_id, expected_revision=ctx.expected_revision
            )
            await self.gate_input(
                ctx,
                story_id,
                EntryPoint.REWRITE,
                [
                    GateText("body.instruction", request.instruction or "")
                    if request.line_edit is None
                    else GateText("body.line_edit.new_text", request.line_edit.new_text)
                ],
            )
            await rewrite_session.require_planner(self.db, story_id)
            return await rewrite_session.open_session(
                self.db, self.models, story_id, request, principal=principal
            )

        return await self._keyed(
            ctx,
            "open_rewrite",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    @refuses_nul()
    async def get_rewrite(
        self, ctx: RequestContext, story_id: str, session_id: str, *, viewpoint: str | None = None
    ) -> rewrite_api.RewriteSession:
        """A rewrite session with its preview and questions (#223); an omniscient read. 404
        ``rewrite_session_not_found`` for an unknown id or another story's."""
        await self._erasure_gate(story_id)
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)
        return await rewrite_session.get(self.db, story_id, session_id)

    @refuses_nul()
    async def list_rewrites(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        viewpoint: str | None = None,
        states: str | Sequence[str] = (),
        cursor: str | None = None,
        limit: int = rewrite_session.LIST_LIMIT,
    ) -> rewrite_api.RewriteList:
        """The story's rewrite sessions, newest first, filtered by ``states`` (#223); an
        omniscient read."""
        await self._erasure_gate(story_id)
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)
        return await rewrite_session.list_sessions(
            self.db, story_id, states=states, cursor=cursor, limit=limit
        )

    async def answer_rewrite(
        self,
        ctx: RequestContext,
        story_id: str,
        session_id: str,
        request: rewrite_api.AnswerRequest,
        *,
        viewpoint: str | None = None,
    ) -> rewrite_api.RewriteWrite:
        """Answer a rewrite session's questions (#223): validated all together (422
        ``invalid_answer``, nothing stored); free text is gated like the instruction; the
        session re-plans at the story's current revision. Allowed on a paused story (it
        changes no story truth). 409 ``rewrite_session_closed`` once the session ended."""
        principal = self.require_principal(ctx)
        await self._erasure_gate(story_id)
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)

        async def run(_: RequestContext) -> rewrite_api.RewriteWrite:
            texts = rewrite_session.free_texts(request)
            if texts:
                await self.gate_input(
                    ctx,
                    story_id,
                    EntryPoint.REWRITE,
                    [GateText(f"body.answers[{n}].text", text) for n, text in enumerate(texts)],
                )
            return await rewrite_session.answer(
                self.db, self.models, story_id, session_id, request, principal=principal
            )

        return await self._keyed(
            ctx,
            "answer_rewrite",
            run,
            story_id=story_id,
            material={"story_id": story_id, "session_id": session_id, "body": _body(request)},
        )

    async def cancel_rewrite(
        self,
        ctx: RequestContext,
        story_id: str,
        session_id: str,
        *,
        viewpoint: str | None = None,
    ) -> rewrite_api.RewriteWrite:
        """Cancel a rewrite session (#223): ``cancelled``, nothing committed. 409
        ``rewrite_session_closed`` once the session ended."""
        principal = self.require_principal(ctx)
        await self._erasure_gate(story_id)
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)

        async def run(_: RequestContext) -> rewrite_api.RewriteWrite:
            return await rewrite_session.cancel(self.db, story_id, session_id, principal=principal)

        return await self._keyed(
            ctx,
            "cancel_rewrite",
            run,
            story_id=story_id,
            material={"story_id": story_id, "session_id": session_id},
        )

    async def apply_directive(
        self,
        ctx: RequestContext,
        story_id: str,
        request: author_directives.DirectiveRequest,
        *,
        viewpoint: str | None = None,
    ) -> author_directives.DirectiveResult:
        """An author's directive (#226, FR-DIRECT-1,2,6): ephemeral guidance for the next reply,
        a durable change applied at the next inter-turn slot with the author's authority, or a
        change to the past routed into a rewrite session (REST 202). An omniscient call; 404;
        409 ``story_paused``; a stale expected revision 409 ``revision_conflict``; 422
        ``guardrail_violation`` before anything else is written; on a Lite story (#244,
        FR-LITE-8) a nudge or a lasting author fact, and one about the past a Lite rewrite
        session (#245); 422 ``directive_unparseable`` or
        ``directive_no_changes``; the State, clock and turn-slot refusals of the changes it
        applies."""
        principal = self.require_principal(ctx)
        await self._erasure_gate(story_id)
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)

        async def run(_: RequestContext) -> author_directives.DirectiveResult:
            await author_directives.precheck(
                self.db, story_id, expected_revision=ctx.expected_revision
            )
            await self.gate_input(
                ctx, story_id, EntryPoint.DIRECTIVE, [GateText("body.text", request.text)]
            )
            await author_directives.require_pipeline(self.db, story_id)
            return await author_directives.apply_directive(
                self.db, self.models, story_id, request, principal=principal
            )

        return await self._keyed(
            ctx,
            "apply_directive",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    async def merge_entities(
        self,
        ctx: RequestContext,
        story_id: str,
        request: rewrite_api.MergeRequest,
        *,
        viewpoint: str | None = None,
    ) -> rewrite_api.RewriteWrite:
        """Merge entities the author reveals to be one referent (#225, FR-PROP-7): a rewrite
        session of kind ``entity_merge`` (each other entity ``same_as`` the first), planned and
        cascaded like any rewrite under the request's modes. 422 ``merge_invalid``; otherwise
        the statuses of ``open_rewrite`` (ids only, so no input gate)."""
        principal = self.require_principal(ctx)
        await self._erasure_gate(story_id)
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)

        async def run(_: RequestContext) -> rewrite_api.RewriteWrite:
            await rewrite_session.precheck(
                self.db, story_id, expected_revision=ctx.expected_revision
            )
            return await rewrite_session.open_merge(
                self.db, self.models, story_id, request, principal=principal
            )

        return await self._keyed(
            ctx,
            "merge_entities",
            run,
            story_id=story_id,
            material={"story_id": story_id, "body": _body(request)},
        )

    @refuses_nul()
    async def list_amendments(
        self,
        ctx: RequestContext,
        story_id: str,
        *,
        viewpoint: str | None = None,
        status: str | None = None,
        cursor: str | None = None,
        limit: int = amendment_reads.LIST_DEFAULT,
    ) -> amendment_reads.AmendmentPage:
        """The story's amendments, newest first, optionally by ``status`` (#238); an
        omniscient read over the shared tables on any pipeline."""
        await self._erasure_gate(story_id)
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)
        async with self.db.connect() as conn:
            return await amendment_reads.list_amendments(
                conn, story_id, status=status, cursor=cursor, limit=limit
            )

    @refuses_nul()
    async def get_amendment(
        self,
        ctx: RequestContext,
        story_id: str,
        amendment_id: str,
        *,
        viewpoint: str | None = None,
    ) -> amendment_reads.AmendmentDetail:
        """One amendment with its parts, what it relies on and its dependents (#238); 404
        ``amendment_not_found``; an omniscient read."""
        await self._erasure_gate(story_id)
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)
        async with self.db.connect() as conn:
            return await amendment_reads.get_amendment(conn, story_id, amendment_id)

    async def undo_amendment(
        self,
        ctx: RequestContext,
        story_id: str,
        amendment_id: str,
        request: rewrite_api.AmendmentSessionRequest,
        *,
        viewpoint: str | None = None,
    ) -> rewrite_api.RewriteWrite:
        """Undo an amendment as a checked rewrite (#238, FR-REWRITE-10): a session of kind
        ``undo`` planned against the restored canon. 404 ``amendment_not_found``; 409
        ``amendment_already_reverted``, ``story_paused``, ``rewrite_session_limit``,
        ``module_off`` (a Lite story); 422 ``use_redo``; otherwise as ``open_rewrite``."""
        return await self._amendment_session(
            ctx, story_id, amendment_id, request, kind="undo", viewpoint=viewpoint
        )

    async def redo_amendment(
        self,
        ctx: RequestContext,
        story_id: str,
        amendment_id: str,
        request: rewrite_api.AmendmentSessionRequest,
        *,
        viewpoint: str | None = None,
    ) -> rewrite_api.RewriteWrite:
        """Redo a reverted amendment as a checked rewrite (#238): a session of kind ``redo``
        re-planning its original parts. 409 ``amendment_not_reverted``,
        ``amendment_already_redone``; otherwise as ``undo_amendment``."""
        return await self._amendment_session(
            ctx, story_id, amendment_id, request, kind="redo", viewpoint=viewpoint
        )

    async def _amendment_session(
        self,
        ctx: RequestContext,
        story_id: str,
        amendment_id: str,
        request: rewrite_api.AmendmentSessionRequest,
        *,
        kind: str,
        viewpoint: str | None,
    ) -> rewrite_api.RewriteWrite:
        principal = self.require_principal(ctx)
        await self._erasure_gate(story_id)
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)

        async def run(_: RequestContext) -> rewrite_api.RewriteWrite:
            await rewrite_session.precheck(
                self.db, story_id, expected_revision=ctx.expected_revision
            )
            return await rewrite_session.open_amendment_session(
                self.db,
                self.models,
                story_id,
                amendment_id,
                request,
                kind=kind,
                principal=principal,
            )

        return await self._keyed(
            ctx,
            f"{kind}_amendment",
            run,
            story_id=story_id,
            material={"story_id": story_id, "amendment_id": amendment_id, "body": _body(request)},
        )

    async def apply_rewrite(
        self,
        ctx: RequestContext,
        story_id: str,
        session_id: str,
        request: rewrite_api.ApplyRequest,
        *,
        viewpoint: str | None = None,
    ) -> rewrite_api.RewriteWrite:
        """Apply a rewrite session (#224): one atomic amendment with every part, repair and
        resolution, its questions and answers recorded as audit events; the revision moves by
        exactly one. 409 ``rewrite_session_closed``, ``rewrite_apply_in_progress``,
        ``story_paused``, ``rewrite_stale`` (another base than the preview's, a plan the
        final commit found stale and recomputed (#237), or a changed pipeline: the session is
        abandoned), ``rewrite_questions_pending``, ``record_in_flight``,
        ``erased_subject_referenced`` (the session abandoned); 422 ``base_revision_required``;
        503 ``rewrite_apply_failed`` (retryable, nothing written)."""
        principal = self.require_principal(ctx)
        await self._erasure_gate(story_id)
        ctx = with_requested(ctx, viewpoint, field="query.viewpoint")
        inspection.omniscient_read(ctx.viewpoint)

        async def run(ctx_: RequestContext) -> rewrite_api.RewriteWrite:
            async with self.db.connect() as conn:
                stored = await rewrite_session.stored_plan(conn, story_id, session_id)
                recorded = await rewrite_session.held_calls(conn, story_id, session_id)
            document = stored.get("directed")
            commit = None
            prepared = None
            if document is not None:
                # #241, #712: the directed regeneration the session held is played with the
                # amendment staged on its turn: one transaction.
                prepared = directed.Directed.of(dict(document))
                replay = RegenerateRequest.model_validate(document.get("regenerate") or {})
                commit = self._held_run(
                    ctx_, story_id, replay, principal, prepared, {}, recorded=recorded
                )
            written = await rewrite_session.apply_session(
                self.db,
                self.models,
                story_id,
                session_id,
                request,
                principal=principal,
                run=commit,
            )
            if prepared is not None and written.apply is not None:
                await directed.record(self.db, story_id, prepared, principal=principal)
            return written

        return await self._keyed(
            ctx,
            "apply_rewrite",
            run,
            story_id=story_id,
            material={"story_id": story_id, "session_id": session_id, "body": _body(request)},
        )

    # -- message feedback (FR-FB-1,2; #112) --------------------------------------------------------
    # A rating is a plain table write, not an operation: no ``Idempotency-Key`` (a repeated
    # request converges on the same row; REST flags the routes ``mutating=False``), no expected
    # revision, and nothing a story view, prompt or retrieval reads.

    async def rate_message(
        self,
        ctx: RequestContext,
        story_id: str,
        message_id: str,
        request: feedback.FeedbackRequest,
    ) -> feedback.FeedbackWrite:
        """Rate a generated message as the requesting principal (FR-FB-1): ``message_id`` is its
        ``message_rendered`` event's id. The first rating is ``created`` (REST 201) with the
        context the message was produced under; a different value replaces it and joins the
        history (200); the same value again changes nothing (200). Allowed on an archived story
        and during a turn. 404 for an unknown story or a message that is not a generated message
        of it; 422 ``unknown_feedback_tag``; 422 ``validation_error`` at ``body.text`` over the
        deployment's ``feedback_text_max_chars``."""
        principal = self.require_principal(ctx)
        return await feedback.rate(self.db, story_id, message_id, request, principal=principal)

    async def retract_feedback(
        self, ctx: RequestContext, story_id: str, message_id: str
    ) -> feedback.FeedbackRetraction:
        """Retract the requesting principal's rating of the message (FR-FB-1): its final value
        stays in the history. Nothing to retract is not an error (REST 204 either way). 404 for
        an unknown story or message."""
        principal = self.require_principal(ctx)
        return await feedback.retract(self.db, story_id, message_id, principal=principal)

    @refuses_nul()
    async def get_feedback(
        self, ctx: RequestContext, story_id: str, message_id: str
    ) -> feedback.Feedback:
        """The requesting principal's own rating of the message, with its history, newest first
        (``rating`` null when it has none). It needs the principal, whose rating it is (400
        ``principal_required``), and no viewpoint: a rating is never story content. 404 for an
        unknown story or message."""
        value, problem = requesting_principal(ctx.principal)
        if problem is not None or value is None:
            raise PrincipalRequired(
                f"reading a rating needs the requesting principal: it is theirs ({problem})"
            )
        return await feedback.read(self.db, story_id, message_id, principal=value)

    # -- feedback reporting and export (FR-FB-3,4, FR-ADMIN-8; #126) -------------------------------
    # Flag-only: these read feedback for people to look at; nothing in a turn, a profile or a
    # guardrail reads them (the import-linter contract ``feedback-is-flag-only``).

    @refuses_nul()
    async def feedback_aggregates(
        self,
        ctx: RequestContext,
        group_by: feedback_reporting.FeedbackGroupBy,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
        story_id: str | None = None,
    ) -> feedback_reporting.FeedbackAggregates:
        """The current ratings grouped by one dimension (FR-FB-3), each group with its counts,
        mean, histogram, tags and implicit signals (regenerations, regenerations soon after a
        low rating, swaps back, rewinds), and the totals. ``start``/``end`` bound when a rating
        was first given (inclusive, exclusive); ``story_id`` narrows to one story. 422 for a
        window that ends before it starts; 404 for an unknown story."""
        return await feedback_reporting.aggregates(
            self.db, group_by, start=start, end=end, story_id=story_id
        )

    @refuses_nul()
    async def feedback_review(
        self,
        ctx: RequestContext,
        review: feedback_reporting.FeedbackReviewList,
        *,
        story_id: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        tag: str | None = None,
        limit: int = feedback_reporting.DEFAULT_PAGE,
        cursor: str | None = None,
    ) -> feedback_reporting.FeedbackReviewPage:
        """A page of the ``guardrail`` or ``memory`` review list (FR-FB-3): the current ratings
        carrying the list's tags, newest first, with the message, the input it answered and its
        context. 422 for a window that ends before it starts, a tag not on the list or a cursor
        another listing gave; 404 for an unknown story. Ratings of a story the erasure
        reconciler holds blocked are left out; the ledger is compared first (#360)."""
        if not self._erasure_marked:
            await self._mark_erasures()
        return await feedback_reporting.review(
            self.db,
            review,
            story_id=story_id,
            start=start,
            end=end,
            tag=tag,
            limit=limit,
            cursor=cursor,
        )

    async def export_feedback(
        self, ctx: RequestContext, request: feedback_export.FeedbackExportRequest
    ) -> feedback_export.FeedbackExportWritten:
        """Export the current ratings as labelled cases (FR-FB-4): one JSON Lines file in the
        blob store, recorded in the export log with the principal. 403
        ``feedback_export_disabled`` while the deployment's ``feedback_export`` is off (checked
        after the request and before its ``Idempotency-Key``, so a refusal writes nothing); 422
        for a window that ends before it starts or ``min_rating`` above ``max_rating``. Keyed per
        deployment: a retry returns the stored answer and writes no second file. Ratings of a
        story the erasure reconciler holds blocked are left out; the ledger is compared first
        (#360)."""
        principal = self.require_principal(ctx)
        feedback_export.check_request(request)
        await feedback_export.require_enabled(self.db)
        if not self._erasure_marked:
            await self._mark_erasures()
        return await self._keyed(
            ctx,
            "export_feedback",
            lambda _: feedback_export.export(self.db, self.media, request, principal=principal),
            material={"body": request.model_dump(mode="json", by_alias=True)},
        )

    @refuses_nul()
    async def list_feedback_exports(
        self,
        ctx: RequestContext,
        *,
        limit: int = feedback_export.DEFAULT_PAGE,
        cursor: str | None = None,
    ) -> feedback_export.FeedbackExportPage:
        """The export log (FR-FB-4), newest first: who exported what, and when."""
        return await feedback_export.list_exports(self.db, limit=limit, cursor=cursor)

    @refuses_nul()
    async def get_feedback_export(
        self, ctx: RequestContext, export_id: str
    ) -> feedback_export.FeedbackExport:
        """One export's record; 404 for an unknown export."""
        return await feedback_export.read(self.db, export_id)

    @refuses_nul()
    async def get_feedback_export_content(
        self, ctx: RequestContext, export_id: str
    ) -> feedback_export.FeedbackExportContent:
        """The export's file (``application/x-ndjson``), delivered: the first download marks the
        export ``downloaded_at``, and from then on it is outside the erasure boundary
        (FR-ADMIN-8). 404 for an unknown export or one whose file was deleted. An undelivered
        export with a case of a story the erasure reconciler holds blocked (#370), or while a
        catalog-scope erasure is pending (#378), is 503 ``erasure_pending`` and stays
        undelivered; the ledger is compared first."""
        if not self._erasure_marked:
            await self._mark_erasures()
        return await feedback_export.content(self.db, self.media, export_id)

    async def delete_feedback_export(
        self, ctx: RequestContext, export_id: str
    ) -> feedback_export.FeedbackExportDeleted:
        """Delete the export's file; its record stays, marked with who deleted it and when.
        Deleting it again changes nothing (REST 204 either way); 404 for an unknown export. The
        delete is idempotent by itself and takes no ``Idempotency-Key``."""
        principal = self.require_principal(ctx)
        return await feedback_export.delete(self.db, self.media, export_id, principal=principal)


ERASURE_GATE_EXEMPT = frozenset({"delete_story"})
"""Methods naming a story that a blocked story still answers (#125): deleting it settles its
pending erasures. Every other public coroutine method naming a story refuses a story the
erasure reconciler blocked (503 ``erasure_pending``): one with a ``story_id`` parameter, and one
with ``entity_type`` and ``entity_id`` parameters when ``entity_type`` is ``story`` (the
ownership and relation methods behind ``/stories/{story_id}/owner`` and ``.../relations``)."""
ERASURE_GATED_ATTRIBUTE = "__epistrel_erasure_gated__"


def _erasure_gated[F: Callable[..., Awaitable[Any]]](method: F) -> F:
    signature = inspect.signature(method)

    @functools.wraps(method)
    async def gated(self: Engine, *args: Any, **kwargs: Any) -> Any:
        story_id = _named_story(signature.bind_partial(self, *args, **kwargs).arguments)
        if story_id is not None:
            await self._erasure_gate(story_id)
        return await method(self, *args, **kwargs)

    setattr(gated, ERASURE_GATED_ATTRIBUTE, True)
    return gated  # type: ignore[return-value]


def _names_a_story(parameters: Mapping[str, Any]) -> bool:
    """Whether a method with ``parameters`` can name a story (#125)."""
    return "story_id" in parameters or {"entity_type", "entity_id"} <= parameters.keys()


def _named_story(arguments: Mapping[str, Any]) -> str | None:
    """The story a call's bound ``arguments`` name: its ``story_id``, or its ``entity_id`` when
    its ``entity_type`` is ``story``. An unknown entity type names none here: the method itself
    answers it (422 ``validation_error``)."""
    story_id = arguments.get("story_id")
    if isinstance(story_id, str):
        return story_id
    entity_id = arguments.get("entity_id")
    if isinstance(entity_id, str) and arguments.get("entity_type") == EntityType.STORY.value:
        return entity_id
    return None


def gate_story_methods(engine_class: type) -> None:
    """Put the erasure block (#125) in front of every public coroutine method of
    ``engine_class`` that can name a story (a ``story_id``, or an ``entity_type`` and
    ``entity_id``), except ``ERASURE_GATE_EXEMPT``: one check in the Engine, so the REST API and
    the in-process library refuse alike."""
    for name, member in list(vars(engine_class).items()):
        if name.startswith("_") or name in ERASURE_GATE_EXEMPT:
            continue
        if not inspect.iscoroutinefunction(member) or getattr(
            member, ERASURE_GATED_ATTRIBUTE, False
        ):
            continue
        if _names_a_story(inspect.signature(member).parameters):
            setattr(engine_class, name, _erasure_gated(member))


CATALOG_PARAMETERS: Mapping[str, str] = {
    "character_id": catalog_block.CHARACTER,
    "scenario_id": catalog_block.SCENARIO,
    "persona_id": catalog_block.PERSONA,
    "media_id": catalog_block.MEDIA,
    "upload_id": catalog_block.UPLOAD,
}
"""The parameters that name a catalog entry (in a method without a ``story_id``), and its kind
(#346). ``entity_type`` with ``entity_id`` or ``entry_id`` names one when the type is a catalog
kind (``CATALOG_ENTITY_TYPES``)."""
CATALOG_ENTITY_TYPES = frozenset(
    {catalog_block.CHARACTER, catalog_block.SCENARIO, catalog_block.PERSONA, catalog_block.MEDIA}
)
CATALOG_GATED_ATTRIBUTE = "__epistrel_catalog_gated__"


def _names_an_entry(parameters: Mapping[str, Any]) -> bool:
    """Whether a method with ``parameters`` can name a catalog entry (#346). A method naming a
    story is the story's: its ``character_id`` is a story character."""
    if "story_id" in parameters:
        return False
    return any(name in parameters for name in CATALOG_PARAMETERS) or (
        "entity_type" in parameters and bool({"entity_id", "entry_id"} & parameters.keys())
    )


def _named_entry(arguments: Mapping[str, Any]) -> tuple[str, str] | None:
    """The catalog entry a call's bound ``arguments`` name, as ``(kind, id)``."""
    for name, kind in CATALOG_PARAMETERS.items():
        value = arguments.get(name)
        if isinstance(value, str):
            return kind, value
    entity_type = arguments.get("entity_type")
    entity_id = arguments.get("entity_id", arguments.get("entry_id"))
    if isinstance(entity_id, str) and isinstance(entity_type, str):
        kind = str(entity_type)
        if kind in CATALOG_ENTITY_TYPES:
            return kind, entity_id
    return None


def _catalog_entries_of(request: StoryFromScenario) -> list[tuple[str, str]]:
    """The catalog entries a story created from a scenario copies: the scenario, the catalog
    characters filling its roles, and the players' saved personas."""
    found = [(catalog_block.SCENARIO, str(request.scenario.id))]
    found += [
        (catalog_block.CHARACTER, str(slot.catalog_id))
        for slot in request.slots.values()
        if slot.catalog_id is not None
    ]
    for player in request.players.values():
        persona_id = getattr(player.persona, "id", None)
        if isinstance(persona_id, str):
            found.append((catalog_block.PERSONA, persona_id))
    return found


def _catalog_gated[F: Callable[..., Awaitable[Any]]](method: F) -> F:
    signature = inspect.signature(method)

    @functools.wraps(method)
    async def gated(self: Engine, *args: Any, **kwargs: Any) -> Any:
        entry = _named_entry(signature.bind_partial(self, *args, **kwargs).arguments)
        if entry is not None:
            await self._catalog_gate(*entry)
        return await method(self, *args, **kwargs)

    setattr(gated, CATALOG_GATED_ATTRIBUTE, True)
    return gated  # type: ignore[return-value]


def gate_catalog_methods(engine_class: type) -> None:
    """Put the catalog's restore-window block (#346, ADR-157) in front of every public coroutine
    method of ``engine_class`` that can name a catalog entry (``_names_an_entry``), reads and
    writes alike, deletes included (deleting the subject would take the terms its reapply
    redacts by): one check in the Engine, so REST and the library refuse alike."""
    for name, member in list(vars(engine_class).items()):
        if name.startswith("_") or not inspect.iscoroutinefunction(member):
            continue
        if getattr(member, CATALOG_GATED_ATTRIBUTE, False):
            continue
        if _names_an_entry(inspect.signature(member).parameters):
            setattr(engine_class, name, _catalog_gated(member))


NUL_GATED_PARAMETERS = frozenset({"story_id", "entity_id", "entry_id", *CATALOG_PARAMETERS})
"""What the erasure and catalog gates (#125, #346) look up before a method runs: in a method
that is not a ``refuses_nul`` read (a mutation), these are the arguments checked for NUL ahead
of the gates, which would otherwise pass one to SQL before ``_keyed`` refuses it (#278)."""


def _plain(value: Any) -> Any:
    """``value`` as the JSON-like data ``refuse_nul`` walks: strings, and sequences and mappings
    of them (``None`` for anything else: a model, bytes, a number)."""
    if isinstance(value, str | dict | list | tuple):
        return value
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, Sequence | set | frozenset) and not isinstance(value, bytes | bytearray):
        return list(value)
    return None


def nul_location_of(parameter: inspect.Parameter) -> tuple[str, ...]:
    """The field a NUL in ``parameter`` is refused at: its name when positional (as ``_keyed``
    names a ``story_id``), ``query.<name>`` when keyword-only (as the reads with their own
    filters name theirs)."""
    keyword = parameter.kind is inspect.Parameter.KEYWORD_ONLY
    return ("query", parameter.name) if keyword else (parameter.name,)


def nul_guarded_parameters(method: Callable[..., Any]) -> list[inspect.Parameter]:
    """The parameters of an ``Engine`` coroutine method that ``guard_nul_methods`` checks: every
    one of a ``refuses_nul`` read but ``self``, ``ctx`` and its ``own``; a gated method's
    ``NUL_GATED_PARAMETERS``; none otherwise."""
    parameters = inspect.signature(method).parameters
    own = getattr(method, NUL_CHECKED_ATTRIBUTE, None)
    if isinstance(own, tuple):
        return [p for name, p in parameters.items() if name not in {"self", "ctx", *own}]
    if getattr(method, ERASURE_GATED_ATTRIBUTE, False) or getattr(
        method, CATALOG_GATED_ATTRIBUTE, False
    ):
        return [p for name, p in parameters.items() if name in NUL_GATED_PARAMETERS]
    return []


def _nul_guarded[F: Callable[..., Awaitable[Any]]](
    method: F, checked: Sequence[inspect.Parameter]
) -> F:
    signature = inspect.signature(method)
    locations = [(parameter.name, nul_location_of(parameter)) for parameter in checked]

    @functools.wraps(method)
    async def guarded(*args: Any, **kwargs: Any) -> Any:
        try:
            bound = signature.bind(*args, **kwargs)
        except TypeError:
            return await method(*args, **kwargs)  # the call's own TypeError
        for name, loc in locations:
            if name in bound.arguments:
                refuse_nul(_plain(bound.arguments[name]), loc)
        return await method(*args, **kwargs)

    return guarded  # type: ignore[return-value]


def guard_nul_methods(engine_class: type) -> None:
    """Refuse a NUL character (422 ``validation_error``, ``string_nul``: ``refuse_nul``, as #73
    made it for request bodies) in the arguments of every ``refuses_nul`` read and in the
    arguments the gates look up, before the gates run (#278). Run after the gates are in place,
    so the check is in front of them."""
    for name, member in list(vars(engine_class).items()):
        if name.startswith("_") or not inspect.iscoroutinefunction(member):
            continue
        checked = nul_guarded_parameters(member)
        if checked:
            setattr(engine_class, name, _nul_guarded(member, checked))


REPEATED_ATTRIBUTE = "__epistrel_repeated__"

_STRING_COLLECTIONS: tuple[Any, ...] = (
    Sequence,
    collections.abc.Iterable,
    collections.abc.Collection,
    collections.abc.Set,
    list,
    tuple,
    set,
    frozenset,
)


def _is_strings(annotation: Any) -> bool:
    """Whether ``annotation`` (or a member of its union) is a collection of ``str``:
    ``Sequence[str]``, ``Iterable[str]``, ``list[str]``, ``tuple[str, ...]`` and the like."""
    if isinstance(annotation, types.UnionType) or typing.get_origin(annotation) is typing.Union:
        return any(_is_strings(member) for member in typing.get_args(annotation))
    arguments = typing.get_args(annotation)
    return (
        typing.get_origin(annotation) in _STRING_COLLECTIONS
        and bool(arguments)
        and all(argument is str or argument is Ellipsis for argument in arguments)
    )


def repeated_parameters(method: Callable[..., Any]) -> tuple[str, ...]:
    """The parameters of ``method`` typed as a collection of strings (a repeatable filter, or
    a list of ids): the ones ``normalise_repeated_methods`` takes a plain string in as one
    value."""
    hints = typing.get_type_hints(inspect.unwrap(method))
    return tuple(
        name
        for name in inspect.signature(method).parameters
        if name in hints and _is_strings(hints[name])
    )


def _repeated_normalised[F: Callable[..., Awaitable[Any]]](method: F, names: Sequence[str]) -> F:
    signature = inspect.signature(method)

    @functools.wraps(method)
    async def normalised(*args: Any, **kwargs: Any) -> Any:
        try:
            bound = signature.bind(*args, **kwargs)
        except TypeError:
            return await method(*args, **kwargs)  # the call's own TypeError
        for name in names:
            if isinstance(bound.arguments.get(name), str):
                bound.arguments[name] = (bound.arguments[name],)
        return await method(*bound.args, **bound.kwargs)

    setattr(normalised, REPEATED_ATTRIBUTE, tuple(names))
    return normalised  # type: ignore[return-value]


def normalise_repeated_methods(engine_class: type) -> None:
    """Take a plain string as one value in every collection-of-strings parameter of every
    public coroutine method of ``engine_class`` (#324, as #110 made it for the catalog search):
    a ``str`` is itself a ``Sequence[str]``, so ``relation="editor:p-c"`` was read one character
    at a time. One query parameter is one value over REST; the library now agrees. Run first,
    so the method's body (and nothing in front of it) sees the value as given."""
    for name, member in list(vars(engine_class).items()):
        if name.startswith("_") or not inspect.iscoroutinefunction(member):
            continue
        if names := repeated_parameters(member):
            setattr(engine_class, name, _repeated_normalised(member, names))


STRICT_SCALARS_ATTRIBUTE = "__epistrel_strict_scalars__"

_SCALARS: tuple[type, ...] = (int, float, bool)


def _union_members(annotation: Any) -> tuple[Any, ...]:
    if isinstance(annotation, types.UnionType) or typing.get_origin(annotation) is typing.Union:
        return tuple(m for a in typing.get_args(annotation) for m in _union_members(a))
    return (annotation,)


def scalar_parameters(method: Callable[..., Any]) -> dict[str, Any]:
    """The parameters of ``method`` typed ``int``, ``float`` or ``bool`` (alone or in a union,
    with ``None`` or not): their names and annotations, which ``strict_scalar_methods`` checks."""
    hints = typing.get_type_hints(inspect.unwrap(method))
    return {
        name: hints[name]
        for name in inspect.signature(method).parameters
        if name in hints and any(m in _SCALARS for m in _union_members(hints[name]))
    }


def scalar_location_of(parameter: inspect.Parameter) -> tuple[str, str]:
    """Where a mistyped scalar is refused: ``query.<name>`` for a keyword-only parameter (a
    query parameter over REST), ``path.<name>`` for a positional one (a path parameter)."""
    keyword = parameter.kind is inspect.Parameter.KEYWORD_ONLY
    return ("query" if keyword else "path", parameter.name)


def _strict_scalars[F: Callable[..., Awaitable[Any]]](method: F, checked: Mapping[str, Any]) -> F:
    signature = inspect.signature(method)
    checks: list[tuple[str, bool, TypeAdapter[Any], tuple[str, str]]] = []
    for name, annotation in checked.items():
        members = _union_members(annotation)
        optional = type(None) in members
        kept = tuple(m for m in members if m is not type(None))
        adapter: TypeAdapter[Any] = TypeAdapter(
            kept[0] if len(kept) == 1 else typing.Union[kept]  # noqa: UP007 - built at runtime
        )
        checks.append((name, optional, adapter, scalar_location_of(signature.parameters[name])))

    @functools.wraps(method)
    async def strict(*args: Any, **kwargs: Any) -> Any:
        try:
            bound = signature.bind(*args, **kwargs)
        except TypeError:
            return await method(*args, **kwargs)  # the call's own TypeError
        for name, optional, adapter, loc in checks:
            if name not in bound.arguments:
                continue
            value = bound.arguments[name]
            if value is None and optional:
                continue
            try:
                adapter.validate_python(value, strict=True)
            except ValidationError as refused:
                errors = [{**error, "loc": ()} for error in refused.errors(include_url=False)]
                raise InvalidRequest.from_errors(errors[:1], prefix=loc) from None
        return await method(*args, **kwargs)

    setattr(strict, STRICT_SCALARS_ATTRIBUTE, tuple(checked))
    return strict  # type: ignore[return-value]


def strict_scalar_methods(engine_class: type) -> None:
    """Refuse a mistyped ``int``, ``float`` or ``bool`` argument of every public coroutine
    method of ``engine_class`` (FR-API-3, FR-API-4; #445), as REST refuses ``?limit=true`` at
    ``query.limit``: pydantic's strict mode, so ``True`` is no integer, ``"7"`` and ``2.0`` are
    none either, and ``1`` is no boolean. 422 ``validation_error`` at ``query.<name>`` (or
    ``path.<name>``). Run after the gates, so the check is in front of them (only the NUL guard,
    run last, comes first)."""
    for name, member in list(vars(engine_class).items()):
        if name.startswith("_") or not inspect.iscoroutinefunction(member):
            continue
        if checked := scalar_parameters(member):
            setattr(engine_class, name, _strict_scalars(member, checked))


ISO_TIMES_ATTRIBUTE = "__epistrel_iso_times__"

_ISO_CHECKS: dict[type, Callable[[Any], Any]] = {
    datetime: iso.iso_date_time,
    date: iso.iso_date,
}


def time_parameters(method: Callable[..., Any]) -> dict[str, Callable[[Any], Any]]:
    """The parameters of ``method`` typed ``datetime`` or ``date`` (alone or with ``None``),
    each with the check ``iso_time_methods`` applies to it."""
    hints = typing.get_type_hints(inspect.unwrap(method))
    found: dict[str, Callable[[Any], Any]] = {}
    for name in inspect.signature(method).parameters:
        members = _union_members(hints[name]) if name in hints else ()
        for kind, check in _ISO_CHECKS.items():
            if kind in members:
                found[name] = check
    return found


def _iso_times[F: Callable[..., Awaitable[Any]]](
    method: F, checked: Mapping[str, Callable[[Any], Any]]
) -> F:
    signature = inspect.signature(method)
    locations = {name: scalar_location_of(signature.parameters[name]) for name in checked}

    @functools.wraps(method)
    async def iso_times(*args: Any, **kwargs: Any) -> Any:
        try:
            bound = signature.bind(*args, **kwargs)
        except TypeError:
            return await method(*args, **kwargs)  # the call's own TypeError
        for name, check in checked.items():
            value = bound.arguments.get(name)
            if value is None:
                continue
            try:
                check(value)
            except ValueError as refused:
                field = ".".join(locations[name])
                raise InvalidRequest(str(refused), details={"field": field}) from None
        return await method(*args, **kwargs)

    setattr(iso_times, ISO_TIMES_ATTRIBUTE, tuple(checked))
    return iso_times  # type: ignore[return-value]


def iso_time_methods(engine_class: type) -> None:
    """Refuse a number given for a ``datetime`` or ``date`` argument of every public coroutine
    method of ``engine_class`` (FR-API-3, FR-API-4; #788), as REST refuses ``?until=258`` at
    ``query.until``: ``258``, ``0.0``, ``-1``, ``True`` or ``"258"`` is 422
    ``validation_error`` at ``query.<name>``, never a time that many seconds after the epoch.
    The value is passed on as given. Run beside ``strict_scalar_methods``."""
    for name, member in list(vars(engine_class).items()):
        if name.startswith("_") or not inspect.iscoroutinefunction(member):
            continue
        if checked := time_parameters(member):
            setattr(engine_class, name, _iso_times(member, checked))


normalise_repeated_methods(Engine)
gate_story_methods(Engine)
gate_catalog_methods(Engine)
strict_scalar_methods(Engine)
iso_time_methods(Engine)
guard_nul_methods(Engine)
# One span, summary line and count per outermost call of every public coroutine method (#74).
instrument.instrument_engine(Engine)
