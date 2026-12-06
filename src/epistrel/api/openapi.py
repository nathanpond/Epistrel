"""The one OpenAPI document (FR-API-1, NFR-MAINT-2; #73).

FastAPI builds the paths and the response/request components from the routes; ``build`` turns
that into the contract consumers generate clients from, and ``install`` makes the app serve it
at ``/openapi.json``. ``epistrel.tools.openapi`` writes the same document to
``docs/openapi.json`` and CI fails when the two differ.

What ``build`` adds or changes:

- OpenAPI 3.1, ``info.version`` fixed at the milestone (``"m6"``, not the package version, so a
  release does not churn the file), no ``servers``.
- FastAPI's default validation components (``HTTPValidationError``, ``ValidationError``) are
  removed: every error answers the one envelope (``Error``), and each operation declares the
  statuses and error codes it can answer, from the rules below plus ``OPERATION_ERRORS``.
- The headers the handlers read without declaring them: ``X-Epistrel-Principal`` (required on
  every mutation), ``Idempotency-Key``, ``X-Epistrel-Expected-Revision`` (story-scoped
  mutations), ``Prefer: respond-async`` (respond and ingest) and the ``viewpoint`` query.
- Response headers: ``Idempotency-Key`` and ``Idempotent-Replay`` on every mutation's success,
  ``Location`` on creations and 202s, ``Retry-After`` on 423 and 503, ``Content-Range`` on 416.
- ``GET /media/{media_id}/content`` (``auth.SIGNED_ROUTES``, #107) is documented as taking the
  credential or nothing (``security: [{HTTPBearer: []}, {}]``): a valid signed URL's ``exp`` and
  ``sig`` are its query parameters. ``PUT /media/uploads/{id}/parts/{n}`` takes raw bytes
  (``RAW_BODIES``).
- Components only the document needs: ``Error``, ``QueuedTurn`` (a queued turn's 202),
  ``StorySettingsPatch`` (``PATCH /stories/{id}/settings``'s body, which the Engine validates)
  and ``MediaUpload`` (the ``metadata`` part of ``POST /media``'s multipart body, which the
  route reads itself, #105; ``MULTIPART_BODIES``).
- Tags: stories, timeline, history, operations, settings, catalog, media, profiles, personas,
  principals, ownership, feedback, admin, ops. Every
  owned type's owner and relation routes (``routes.ownership``, #104) are tagged ``ownership``,
  whichever router serves them, and a story character's promotion (#114) ``catalog``.
- A route flagged ``mutating=False`` (``deps.route_flags``) is documented as a read with a
  principal: no ``Idempotency-Key``, idempotency errors, replay headers or expected revision.
- A read that answers the requesting principal's own record (``PRINCIPAL_READS``: a principal's
  rating of a message, #112) documents ``X-Epistrel-Principal`` as required, with its 400.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute, iter_route_contexts
from pydantic import BaseModel, ConfigDict, Field
from pydantic.json_schema import models_json_schema

from epistrel.api.auth import EXEMPT_ROUTES, MUTATING_METHODS, PRINCIPAL_HEADER, SIGNED_ROUTES
from epistrel.api.deps import (
    EXPECTED_REVISION_HEADER,
    MUTATING_EXTRA,
    PREFER_HEADER,
    RESPOND_ASYNC,
)
from epistrel.api.responses import STORY_PATH_PARAMETER
from epistrel.api.routes.operations import TurnIncompleteEvent, TurnSettledEvent
from epistrel.api.routes.ownership import OWNERSHIP_TAG, ownership_operation_ids
from epistrel.api.routes.stories import StorySettingsPatch
from epistrel.core.bundles.import_job import ImportMetadata
from epistrel.core.context import PRINCIPAL_PATTERN
from epistrel.core.genesis.models import StoryFromScenario
from epistrel.core.idempotency import IDEMPOTENCY_HEADER, IDEMPOTENT_REPLAY_HEADER, KEY_PATTERN
from epistrel.core.images.story_images import StoryImageRequest, StoryImageUpload
from epistrel.core.media.assets import POSTER_FILE_FIELD, MediaUpload
from epistrel.core.media.checks import IMAGE_VIEWPOINT_GUARANTEE
from epistrel.core.ownership import REGISTRY
from epistrel.core.profiles.certification import CertificationRecord
from epistrel.core.stories import StorySpec

SCHEMA_VERSION = "m6"
"""``info.version``: the milestone whose contract the document describes."""
OPENAPI_VERSION = "3.1.0"
TITLE = "Epistrel Engine"
REF = "#/components/schemas/{model}"

TAGS: list[dict[str, str]] = [
    {"name": "stories", "description": "Story lifecycle, turns, ingest and story-level text."},
    {"name": "timeline", "description": "Truncate, undo, regenerate, swap, variants and fork."},
    {"name": "history", "description": "The corrected history, for one output viewpoint."},
    {"name": "operations", "description": "One operation: the reference of a retried call."},
    {"name": "settings", "description": "A story's settings, guardrails and config changes."},
    {
        "name": "catalog",
        "description": "Catalog characters and scenarios: drafts, immutable published versions "
        "and their `card`/`full` projections (FR-CAT, FR-SCN-1..4,10).",
    },
    {
        "name": "media",
        "description": "Media assets: immutable, content-addressed images and videos with their "
        "declared depicted subjects, an optional moderation hook, and delete-as-retire "
        "(FR-MEDIA-1,2); byte ranges, short-lived signed URLs, resumable uploads and a poster "
        "for every video (FR-MEDIA-3).",
    },
    {
        "name": "images",
        "description": "Image jobs (FR-IMG-3,4): a generation runs as a background job outside "
        "any turn; its bytes stay in private staging, unreachable, until they pass every check. "
        "A consumer follows a job with a long-polling read and may cancel it. "
        + IMAGE_VIEWPOINT_GUARANTEE,
    },
    {
        "name": "profiles",
        "description": "Engine profiles: named, versioned sets of capability modules and dials "
        "that set how hard the engine works for a story (FR-PROF-1..4). The schema exposes only "
        "the modules and levels this deployment has delivered; presets are ordinary profiles. A "
        "story runs under its profile's latest version with its own overrides over it, on top "
        "of the deployment's defaults (FR-PROF-5,6).",
    },
    {
        "name": "personas",
        "description": "Player personas (FR-CAT-6): the name, gender, age and short description "
        "a player plays as, saved per principal for reuse. A persona is not a catalog entry, "
        "and a story keeps a snapshot of the one it was created with, so editing or deleting a "
        "persona never changes a story.",
    },
    {
        "name": "principals",
        "description": "Principal lookup (FR-AUTH-7): everything linked to a principal, owned "
        "and related, by type, with counts and pages. Principals are opaque and never "
        "resolved; offboarding is under `/admin/offboarding`.",
    },
    {
        "name": OWNERSHIP_TAG,
        "description": "Each owned entity's one owner and its relations (FR-AUTH-5,6): "
        "transfers and relation changes, recorded with the acting principal. Ownership and "
        "relations exist for listing, attribution and offboarding only; nothing gates on them "
        "(FR-AUTH-8).",
    },
    {
        "name": "feedback",
        "description": "Message feedback: each principal's rating (1 to 5) of a generated message, "
        "with reason tags and free text, recorded with the configuration the message was "
        "produced under (FR-FB-1). Feedback is an audit record: nothing in the story reads it, "
        "and it changes no engine behavior (FR-FB-2). Its aggregates with the implicit signals, "
        "the guardrail and memory review lists (FR-FB-3), and the operator's opt-in export of "
        "labelled cases under `/admin/feedback` (FR-FB-4) are flag-only reports.",
    },
    {
        "name": "purposes",
        "description": "Calling a consumer purpose, a model purpose an operator registered "
        "under `/admin/purposes` (FR-MODEL-15).",
    },
    {"name": "admin", "description": "Operator endpoints, all under `/admin` (FR-AUTH-1)."},
    {"name": "ops", "description": "Unauthenticated operational probes."},
]
TAG_NAMES = frozenset(tag["name"] for tag in TAGS)

ROUTE_TAGS: dict[str, str] = {
    "history": "history",
    "story_settings": "settings",
    "update_story_settings": "settings",
    "config_changes_story": "settings",
    "promote_character": "catalog",
    # The feedback export (#126) is an operator endpoint under ``/admin``, filed under feedback.
    "export_feedback": "feedback",
    "list_feedback_exports": "feedback",
    "get_feedback_export": "feedback",
    "get_feedback_export_content": "feedback",
    "delete_feedback_export": "feedback",
    **{
        operation_id: OWNERSHIP_TAG
        for entity_type in REGISTRY
        for operation_id in ownership_operation_ids(entity_type)
    },
}
"""Operations whose router tag is broader than the tag they belong under: some story routes,
and every owned type's owner and relation routes."""


class ErrorBody(BaseModel):
    """What went wrong: a stable snake_case ``code``, a human ``message`` and structured
    ``details`` (``field`` and ``errors`` for a ``validation_error``)."""

    model_config = ConfigDict(title="ErrorBody")

    code: str = Field(description="Stable, snake_case; branch on it, not on the message.")
    message: str
    details: dict[str, Any]


class Error(BaseModel):
    """The one error envelope every surface uses (docs/02 §9): REST answers it with the error's
    status; the library raises the matching ``EpistrelError``."""

    model_config = ConfigDict(
        title="Error",
        json_schema_extra={
            "examples": [
                {
                    "error": {
                        "code": "validation_error",
                        "message": "Field required",
                        "details": {
                            "field": "body.actor_character_id",
                            "errors": [
                                {
                                    "field": "body.actor_character_id",
                                    "message": "Field required",
                                    "type": "missing",
                                }
                            ],
                        },
                    }
                }
            ]
        },
    )

    error: ErrorBody


class QueuedTurn(BaseModel):
    """A turn that waits in the story's queue (FR-CONC-5): its operation and its place in the
    queue. ``GET /operations/{id}`` (the ``Location``) reports it once it has played."""

    model_config = ConfigDict(title="QueuedTurn")

    operation_id: str
    position: int


# -- errors ------------------------------------------------------------------------------------

ERROR_STATUS: dict[str, int] = {
    "principal_required": 400,
    "unauthenticated": 401,
    "omniscient_required": 403,
    "signature_invalid": 403,
    "url_expired": 403,
    "feedback_export_disabled": 403,
    "not_found": 404,
    "fact_not_found": 404,
    "certification_not_found": 404,
    "certification_not_valid": 409,
    "invalid_evidence": 422,
    "attestation_not_allowed": 422,
    "eval_run_not_allowed": 422,
    "invalid_setting": 422,
    "backfill_not_found": 404,
    "rewrite_session_not_found": 404,
    "rewrite_session_closed": 409,
    "rewrite_session_limit": 409,
    "rewrite_stale": 409,
    "rewrite_question_superseded": 409,
    "rewrite_questions_pending": 409,
    "rewrite_apply_in_progress": 409,
    "record_in_flight": 409,
    "checkpoint_not_found": 404,
    "eval_run_not_found": 404,
    "certification_run_not_found": 404,
    "client_event_conflict": 409,
    "idempotency_conflict": 409,
    "nothing_to_undo": 409,
    "not_latest_turn": 409,
    "record_inactive": 409,
    "amendment_already_reverted": 409,
    "amendment_not_found": 404,
    "external_value_not_overridable": 422,
    "amendment_not_reverted": 409,
    "amendment_already_redone": 409,
    "use_redo": 422,
    "certification_record_conflict": 409,
    "backfill_not_cancellable": 409,
    "backfill_in_progress": 409,
    "checkpoint_incomplete": 409,
    "nothing_to_backfill": 409,
    "pruned": 409,
    "job_not_found": 404,
    "image_job_not_found": 404,
    "export_not_ready": 409,
    "export_expired": 410,
    "bundle_too_large": 413,
    "corrupt_bundle": 422,
    "unsupported_format_version": 422,
    "story_importing": 409,
    "rating_required": 422,
    "prune_target_unknown": 422,
    "prune_target_ineligible": 422,
    "backfill_conflict_not_found": 404,
    "backfill_conflict_closed": 409,
    "backfill_not_awaiting_conflicts": 409,
    "invalid_resolution": 422,
    "certification_run_in_progress": 409,
    "already_corrected": 409,
    "revision_conflict": 409,
    "story_archived": 409,
    "story_paused": 409,
    "timeline_changed": 409,
    "erased_subject_referenced": 409,
    "settle_refused": 409,
    "unknown_chain": 409,
    "config_conflict": 409,
    "draft_stale": 409,
    "candidate_stale": 409,
    "not_configured": 409,
    "image_check_unconfigured": 409,
    "image_limit_reached": 409,
    "feedback_tag_in_use": 409,
    "listing_status_in_use": 409,
    "offboarding_in_progress": 409,
    "persona_name_taken": 409,
    "upload_closed": 409,
    "upload_incomplete": 409,
    "module_off": 409,
    "state_name_taken": 409,
    "fact_superseded": 409,
    "fact_inactive": 409,
    "gate_not_promotable": 409,
    "provider_exists": 409,
    # Consumer purposes (#824).
    "version_stale": 409,
    "version_not_found": 404,
    "purpose_archived": 410,
    # Consumer purpose calls (#825).
    "template_render_error": 422,
    "output_policy_violation": 422,
    "model_output_invalid": 502,
    "memory_text_empty": 422,
    "memory_text_too_long": 422,
    # Benched characters (#831).
    "character_benched": 409,
    "already_benched": 409,
    "not_benched": 409,
    "provider_in_use": 409,
    "length_required": 411,
    "draft_too_large": 413,
    "media_too_large": 413,
    "use_multipart": 413,
    "media_type_not_allowed": 415,
    "range_not_satisfiable": 416,
    "budget_below_safety_minimum": 422,
    "cannot_relax": 422,
    "deadline_below_safety_minimum": 422,
    "cast_limit_exceeded": 422,
    "checksum_mismatch": 422,
    "companion_follows_character": 422,
    "companion_slots_fixed": 422,
    "creation_conflicts": 422,
    "cursor_invalid": 422,
    "eligibility_failed": 422,
    "embedding_unreachable": 422,
    "entry_archived": 422,
    "guardrail_violation": 422,
    "holder_has_no_partition": 422,
    "self_attestation": 422,
    "turn_boundary_required": 422,
    "viewpoint_cannot_assign_truth": 422,
    "identity_merge_not_yet": 422,
    "antecedent_invalid": 422,
    "confidence_inconsistent": 422,
    "nesting_too_deep": 422,
    "inheritance_cycle": 422,
    "invalid_erasure_scope": 422,
    "invalid_amendment_part": 422,
    "invalid_certification_record": 422,
    "invalid_view": 422,
    "schedule_not_amendable": 422,
    "state_not_amendable": 422,
    "rewrite_unparseable": 422,
    "rewrite_noop": 422,
    "line_not_editable": 422,
    "beat_required": 422,
    "invalid_answer": 422,
    "base_revision_required": 422,
    "merge_invalid": 422,
    "directive_unparseable": 422,
    "directive_no_changes": 422,
    "directive_ambiguous": 422,
    "directive_split_required": 422,
    "steer_budget_exceeded": 409,
    "steer_too_long": 422,
    "author_fact_limit": 409,
    "unknown_erasure_candidate": 422,
    "invalid_listing_status": 422,
    "invalid_profile": 422,
    "locked_slot_reassigned": 422,
    "media_retired": 422,
    "candidate_not_found": 422,
    "images_disabled": 422,
    "invalid_range": 422,
    "invalid_time_zone": 422,
    "moderation_rejected": 422,
    "not_published": 422,
    "nothing_to_regenerate": 422,
    "override_not_allowed": 422,
    "part_invalid": 422,
    "persona_required": 422,
    "player_role_fixed": 422,
    "poster_extraction_failed": 422,
    "poster_invalid": 422,
    "poster_required": 422,
    "principal_reserved": 422,
    "profile_deleted": 422,
    "publish_invalid": 422,
    "rating_check_failed": 422,
    "rating_retired": 422,
    "scope_mismatch": 422,
    "seed_unnormalizable": 422,
    "seed_memory_invalid": 422,
    "span_not_found": 422,
    "state_constraint_violation": 422,
    "state_readonly_external": 422,
    "state_unpermitted": 422,
    "state_derived": 422,
    "clock_backward": 422,
    "clock_unanchored": 422,
    "clock_external": 422,
    "effect_not_found": 422,
    "provider_read_only": 422,
    "pin_limit_exceeded": 422,
    "key_mismatch": 422,
    "unknown_predicate": 422,
    "slot_required": 422,
    "subjects_required": 422,
    "position_invalid": 422,
    "viewpoint_invalid": 422,
    "camera_pov_invalid": 422,
    "camera_pov_not_present": 422,
    "viewpoint_protected_content": 422,
    "subjects_not_allowed": 422,
    "subject_invalid": 422,
    "viewpoint_perceived_nothing": 422,
    "transfer_target_invalid": 422,
    "transfer_target_required": 422,
    "unknown_feedback_tag": 422,
    "unsupported_event_kind": 422,
    "validation_error": 422,
    "viewpoint_unresolved": 422,
    "binding_incomplete": 422,
    "invalid_manifest": 422,
    "provider_unbound": 422,
    "provider_unregistered": 422,
    "story_busy": 423,
    "budget_exhausted": 503,
    "certification_unavailable": 503,
    "rewrite_apply_failed": 503,
    "too_many_waiters": 503,
    "rewrite_reach_failed": 503,
    "config_key_missing": 503,
    "config_missing": 503,
    "database_unavailable": 503,
    "erasure_pending": 503,
    "image_prompt_unavailable": 503,
    "ledger_unavailable": 503,
    "media_store_unavailable": 503,
    "model_unavailable": 503,
    "moderation_unavailable": 503,
    "original_in_flight_timeout": 503,
    "provider_unavailable": 503,
    "turn_interrupted": 503,
    # #1104 (ADR-225): a turn or call that ran out of its deadline, apart from a provider outage.
    "turn_deadline_exceeded": 504,
}
"""Every error code a route documents, with its status. ``config_conflict`` stands for the 409
a configuration write the current state refuses (its ``code`` is ``validation_error``, with
``details.reason``)."""

STATUS_TEXT = {
    400: "Bad request",
    401: "No valid service credential",
    403: "Forbidden",
    404: "Not found",
    409: "Conflict; nothing was written",
    410: "Gone; nothing was written",
    411: "The body's length is required; nothing was written",
    413: "Too large; nothing was written",
    415: "Unsupported media type; nothing was written",
    416: "Range not satisfiable",
    422: "Invalid request; nothing was written",
    423: "The story is busy",
    502: "The model's answer was unusable; nothing was written",
    503: "Unavailable; nothing was written",
    504: "The deadline passed before an answer; nothing was written",
}

_TURN = (
    "model_unavailable",
    "turn_deadline_exceeded",
    "provider_unavailable",
    "budget_exhausted",
    "turn_interrupted",
    "timeline_changed",
    "erased_subject_referenced",
)
_UPLOADED = (
    "subjects_required",
    "media_type_not_allowed",
    "media_too_large",
    "rating_retired",
    "moderation_rejected",
    "moderation_unavailable",
    "config_key_missing",
    "media_retired",
    "poster_invalid",
    "poster_required",
    "poster_extraction_failed",
    "media_store_unavailable",
    "erased_subject_referenced",
)
"""What storing an upload can answer, directly or from a resumable session (#105, #107)."""
_GATED = (
    "guardrail_violation",
    "budget_below_safety_minimum",
    "model_unavailable",
    "turn_deadline_exceeded",
)
_SCENARIO_SAVE = (
    "draft_too_large",
    "cast_limit_exceeded",
    "rating_retired",
    "media_retired",
    "erased_subject_referenced",
)
"""What a scenario's create or save can answer besides the rules' ``validation_error`` (#108)."""
_ADMIN_CONFIG = ("config_conflict",)
_MUTATION = ("story_archived", "story_paused", "erased_subject_referenced")
"""A mutation primitive's precheck and guard (#145)."""
_FACT_VERSION = (*_MUTATION, "module_off", "fact_not_found", "fact_superseded", "fact_inactive")
"""A call on one fact version (#145)."""
_TEXT_EDIT = ("story_archived", "story_paused", "timeline_changed", "erased_subject_referenced")
"""A pinned-memory or custom-instruction edit (#127: one prepared before an erasure that names
the erased subject is refused)."""

OPERATION_ERRORS: dict[str, tuple[str, ...]] = {
    "create_story": (
        *_GATED,
        "rating_retired",
        "viewpoint_unresolved",
        # a creation from a scenario (#119)
        "creation_conflicts",
        "slot_required",
        "locked_slot_reassigned",
        "player_role_fixed",
        "persona_required",
        "entry_archived",
        "not_published",
        "override_not_allowed",
        "eligibility_failed",
        "cast_limit_exceeded",
        "rating_check_failed",
        # a structured creation's canon seed that does not normalize (#149)
        "seed_unnormalizable",
        "profile_deleted",
        # A replay of a blocked story's creation (#369); a scenario, catalog character or
        # persona a pending catalog-scope erasure reaches (#346).
        "erasure_pending",
        "ledger_unavailable",
        # The scenario's required providers, and the request's provider bindings (#204).
        "provider_unregistered",
        "binding_incomplete",
        # #682: a provider binding naming an unregistered provider (``ProviderNotFound``).
        "not_found",
    ),
    # External-data providers (#204).
    "register_external_provider": (*_ADMIN_CONFIG, "invalid_manifest", "provider_exists"),
    "replace_external_provider": (*_ADMIN_CONFIG, "invalid_manifest"),
    "delete_external_provider": (*_ADMIN_CONFIG, "provider_in_use"),
    # Consumer purposes (#824): a name, template, schema or limit refusal is the 422
    # ``validation_error`` every route declares (``details.reason``).
    "list_purposes": ("cursor_invalid",),
    "get_purpose": ("version_not_found",),
    "replace_purpose": ("version_stale", "purpose_archived"),
    # A consumer purpose's call (#825): its gates, its output and its model.
    "call_purpose": (
        *_GATED,
        "version_not_found",
        "purpose_archived",
        "template_render_error",
        "output_policy_violation",
        "model_output_invalid",
        "erasure_pending",
    ),
    # #826: the story-bound call adds the story's prechecks and the erased-subject guard.
    "call_story_purpose": (
        *_GATED,
        "version_not_found",
        "purpose_archived",
        "template_render_error",
        "output_policy_violation",
        "model_output_invalid",
        "story_archived",
        "module_off",
        "erased_subject_referenced",
        "config_key_missing",
        # #827: ``store_as_memory``'s write (an inter-turn slot) and its text's refusals.
        "story_paused",
        "story_busy",
        "memory_text_empty",
        "memory_text_too_long",
    ),
    "bind_provider": ("binding_incomplete", "story_archived"),
    "list_media": ("ledger_unavailable",),
    # Gate tightening (#155): a promotion below the rule; an unknown shape's promote or delete.
    "promote_verify_gate": ("gate_not_promotable", "not_found"),
    "remove_verify_gate": ("not_found",),
    "respond": (
        *_GATED,
        *_TURN,
        "deadline_below_safety_minimum",  # #602: an explicit deadline below the timed minimum
        "provider_unbound",
        # #251: a provider an imported story names that this deployment has not registered.
        "provider_unregistered",
        "story_archived",
        "story_paused",
        "story_busy",
        "viewpoint_unresolved",
        # #608: a multi-primary override (``interaction_mode``, ``sequence_order``,
        # ``simultaneous_tie_break``) on a ``combined`` or Lite story (``multi.refuse_override``).
        "module_off",
        # #831: a request naming a benched character.
        "character_benched",
    ),
    "regenerate": (
        *_GATED,
        *_TURN,
        "provider_unbound",
        # #251: a provider an imported story names that this deployment has not registered.
        "provider_unregistered",
        "story_archived",
        "story_paused",
        "story_busy",
        "viewpoint_unresolved",
        "nothing_to_regenerate",
        # #885: a directed regeneration's session applied in the call (#712).
        "rewrite_apply_failed",
    ),
    # #598 (FR-RESP-14): a correction of the latest turn; a later turn, or a turn a correction
    # wrote, is refused.
    "correct": (
        *_GATED,
        *_TURN,
        "provider_unbound",
        # #251: a provider an imported story names that this deployment has not registered.
        "provider_unregistered",
        "story_archived",
        "story_paused",
        "story_busy",
        "viewpoint_unresolved",
        "nothing_to_regenerate",
        "not_latest_turn",
        "already_corrected",
    ),
    "ingest": (
        *_GATED,
        "story_archived",
        "story_paused",
        "story_busy",
        "client_event_conflict",
        "timeline_changed",
        "unsupported_event_kind",
        "erased_subject_referenced",
        # an ingested state_change (#186): the refusals a State set has
        "module_off",
        "state_constraint_violation",
        "state_readonly_external",
        "state_unpermitted",
        "state_derived",
        # an ingested outcome (#217): an effect the story does not know
        "effect_not_found",
    ),
    # #943: a place added and a character placed (inter-turn slot operations, no model call).
    "create_place": ("story_archived", "story_paused", "erased_subject_referenced"),
    "set_placement": (
        "story_archived",
        "story_paused",
        "module_off",
        "erased_subject_referenced",
    ),
    # The world clock (#193): a consumer's advance between turns, and its settings.
    "advance_clock": (
        "story_archived",
        "story_paused",
        "module_off",
        "clock_backward",
        "clock_unanchored",
        "clock_external",
        "erased_subject_referenced",
    ),
    # #209: an external clock names a provider the story is bound to.
    "update_clock": ("story_archived", "provider_unbound"),
    # Scheduled events (#196): the list for a viewpoint, and writes at inter-turn slots.
    "list_scheduled_events": ("viewpoint_unresolved",),
    "create_scheduled_event": (
        "story_archived",
        "story_paused",
        "module_off",
        "clock_unanchored",
        "erased_subject_referenced",
    ),
    "reschedule_scheduled_event": (
        "story_archived",
        "story_paused",
        "module_off",
        "clock_unanchored",
        "erased_subject_referenced",
    ),
    "cancel_scheduled_event": (
        "story_archived",
        "story_paused",
        "module_off",
        "erased_subject_referenced",
    ),
    # The State API (#186): reads for a viewpoint, and sets and declarations at inter-turn slots
    # (as a turn, they wait for or are refused by one in flight), and definition updates.
    "get_states": ("module_off", "viewpoint_unresolved"),
    "get_state": ("module_off", "viewpoint_unresolved"),
    "get_state_definition": ("module_off", "viewpoint_unresolved"),
    "set_state": (
        "story_archived",
        "story_paused",
        "story_busy",
        "module_off",
        "state_constraint_violation",
        "state_readonly_external",
        "state_unpermitted",
        "state_derived",
        "erased_subject_referenced",
    ),
    "define_state": (
        "story_archived",
        "story_paused",
        "story_busy",
        "module_off",
        "state_name_taken",
        "state_unpermitted",
        "erased_subject_referenced",
    ),
    "update_state_definition": (
        "story_archived",
        "module_off",
        "state_constraint_violation",
        "state_unpermitted",
    ),
    # Engine-proposed States (#192): an analysis request, the list, and the review (an approval
    # declares the State at an inter-turn slot, as define_state does).
    "analyze_state_proposals": ("story_archived", "story_paused", "module_off"),
    # Backfill (#228): a gap fill, its read and its cancel.
    "start_backfill": ("backfill_in_progress", "nothing_to_backfill", "story_archived"),
    "get_backfill": ("backfill_not_found",),
    # #247: manual pruning.
    "prune_story": (
        "story_archived",
        "story_paused",
        "prune_target_unknown",
        "prune_target_ineligible",
    ),
    # #230: a conflict's resolution.
    "resolve_backfill_conflict": (
        "backfill_not_found",
        "backfill_conflict_not_found",
        "backfill_not_awaiting_conflicts",
        "backfill_conflict_closed",
        "invalid_resolution",
    ),
    "cancel_backfill": ("backfill_not_found", "backfill_not_cancellable"),
    # Certifications (#233): runs need the eval harness; one run per fingerprint at a time.
    "request_certification_run_profile": (
        "certification_run_in_progress",
        "certification_unavailable",
        "profile_deleted",
    ),
    "request_certification_run_story": (
        "certification_run_in_progress",
        "certification_unavailable",
    ),
    "get_certification_run": ("certification_run_not_found",),
    "get_certification": ("certification_not_found",),
    "invalidate_certification": ("certification_not_found", "certification_not_valid"),
    "get_eval_run": ("eval_run_not_found",),
    "import_certification": ("invalid_certification_record", "certification_record_conflict"),
    # #270: an image checker's certification (ADR-182).
    "record_image_check_certification": (
        "invalid_evidence",
        "attestation_not_allowed",
        "eval_run_not_allowed",
    ),
    "invalidate_image_check_certification": ("certification_not_found",),
    "list_state_proposals": ("module_off",),
    "approve_state_proposal": (
        "story_archived",
        "story_paused",
        "story_busy",
        "module_off",
        "state_name_taken",
        "state_unpermitted",
        "erased_subject_referenced",
    ),
    "dismiss_state_proposal": ("story_archived", "story_paused", "module_off"),
    # The explicit reconciliation actions (#218, FR-EXT-22): settle-now (re-verified at that
    # moment) and a compensating effect through the outbox, each at an inter-turn slot.
    "settle_now": ("story_archived", "story_paused", "module_off", "settle_refused"),
    "compensate": (
        "story_archived",
        "story_paused",
        "module_off",
        "state_unpermitted",
        "provider_read_only",
        "erased_subject_referenced",
    ),
    # #661: the resolve-only action for a listed consumer-applied effect.
    "resolve_listing": ("story_archived", "story_paused", "module_off"),
    # A predicate proposal's decision (#131): an archived story's registry is read-only.
    "approve_predicate": ("story_archived",),
    "reject_predicate": ("story_archived",),
    "set_pinned_memories": (*_GATED, *_TEXT_EDIT, "pin_limit_exceeded"),
    "set_custom_instructions": (*_GATED, *_TEXT_EDIT),
    "truncate": ("story_archived", "story_paused", "story_busy", "turn_boundary_required"),
    "untruncate": ("story_archived", "story_paused", "story_busy", "nothing_to_undo"),
    "swap": ("story_archived", "story_paused", "story_busy", "unknown_chain"),
    "fork": ("story_paused", "unknown_chain", "database_unavailable", "turn_boundary_required"),
    "archive_story": ("story_paused", "story_busy"),
    "unarchive_story": ("story_paused", "story_busy"),
    # #885: a story being imported is not deleted (#250).
    "delete_story": ("story_busy", "story_importing"),
    # A story's characters (#114): one added to a running story is gated and refused on an
    # archived or busy story; a promotion's rating must be assignable, and the memories it
    # seeds into the companion must be ones the character holds or can know (#498); the
    # copied texts pass the resurrection guard.
    "add_story_character": (
        *_GATED,
        "story_archived",
        "story_paused",
        "story_busy",
        "media_retired",
        "erased_subject_referenced",
    ),
    "promote_character": ("rating_retired", "seed_memory_invalid", "erased_subject_referenced"),
    # #163: an author's weight change and modeling directive (control operations).
    "set_character_weight": ("story_archived", "story_paused", "story_busy", "character_benched"),
    # #176: a character's participation role (a story configuration write).
    "set_participation": ("story_archived", "character_benched"),
    # #831: a character benched and reactivated (inter-turn slot operations).
    "bench_character": ("story_archived", "story_paused", "story_busy", "already_benched"),
    "reactivate_character": ("story_archived", "story_paused", "story_busy", "not_benched"),
    # #832: a benched character's mode switched (an inter-turn slot operation).
    "set_bench_mode": ("story_archived", "story_paused", "story_busy", "not_benched"),
    "model_entity": (
        "story_archived",
        "story_paused",
        "story_busy",
        "erased_subject_referenced",
    ),
    # Its ``policies`` are refused while the story is paused (#118); its settings are not.
    "update_story_settings": (
        "cannot_relax",
        "viewpoint_unresolved",
        "story_archived",
        "story_paused",
    ),
    # A story's rating (#118): a tightening pauses the story, so a second change waits.
    "set_content_rating": ("story_archived", "story_paused", "rating_retired"),
    "rebuild_projections": ("story_busy",),
    "consolidate_story": ("module_off", "scope_mismatch"),
    # The mutation primitives and the low-level fact calls (#145).
    "quarantine_memory": (*_MUTATION, "module_off"),
    "unquarantine_memory": (*_MUTATION, "module_off"),
    # Author pins (#147): any profile; the ceilings refuse a pin past them.
    "pin_memory": (*_MUTATION, "pin_limit_exceeded"),
    "unpin_memory": _MUTATION,
    "sanitize_memory": (*_MUTATION, "module_off", "span_not_found", "guardrail_violation"),
    "commit_fact": (
        *_MUTATION,
        "module_off",
        "unknown_predicate",
        "viewpoint_cannot_assign_truth",
        "identity_merge_not_yet",
    ),
    "supersede_fact": (
        *_FACT_VERSION,
        "unknown_predicate",
        "key_mismatch",
        "viewpoint_cannot_assign_truth",
    ),
    "lock_fact": _FACT_VERSION,
    "unlock_fact": _FACT_VERSION,
    # Author beliefs (#160).
    "write_belief": (
        *_MUTATION,
        "module_off",
        "unknown_predicate",
        "holder_has_no_partition",
        "confidence_inconsistent",
        "nesting_too_deep",
    ),
    "list_facts": ("module_off", "omniscient_required", "viewpoint_unresolved"),
    "get_fact": ("module_off", "omniscient_required", "viewpoint_unresolved", "fact_not_found"),
    "list_memories": ("omniscient_required", "viewpoint_unresolved"),
    "inspect_ledger": ("module_off", "omniscient_required", "viewpoint_unresolved"),
    "inspect_beliefs": ("module_off", "omniscient_required", "viewpoint_unresolved"),
    "inspect_divergences": ("module_off", "omniscient_required", "viewpoint_unresolved"),
    "inspect_exposures": ("module_off", "omniscient_required", "viewpoint_unresolved"),
    "inspect_external_facts": ("omniscient_required", "viewpoint_unresolved"),
    "history": (
        "omniscient_required",
        "viewpoint_unresolved",
        "unknown_chain",
        # #222: the as-recorded view's
        "invalid_view",
        "checkpoint_not_found",
        "checkpoint_incomplete",
    ),
    "retrieve": ("omniscient_required", "viewpoint_unresolved"),
    "get_story": ("viewpoint_unresolved",),
    # The structured state reads (#137): no viewpoint resolves (#536).
    "scene": ("viewpoint_unresolved",),
    "entity_profile": ("viewpoint_unresolved",),
    # #679: a story's outbox rows, an omniscient read.
    "list_outbox": ("omniscient_required", "viewpoint_unresolved", "erasure_pending"),
    # #223-#225: the history side-channel, omniscient calls.
    "open_rewrite": (
        "omniscient_required",
        "viewpoint_unresolved",
        "story_paused",
        "rewrite_session_limit",
        "guardrail_violation",
        "budget_below_safety_minimum",
        "module_off",
        "rewrite_unparseable",
        "rewrite_noop",
        "line_not_editable",
        "beat_required",
        "record_inactive",
        "rewrite_reach_failed",
        "erased_subject_referenced",
        "model_unavailable",
        "turn_deadline_exceeded",
        "rewrite_apply_failed",
        "external_value_not_overridable",
    ),
    "list_rewrites": ("omniscient_required", "viewpoint_unresolved"),
    "get_rewrite": ("omniscient_required", "viewpoint_unresolved", "rewrite_session_not_found"),
    "answer_rewrite": (
        "omniscient_required",
        "viewpoint_unresolved",
        "rewrite_session_not_found",
        "rewrite_session_closed",
        "invalid_answer",
        "guardrail_violation",
        "budget_below_safety_minimum",
        "erased_subject_referenced",
        "model_unavailable",
        "turn_deadline_exceeded",
        "rewrite_apply_failed",
        "rewrite_question_superseded",
    ),
    "cancel_rewrite": (
        "omniscient_required",
        "viewpoint_unresolved",
        "rewrite_session_not_found",
        "rewrite_session_closed",
        "rewrite_apply_in_progress",
    ),
    "apply_rewrite": (
        "omniscient_required",
        "viewpoint_unresolved",
        "rewrite_session_not_found",
        "rewrite_session_closed",
        "rewrite_apply_in_progress",
        "story_paused",
        "rewrite_stale",
        "rewrite_questions_pending",
        "base_revision_required",
        "record_in_flight",
        "module_off",
        "invalid_amendment_part",
        "rewrite_apply_failed",
        "model_unavailable",
        "turn_deadline_exceeded",
        "erased_subject_referenced",
        # #885: a held directed regeneration replayed at the apply (#712) is refused on an
        # archived story and passes the input gate again.
        "story_archived",
        "guardrail_violation",
    ),
    "apply_directive": (
        "omniscient_required",
        "viewpoint_unresolved",
        "story_paused",
        "guardrail_violation",
        "budget_below_safety_minimum",
        "module_off",
        "directive_unparseable",
        "directive_no_changes",
        "directive_split_required",
        "directive_ambiguous",
        "steer_budget_exceeded",
        "steer_too_long",
        "author_fact_limit",
        "erased_subject_referenced",
        "model_unavailable",
        "turn_deadline_exceeded",
        "state_constraint_violation",
        "state_unpermitted",
        "state_derived",
        "clock_backward",
        "clock_unanchored",
        "clock_external",
        "story_busy",
        "rewrite_session_limit",
        "rewrite_unparseable",
        "rewrite_noop",
        "external_value_not_overridable",
    ),
    "merge_entities": (
        "omniscient_required",
        "viewpoint_unresolved",
        "story_paused",
        "rewrite_session_limit",
        "merge_invalid",
        "module_off",
        "rewrite_apply_failed",
    ),
    "undo_amendment": (
        "omniscient_required",
        "viewpoint_unresolved",
        "amendment_not_found",
        "amendment_already_reverted",
        "use_redo",
        "story_paused",
        "rewrite_session_limit",
        "revision_conflict",
        "module_off",
        "erased_subject_referenced",
        "rewrite_stale",
    ),
    "redo_amendment": (
        "omniscient_required",
        "viewpoint_unresolved",
        "amendment_not_found",
        "amendment_not_reverted",
        "amendment_already_redone",
        "story_paused",
        "rewrite_session_limit",
        "revision_conflict",
        "module_off",
        "erased_subject_referenced",
        "rewrite_stale",
    ),
    "list_amendments": ("omniscient_required", "viewpoint_unresolved"),
    "get_amendment": ("omniscient_required", "viewpoint_unresolved", "amendment_not_found"),
    # #681: a story's operations, listed (a read of the story, gated like every other).
    "list_operations": ("erasure_pending",),
    "get_operation": (
        "idempotency_conflict",
        "viewpoint_unresolved",
        "erasure_pending",
        "ledger_unavailable",
        "too_many_waiters",
    ),
    # #1115: a turn's delivery stream (server-sent events).
    "stream_operation": (
        "viewpoint_unresolved",
        "erasure_pending",
        "ledger_unavailable",
        "too_many_waiters",
    ),
    "create_content_rating": (*_ADMIN_CONFIG, "inheritance_cycle", "rating_retired"),
    "update_content_rating": (*_ADMIN_CONFIG, "inheritance_cycle", "rating_retired"),
    "retire_content_rating": _ADMIN_CONFIG,
    "update_deployment_settings": (
        *_ADMIN_CONFIG,
        "rating_retired",
        "profile_deleted",
        "invalid_profile",
        "listing_status_in_use",
        "feedback_tag_in_use",
        "invalid_time_zone",
        "invalid_setting",
    ),
    "policies_create": (*_ADMIN_CONFIG, "cannot_relax"),
    # A policy of a blocked story (#363), or one whose text a pending catalog-scope erasure
    # reaches (#429), is refused by id and left out of the list until it is reapplied; so is a
    # deployment configuration change, the ledger compared first.
    "policies_list": ("ledger_unavailable",),
    "policies_get": ("erasure_pending", "ledger_unavailable"),
    "policies_update": (*_ADMIN_CONFIG, "cannot_relax", "erasure_pending", "ledger_unavailable"),
    "policies_retire": (*_ADMIN_CONFIG, "erasure_pending", "ledger_unavailable"),
    "config_changes_deployment": ("ledger_unavailable",),
    "replace_model_config": (*_ADMIN_CONFIG, "config_key_missing", "embedding_unreachable"),
    "remove_model_override": _ADMIN_CONFIG,
    "set_model_api_key": (*_ADMIN_CONFIG, "config_key_missing"),
    "remove_model_api_key": _ADMIN_CONFIG,
    # A character's create or save checks what it adds: an assignable rating, live images and
    # reference images (#114, #115); a publish holds the rating while it records its version.
    "create_character_draft": ("draft_too_large", "rating_retired", "media_retired"),
    "save_character_draft": (
        "draft_stale",
        "draft_too_large",
        "entry_archived",
        "rating_retired",
        "media_retired",
        "candidate_not_found",
        "candidate_stale",
    ),
    # A character's publish makes its companion's version too (#116): each refusal may be the
    # companion's (``details.entity``).
    "publish_character": ("draft_stale", "entry_archived", "publish_invalid", "rating_retired"),
    # The image prompt builder (#259): the entry, its version and its draft; the prompt the model
    # writes and #257's prompt check on it.
    "build_image_prompt": (
        "not_found",
        "not_published",
        "draft_stale",
        # #263: a story target's.
        "position_invalid",
        "viewpoint_invalid",
        "camera_pov_invalid",
        "camera_pov_not_present",
        "viewpoint_perceived_nothing",
        "viewpoint_protected_content",
        "guardrail_violation",
        "image_prompt_unavailable",
        "model_unavailable",
        "erasure_pending",
        "ledger_unavailable",
    ),
    "draft_base_appearance_prompt": (
        "not_found",
        "draft_stale",
        "image_prompt_unavailable",
        "erasure_pending",
    ),
    "get_character": ("not_published",),
    # Catalog image candidates (#260): a request is refused before any job when no adapter or
    # checker is configured, the entry is archived, the prompt cannot be built or violates a
    # policy; a candidate's reads are 404 alike for every candidate that is not live.
    **{
        f"request_catalog_images_{kind}": (
            "not_found",
            "entry_archived",
            "not_configured",
            "image_check_unconfigured",
            "image_limit_reached",
            "images_disabled",
            "guardrail_violation",
            "image_prompt_unavailable",
            "model_unavailable",
            "erasure_pending",
            # #885: a draft saved between the request's two reads of it.
            "draft_stale",
        )
        for kind in ("character", "scenario")
    },
    # A subject's images (#830; FR-IMG-14): refused before any job like a catalog request,
    # with no entry to look up.
    "request_subject_images": (
        "not_configured",
        "image_check_unconfigured",
        "image_limit_reached",
        "images_disabled",
        "guardrail_violation",
        "image_prompt_unavailable",
        "model_unavailable",
        "erasure_pending",
    ),
    **{
        f"list_image_candidates_{kind}": ("not_found", "erasure_pending")
        for kind in ("character", "scenario")
    },
    **{
        f"get_image_candidate_content_{kind}": (
            "not_found",
            "range_not_satisfiable",
            "media_store_unavailable",
            "erasure_pending",
        )
        for kind in ("character", "scenario")
    },
    **{
        f"get_image_candidate_url_{kind}": (
            "not_found",
            "config_missing",
            "config_key_missing",
            "media_store_unavailable",
            "erasure_pending",
        )
        for kind in ("character", "scenario")
    },
    **{
        f"discard_image_candidate_{kind}": ("erasure_pending",)
        for kind in ("character", "scenario")
    },
    # Image usage and cost (#269): a range the reports refuse.
    "get_image_usage": ("invalid_range",),
    "get_story_image_usage": ("invalid_range",),
    **{
        f"get_entry_image_usage_{kind}": ("not_found", "erasure_pending", "invalid_range")
        for kind in ("character", "scenario")
    },
    "create_scenario_draft": _SCENARIO_SAVE,
    # A companion scenario (#116): its slots are fixed, and it is archived, unarchived and
    # deleted only with its character.
    "save_scenario_draft": (
        "draft_stale",
        "entry_archived",
        *_SCENARIO_SAVE,
        "companion_slots_fixed",
        "candidate_not_found",
        "candidate_stale",
    ),
    "publish_scenario": ("draft_stale", "entry_archived", "publish_invalid", "rating_retired"),
    "archive_scenario": ("companion_follows_character",),
    "unarchive_scenario": ("companion_follows_character",),
    "delete_scenario": ("companion_follows_character",),
    # The dry run (#111): a draft revision the draft has moved on from.
    "validate_scenario": ("draft_stale",),
    "get_scenario": ("not_published",),
    # Listing status and listings (#110): a value outside the deployment's set, a companion's
    # status (it follows its character's), a cursor given for other filters.
    "set_listing_status_character": ("invalid_listing_status",),
    "set_listing_status_scenario": ("invalid_listing_status", "companion_follows_character"),
    # A list leaves out what a pending catalog-scope erasure reaches (#346), the ledger compared
    # first.
    "search_catalog_character": ("invalid_listing_status", "cursor_invalid", "ledger_unavailable"),
    "search_catalog_scenario": ("invalid_listing_status", "cursor_invalid", "ledger_unavailable"),
    "upload_media": (
        *_UPLOADED,
        "use_multipart",
    ),
    # #261 (FR-IMG-5): a story image's checks, then #258's upload path, in one operation.
    "upload_story_image": (
        "position_invalid",
        "viewpoint_invalid",
        "camera_pov_invalid",
        "camera_pov_not_present",
        # #266: a declared subject that is no character of the story.
        "subject_invalid",
        *_UPLOADED,
        "use_multipart",
        "story_archived",
        "story_paused",
        # #263: the JSON body's generation request.
        "not_configured",
        "image_check_unconfigured",
        "subjects_not_allowed",
        "viewpoint_perceived_nothing",
        "viewpoint_protected_content",
        "guardrail_violation",
        "image_limit_reached",
        "images_disabled",
        "image_prompt_unavailable",
        "model_unavailable",
    ),
    "get_story_image": ("viewpoint_unresolved", "omniscient_required"),
    "delete_story_image": ("story_archived", "story_paused", "erased_subject_referenced"),
    "get_media_content": (
        "url_expired",
        "signature_invalid",
        "range_not_satisfiable",
        "media_store_unavailable",
    ),
    "get_media_url": ("config_missing", "config_key_missing", "media_store_unavailable"),
    "open_upload": (
        "subjects_required",
        "media_type_not_allowed",
        "media_too_large",
        "rating_retired",
        "media_retired",
        "poster_invalid",
        "poster_required",
        "media_store_unavailable",
    ),
    "put_upload_part": (
        "length_required",
        "part_invalid",
        "checksum_mismatch",
        "upload_closed",
        "media_store_unavailable",
    ),
    "complete_upload": (
        *_UPLOADED,
        "upload_incomplete",
        "upload_closed",
        "checksum_mismatch",
    ),
    # Personas (#114): a name the owner already uses (a transfer too), a list's cursor.
    "create_persona": ("persona_name_taken",),
    "update_persona": ("persona_name_taken",),
    "list_personas": ("cursor_invalid", "ledger_unavailable"),
    "transfer_owner_persona": ("persona_name_taken",),
    # Engine profiles (#106): settings that cannot run, a deleted profile, the default.
    "create_profile": ("invalid_profile",),
    "update_profile": ("invalid_profile", "profile_deleted"),
    "validate_profile": ("invalid_profile",),
    "delete_profile": _ADMIN_CONFIG,
    # A story's configuration (#109): a preview refuses what the change itself would; the
    # assignment and the overrides (#113) are story configuration writes.
    "impact_preview": ("invalid_profile", "profile_deleted"),
    "assign_engine_profile": (
        "invalid_profile",
        "profile_deleted",
        "story_archived",
        "backfill_in_progress",
    ),
    "set_profile_overrides": ("invalid_profile", "story_archived", "backfill_in_progress"),
    # Principal lookup and offboarding (#117): a page's cursor another page gave; a request
    # that cannot run, or a principal already being offboarded.
    "lookup_principal": ("cursor_invalid", "ledger_unavailable"),
    # Erasure (#124): a story character scoped to the catalog; no config key for the ledger.
    "erase": (
        "invalid_erasure_scope",
        "unknown_erasure_candidate",
        "not_found",
        "revision_conflict",
        "config_key_missing",
        "ledger_unavailable",
        # A blocked story (#383), or a catalog-scope request while one is pending (#346).
        "erasure_pending",
    ),
    # The reconciler (#125): a ledger file that cannot be read or disagrees with the database.
    "reconcile_erasure": ("ledger_unavailable",),
    "offboard_principal": (
        "principal_reserved",
        "transfer_target_required",
        "transfer_target_invalid",
        "offboarding_in_progress",
    ),
    # Message feedback (#112): a tag outside the deployment's set; the read of one's own rating
    # needs the principal.
    "rate_message": ("unknown_feedback_tag",),
    "get_feedback": ("principal_required",),
    # Feedback reports and export (#126): a cursor another listing gave; the export while it is
    # off; a file since deleted (404, documented by the path rule).
    # ``story_id`` is a query parameter there: an unknown story is 404, a blocked one 503.
    "feedback_aggregates": ("not_found", "erasure_pending"),
    "feedback_review_guardrail": (
        "cursor_invalid",
        "not_found",
        "erasure_pending",
        "ledger_unavailable",
    ),
    "feedback_review_memory": (
        "cursor_invalid",
        "not_found",
        "erasure_pending",
        "ledger_unavailable",
    ),
    "export_feedback": ("feedback_export_disabled", "media_store_unavailable"),
    "list_feedback_exports": ("cursor_invalid",),
    "get_feedback_export_content": ("media_store_unavailable", "ledger_unavailable"),
    "delete_feedback_export": ("media_store_unavailable",),
    # Story bundles (#249, #250; #786): an export's archive before it is written or once it
    # expired, or an unknown job; an import's upload past ``bundle_max_uncompressed_bytes`` and
    # the up-front refusals of its archive.
    "open_export_bundle": ("export_not_ready", "export_expired", "job_not_found"),
    "import_status": ("job_not_found",),
    "import_story": (
        "bundle_too_large",
        "corrupt_bundle",
        "unsupported_format_version",
        "rating_required",
    ),
    # #885: the erasure ledger compared on the first call after a start that could not compare
    # it (an unreachable database), before a list or a catalog check reads past it (#348).
    "list_stories": ("ledger_unavailable",),
    # #885: an unknown image job; a long poll past this process's waiter limit.
    "get_image_job": ("image_job_not_found", "too_many_waiters"),
    "cancel_image_job": ("image_job_not_found",),
    # A companion scenario's owner and relations follow its character (#104, #116).
    **{
        operation_id: ("companion_follows_character",)
        for entity_type, owned in REGISTRY.items()
        if owned.follows is not None
        for operation_id in ownership_operation_ids(entity_type)[:3]
    },
}
"""Error codes beyond the ones every operation of its kind can answer (``_rule_errors``)."""

QUEUEING_OPERATIONS = frozenset({"respond", "ingest"})
"""Operations a ``queue`` story answers with 202 ``QueuedTurn`` (and ``Prefer: respond-async``)."""

VIEWPOINT_OPERATIONS = frozenset(
    {
        "respond",
        "regenerate",
        "correct",
        "history",
        "get_story",
        "get_operation",
        "stream_operation",
        # #682: the State and scheduled-event reads take it too (FR-STATE-9, FR-CLOCK-9).
        "get_states",
        "get_state",
        "get_state_definition",
        "list_scheduled_events",
    }
)
"""Operations that read the output viewpoint from ``?viewpoint=`` (FR-RESP-12)."""

PRINCIPAL_READS = frozenset({"get_feedback"})
"""Reads that answer the requesting principal's own record, so ``X-Epistrel-Principal`` is
required on them too: a principal's rating of a message (FR-FB-1, FR-AUTH-4; #112)."""

CREATING_OPERATIONS = frozenset({"create_story", "fork"})
"""Operations that answer 201 with ``Location: /stories/{id}``."""

MEDIA_CREATING_OPERATIONS = frozenset({"complete_upload"})
"""Operations that answer 201 with ``Location: /media/{id}`` (#107)."""

CATALOG_CREATING_OPERATIONS = frozenset({"promote_character"})
"""Operations that answer 201 with ``Location: /catalog/characters/{id}`` (#114)."""

OFFBOARDING_OPERATIONS = frozenset({"offboard_principal"})
"""Operations that answer 202 with ``Location: /admin/offboarding/{job_id}`` (#117)."""

DOCUMENTED_BODIES: dict[str, str | tuple[str, ...]] = {
    "update_story_settings": "StorySettingsPatch",
    "create_story": ("StorySpec", "StoryFromScenario"),
    # #233: the Engine validates a record itself (422 invalid_certification_record).
    "import_certification": "CertificationRecord",
}
"""Operations whose handler takes a raw JSON object (validated by the Engine or the handler) and
the component that documents it, or the components it is one of (``anyOf``: ``POST /stories``
takes a blank story or one from a scenario, #119)."""

JSON_ALTERNATIVES = {"upload_story_image": "StoryImageRequest"}
"""Multipart operations that also take a JSON body (#263's story image generation request)."""
MULTIPART_BODIES = {
    "upload_media": "MediaUpload",
    "import_story": "ImportMetadata",
    "upload_story_image": "StoryImageUpload",
}
"""Operations whose handler reads a ``multipart/form-data`` body itself (#105): a ``metadata``
part (the component named here, as JSON) followed by a binary ``file`` part and, for a video,
an optional binary ``poster_file`` part (#107). ``import_story``'s ``file`` is the bundle
archive (#250) and it takes no poster."""

RAW_BODIES = frozenset({"put_upload_part"})
"""Operations whose handler streams a raw ``application/octet-stream`` body itself (#107)."""


def _multipart_body(component: str, *, poster: bool) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "metadata": {"$ref": REF.format(model=component)},
        "file": {
            "type": "string",
            "format": "binary",
            "description": "The bytes, as the part's own `Content-Type` "
            "declares them (or `application/octet-stream`).",
        },
    }
    if poster:
        properties[POSTER_FILE_FIELD] = {
            "type": "string",
            "format": "binary",
            "description": "A video only, after `file`: its poster image "
            "(stored with the video's rating, owner and subjects), instead of "
            "`poster` or a frame ffmpeg extracts.",
        }
    return {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["metadata", "file"],
                    "properties": properties,
                    "additionalProperties": False,
                },
                "encoding": {"metadata": {"contentType": "application/json"}},
            }
        },
    }


ERASURE_UNGATED_ROUTES = frozenset({("DELETE", "/stories/{story_id}")})
"""Story routes a story blocked by the erasure reconciler still answers (#125)."""

CATALOG_PATH_PARAMETERS = (
    "{character_id}",
    "{scenario_id}",
    "{persona_id}",
    "{media_id}",
    "{upload_id}",
)
"""Path parameters naming a catalog entry, persona, media asset or upload session: a route
with one (and no story) is refused while a pending catalog-scope erasure reaches the entry
(#346, ADR-157)."""


def _rule_errors(method: str, path: str, *, mutating: bool) -> list[str]:
    codes = ["unauthenticated", "validation_error", "database_unavailable"]
    if "{" in path:
        codes.append("not_found")
    if STORY_PATH_PARAMETER in path and (method, path) not in ERASURE_UNGATED_ROUTES:
        # A story the erasure reconciler blocked is refused until its erasures are reapplied
        # (#125); ``ledger_unavailable`` when the ledger cannot be compared on the first call.
        # #250: a story being imported is refused until its import ends.
        codes += ["erasure_pending", "ledger_unavailable", "story_importing"]
    elif any(parameter in path for parameter in CATALOG_PATH_PARAMETERS):
        # An entry a pending catalog-scope erasure reaches is refused until it is reapplied
        # (#346); ``ledger_unavailable`` as for a story.
        codes += ["erasure_pending", "ledger_unavailable"]
    if method in MUTATING_METHODS:
        codes.append("principal_required")
    if mutating:
        # #885: a replay passes the erasure gate of the story or record its stored result names
        # (#369, #346), comparing the ledger first when start-up could not.
        codes += ["idempotency_conflict", "original_in_flight_timeout", "ledger_unavailable"]
        if STORY_PATH_PARAMETER in path:
            # A commit that times out on the story lock (#472).
            codes += ["revision_conflict", "story_busy"]
    return codes


def _error_responses(codes: Iterable[str]) -> dict[str, Any]:
    by_status: dict[int, list[str]] = {}
    for code in codes:
        listed = by_status.setdefault(ERROR_STATUS[code], [])
        if code not in listed:
            listed.append(code)
    responses: dict[str, Any] = {}
    for status in sorted(by_status):
        names = ", ".join(f"`{code}`" for code in sorted(by_status[status]))
        response: dict[str, Any] = {
            "description": f"{STATUS_TEXT[status]}: {names}.",
            "content": {"application/json": {"schema": {"$ref": REF.format(model="Error")}}},
        }
        if status in (423, 503):
            response["headers"] = {"Retry-After": _header("Seconds to wait before retrying.")}
        if status == 401:
            response["headers"] = {"WWW-Authenticate": _header("`Bearer`.")}
        if status == 416:
            response["headers"] = {"Content-Range": _header("`bytes */<size>`.")}
        responses[str(status)] = response
    return responses


# -- parameters and headers ----------------------------------------------------------------------


def _header(description: str, *, schema: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return {"description": description, "schema": dict(schema or {"type": "string"})}


def _parameter(
    name: str, location: str, description: str, *, required: bool = False, **schema: Any
) -> dict[str, Any]:
    return {
        "name": name,
        "in": location,
        "required": required,
        "description": description,
        "schema": {"type": "string", **schema},
    }


def _parameters(
    operation_id: str, method: str, path: str, *, mutating: bool
) -> list[dict[str, Any]]:
    added: list[dict[str, Any]] = []
    if method in MUTATING_METHODS:
        added.append(
            _parameter(
                PRINCIPAL_HEADER,
                "header",
                "The opaque requesting principal (FR-AUTH-4): required on every mutation (400 "
                "`principal_required` when missing, blank, longer than 256 characters, holding a "
                "control character, or the reserved `system`), recorded for attribution and "
                "never interpreted. Surrounding spaces and tabs are trimmed.",
                required=True,
                pattern=PRINCIPAL_PATTERN,
            )
        )
    elif operation_id in PRINCIPAL_READS:
        added.append(
            _parameter(
                PRINCIPAL_HEADER,
                "header",
                "The opaque requesting principal (FR-AUTH-4), whose own record this read "
                "answers: required (400 `principal_required` when missing, blank, longer than "
                "256 characters, holding a control character, or the reserved `system`). "
                "Surrounding spaces and tabs are trimmed.",
                required=True,
                pattern=PRINCIPAL_PATTERN,
            )
        )
    if mutating:
        added.append(
            _parameter(
                IDEMPOTENCY_HEADER,
                "header",
                "Makes the call idempotent (FR-CONC-6): a retry with the same key and request "
                "returns the stored response; generated when absent and echoed either way.",
                pattern=f"^{KEY_PATTERN.pattern}$",
            )
        )
        if STORY_PATH_PARAMETER in path:
            added.append(
                _parameter(
                    EXPECTED_REVISION_HEADER,
                    "header",
                    "The story revision the call expects; a stale one is 409 "
                    "`revision_conflict` with nothing written (FR-RESP-6).",
                    pattern=r"^\s*[+-]?[0-9]+\s*$",
                )
            )
    if operation_id in QUEUEING_OPERATIONS:
        added.append(
            _parameter(
                PREFER_HEADER,
                "header",
                f"`{RESPOND_ASYNC}`: answer a queued turn with 202 at once instead of waiting.",
                enum=[RESPOND_ASYNC],
            )
        )
    if operation_id in VIEWPOINT_OPERATIONS:
        added.append(
            _parameter(
                "viewpoint",
                "query",
                "The output viewpoint: `character:<id>` of the cast or `omniscient` (FR-RESP-12).",
                examples=["omniscient"],
            )
        )
    return added


def _success_headers(
    operation_id: str, method: str, status: str, *, mutating: bool
) -> dict[str, Any]:
    headers: dict[str, Any] = {}
    if mutating:
        headers[IDEMPOTENCY_HEADER] = _header("The request's key, echoed (generated if absent).")
        headers[IDEMPOTENT_REPLAY_HEADER] = _header(
            "`true` when this is a stored response replayed for a retry.", schema={"enum": ["true"]}
        )
    if status == "201" and operation_id in CREATING_OPERATIONS:
        headers["Location"] = _header("`/stories/{id}` of the new story.")
    if status == "201" and operation_id in MEDIA_CREATING_OPERATIONS:
        headers["Location"] = _header("`/media/{id}` of the new asset.")
    if status == "201" and operation_id in CATALOG_CREATING_OPERATIONS:
        headers["Location"] = _header("`/catalog/characters/{id}` of the new draft entry.")
    if status == "202" and operation_id in OFFBOARDING_OPERATIONS:
        headers["Location"] = _header("`/admin/offboarding/{job_id}` of the offboarding.")
    if status == "202" and operation_id in QUEUEING_OPERATIONS:
        headers["Location"] = _header("`/operations/{id}` of the queued turn.")
    return headers


# -- the document --------------------------------------------------------------------------------


def _extra_components() -> dict[str, Any]:
    _, schema = models_json_schema(
        [
            (Error, "serialization"),
            (QueuedTurn, "serialization"),
            (StorySettingsPatch, "validation"),
            (StorySpec, "validation"),
            (StoryFromScenario, "validation"),
            (MediaUpload, "validation"),
            (StoryImageUpload, "validation"),
            (StoryImageRequest, "validation"),
            (ImportMetadata, "validation"),
            (CertificationRecord, "validation"),
            (TurnSettledEvent, "serialization"),
            (TurnIncompleteEvent, "serialization"),
        ],
        ref_template=REF,
    )
    components: dict[str, Any] = schema.get("$defs", {})
    from epistrel.core.bundles.format import bundle_schemas

    # #704 (FR-STORE-7): the story bundle's line schemas.
    components.update(bundle_schemas())
    return components


def protected_operations(app: FastAPI) -> Iterable[tuple[str, str, APIRoute]]:
    """``(method, path, route)`` for every served route that is not exempt (invariant 4)."""
    for context in iter_route_contexts(app.routes):
        route = context.original_route
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(context.methods or ()):
            if (method, context.path or "") not in EXEMPT_ROUTES:
                yield method, context.path or "", route


def build(app: FastAPI) -> dict[str, Any]:
    """The app's OpenAPI document (see the module docstring)."""
    schema = get_openapi(
        title=TITLE,
        version=SCHEMA_VERSION,
        openapi_version=OPENAPI_VERSION,
        description=app.description,
        routes=app.routes,
        tags=TAGS,
    )
    components = schema.setdefault("components", {}).setdefault("schemas", {})
    for name in ("HTTPValidationError", "ValidationError"):
        components.pop(name, None)
    components.update(_extra_components())
    for path, item in schema.get("paths", {}).items():
        for method_lower, operation in item.items():
            _finish_operation(operation, method_lower.upper(), path)
    return schema


def _finish_operation(operation: dict[str, Any], method: str, path: str) -> None:
    operation_id = str(operation.get("operationId", ""))
    if operation_id in ROUTE_TAGS:
        operation["tags"] = [ROUTE_TAGS[operation_id]]
    if operation_id in DOCUMENTED_BODIES:
        documented = DOCUMENTED_BODIES[operation_id]
        body_schema: dict[str, Any] = (
            {"$ref": REF.format(model=documented)}
            if isinstance(documented, str)
            else {"anyOf": [{"$ref": REF.format(model=name)} for name in documented]}
        )
        operation["requestBody"] = {
            "required": True,
            "content": {"application/json": {"schema": body_schema}},
        }
    if operation_id in MULTIPART_BODIES:
        operation["requestBody"] = _multipart_body(
            MULTIPART_BODIES[operation_id], poster=operation_id == "upload_media"
        )
    if operation_id in JSON_ALTERNATIVES:
        # #263: one operation, two bodies: the JSON generation request beside #261's upload.
        operation["requestBody"]["content"]["application/json"] = {
            "schema": {"$ref": REF.format(model=JSON_ALTERNATIVES[operation_id])}
        }
    if operation_id in RAW_BODIES:
        operation["requestBody"] = {
            "required": True,
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
        }
    if (method, path) in SIGNED_ROUTES:
        # The credential, or nothing but a valid signed URL's ``exp`` and ``sig`` (#107).
        operation["security"] = [*operation.get("security", []), {}]
    responses: dict[str, Any] = operation.setdefault("responses", {})
    exempt = (method, path) in EXEMPT_ROUTES or (
        method == "HEAD" and ("GET", path) in EXEMPT_ROUTES
    )
    responses.pop("422", None)
    if exempt:
        return
    # A route flagged ``mutating=False`` (``deps.route_flags``) keeps the principal rule of its
    # method but takes no key and checks no revision.
    mutating = method in MUTATING_METHODS and operation.get(MUTATING_EXTRA, True) is not False
    for status, response in responses.items():
        if status.startswith("2"):
            headers = _success_headers(operation_id, method, status, mutating=mutating)
            if headers:
                response.setdefault("headers", {}).update(headers)
    if operation_id in QUEUEING_OPERATIONS:
        responses["202"] = {
            "description": "The turn is queued behind the running one (FR-CONC-5).",
            "headers": _success_headers(operation_id, method, "202", mutating=mutating),
            "content": {"application/json": {"schema": {"$ref": REF.format(model="QueuedTurn")}}},
        }
    codes = [
        *_rule_errors(method, path, mutating=mutating),
        *OPERATION_ERRORS.get(operation_id, ()),
    ]
    responses.update(_error_responses(codes))
    present = {(p["name"], p["in"]) for p in operation.get("parameters", [])}
    for parameter in _parameters(operation_id, method, path, mutating=mutating):
        if (parameter["name"], parameter["in"]) not in present:
            operation.setdefault("parameters", []).append(parameter)


def dumps(schema: Mapping[str, Any]) -> str:
    """The committed form: keys sorted, two-space indent, a final newline."""
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def install(app: FastAPI) -> None:
    """Serve ``build(app)`` at ``/openapi.json`` (built once, on first request)."""
    cached: dict[str, Any] = {}

    def openapi() -> dict[str, Any]:
        if not cached:
            cached.update(build(app))
        return cached

    app.openapi = openapi  # type: ignore[method-assign]


__all__ = [
    "MULTIPART_BODIES",
    "OPERATION_ERRORS",
    "SCHEMA_VERSION",
    "TAG_NAMES",
    "Error",
    "QueuedTurn",
    "build",
    "dumps",
    "install",
    "protected_operations",
]
