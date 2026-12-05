"""The DETERMINISM comparator (NFR-DETERM-1; #75).

With the stub adapter, the same inputs must produce byte-identical Engine Core state. Two runs
of a script on two fresh databases differ only in what is generated per run: ids (ULIDs carry
the clock and random bits) and timestamps. ``state`` reads a database's Engine Core state in a
stable order and maps those away. ``differences`` lists every place where two such states (or
two runs' response bodies) still differ.

**What is compared.** Every table with a ``story_id`` column, plus ``stories``,
``deployment_state`` and the story-scoped ``config_changes``, except the operational tables
(``OPERATIONAL_TABLES``: work in progress and request bookkeeping, not story state). Each table
is read in ``ORDER``, an order built from natural keys (a story's creation order, then ``seq``,
turn, ordinal and the like), never from an id. ``state`` refuses a story table ``ORDER`` does
not know, so a new table is compared from the day it exists.

**What is mapped away.** Every ULID becomes ``«n»``, numbered in the order first met, alone or
inside a string such as ``character:<id>`` (the ``ID_PATTERN`` sweep covers ids nested in
``jsonb``). Every timestamp becomes ``«ts»``, whether a ``timestamptz`` column or an ISO string
in ``jsonb`` (``valid_time == tx_time`` in M2 maps the same way). Hashes are excluded: columns
and keys named ``*_hash`` are dropped, and a whole SHA-256 hex digest anywhere (the hashes an
operation's ``read_set`` records, #47) becomes ``«hash»``, because each digests content that
holds ids. Every key in ``VOLATILE_KEYS`` (durations, the worker and attempt of a job) is
dropped at any depth. Anything else that differs is a difference.
"""

from __future__ import annotations

import datetime as dt
import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.core.ids import CROCKFORD, ULID_LENGTH
from epistrel.core.memory.story_partitions import not_a_partition

OPERATIONAL_TABLES = frozenset(
    {
        "jobs",
        "image_jobs",
        "image_reservations",
        "image_costs",
        "timers",
        "recurring_tasks",
        "worker_heartbeats",
        "turn_queue",
        "idempotency_keys",
        "rating_check_jobs",
        "guardrail_check_results",
    }
)
"""Excluded: background work (image jobs and their attempts' reservation records too, #256,
#262: their attempt tokens are random, and their cost rows, #269), timers,
heartbeats, the turn queue and idempotency bookkeeping,
and a rating change's check and its verdict cache (#118)."""

VOLATILE_KEYS = frozenset(
    {
        "elapsed_ms",
        "latency_ms",
        "latency_ms_by_stage",
        "queued_ms",
        "first_call_offset_ms",
        "time_to_first_delivery_ms",
        "context_ms",
        "worker_id",
        "attempt",
    }
)
"""Keys dropped wherever they appear (columns, ``jsonb`` and response bodies): wall-clock
durations (a turn's queue wait and first-call delay too, #76; #170's context assembly time;
#1115's time to first delivery)
and which worker or attempt ran a job."""

ID_PATTERN = re.compile(rf"(?<![{CROCKFORD}])[{CROCKFORD}]{{{ULID_LENGTH}}}(?![{CROCKFORD}])")
TIMESTAMP_PATTERN = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?"
)
HASH_PATTERN = re.compile(r"^[0-9a-f]{64}$")
"""A whole SHA-256 hex digest (a hash of content that holds ids)."""
ID_MARK = "«{n}»"
TIMESTAMP_MARK = "«ts»"
HASH_MARK = "«hash»"

_STORY_RANK = "(SELECT s.created_at FROM stories s WHERE s.id = t.story_id)"
_CAST_RANK = "(SELECT c.ordinal FROM characters c WHERE c.id = t.character_id)"
_HOLDER_RANK = "(SELECT c.name FROM characters c WHERE c.id = t.holder_character_id)"
_WITNESS_RANK = "(SELECT c.name FROM characters c WHERE c.id = t.witness_character_id)"
_SPEAKER_RANK = "(SELECT c.name FROM characters c WHERE c.id = t.speaker_character_id)"

_RECORD_RANK = (
    "(SELECT e.seq FROM events e WHERE e.story_id = t.story_id AND e.id::text = t.record_id) "
    "NULLS FIRST, "
    "(SELECT c.ordinal FROM characters c WHERE c.story_id = t.story_id "
    "AND (c.id::text = t.record_id OR t.record_id = t.story_id::text || ':' || c.id::text)) "
    "NULLS FIRST, "
    "(SELECT o.started_at FROM operations o WHERE o.operation_id::text = t.record_id) NULLS FIRST, "
    "(SELECT d.field_ref FROM genesis_deferred d WHERE d.id::text = t.record_id) NULLS FIRST, "
    "(SELECT p.name FROM policies p WHERE p.id = t.record_id) NULLS FIRST, "
    "(SELECT f.turn * 100 + f.variant FROM message_feedback f WHERE f.story_id = t.story_id "
    "AND f.message_id::text || ':' || f.principal = t.record_id) NULLS FIRST, "
    "(SELECT h.replaced_at FROM feedback_history h WHERE h.id::text = t.record_id) NULLS FIRST, "
    "(SELECT x.at FROM config_changes x WHERE x.change_id::text = t.record_id) NULLS FIRST, "
    "split_part(t.record_id, ':', 3)"
)
"""A subject-index row's record by its natural position: an event's seq, a character's (or its
snapshot's) ordinal, an operation's start, a deferred item's field, a policy's name, a rating's
turn, a history entry's or change's time, a stored result's key."""
_SUBJECT_RANK = (
    "(SELECT min(c.ordinal) FROM characters c WHERE c.story_id = t.story_id AND "
    "(c.id::text = t.subject_id OR c.source_catalog_id::text = t.subject_id "
    "OR c.persona_id::text = t.subject_id))"
)
"""A subject by the cast ordinal of the story character it is (or that links it)."""
_STRUCTURED_RANK = (
    "t.since_turn NULLS FIRST, t.since_slot NULLS FIRST, t.valid_from NULLS FIRST, "
    "t.valid_to NULLS LAST, t.closed_turn NULLS LAST, t.closed_slot NULLS LAST"
)
"""A structured projection row (#137) by its source fact's position and valid-time."""
_RELATION_RANK = (
    "(SELECT e.canonical_name FROM entities e WHERE e.id = t.subject_id), "
    "(SELECT e.canonical_name FROM entities e WHERE e.id = t.object_id), "
    "(SELECT p.name FROM predicates p WHERE p.id = t.predicate_id)"
)
_PLACED_RANK = (
    "(SELECT e.canonical_name FROM entities e WHERE e.id = t.entity_id), "
    "(SELECT e.canonical_name FROM entities e "
    "WHERE e.id = coalesce(t.location_id, t.container_id))"
)

_THUNK_PREDICATE_RANK = "(SELECT p.name FROM predicates p WHERE p.id = t.predicate_id)"
_ENTRY_THUNK_RANK = (
    "(SELECT h.proposition_sketch::text FROM thunks h WHERE h.id = t.thunk_id) NULLS FIRST"
)
"""A thunk by its predicate's name, and a ledger entry by its thunk's sketch (#146)."""
_STATE_RANK = "(SELECT d.name FROM state_definitions d WHERE d.id = t.state_id)"
_SCOPE_RANK = "(SELECT c.ordinal FROM characters c WHERE c.id::text = t.scope_key::text)"
"""A State change or value by its State's name and its scope's cast ordinal (#185)."""

ORDER: dict[str, str] = {
    "deployment_state": "t.id",
    "stories": "t.created_at",
    "characters": f"{_STORY_RANK}, t.ordinal",
    # A story's genesis snapshots (#119): one row per catalog character, in cast order.
    "character_snapshots": f"{_STORY_RANK}, {_CAST_RANK}",
    # What a story's genesis deferred (#122): one row per item, by its field.
    "genesis_deferred": f"{_STORY_RANK}, t.field_ref",
    "operations": (
        f"{_STORY_RANK}, t.started_at, t.narrative_turn NULLS FIRST, t.turn_variant NULLS FIRST,"
        " t.kind"
    ),
    "events": f"{_STORY_RANK}, t.seq",
    "transcript_messages": (
        f"{_STORY_RANK}, t.seq, t.narrative_turn, t.turn_variant, t.beat, t.kind, t.channel, t.role"
    ),
    "lite_summary_segments": (
        f"{_STORY_RANK}, t.covers_from, t.covers_to, t.level, t.turn_variant, t.seq"
    ),
    "story_heads": _STORY_RANK,
    "story_texts": _STORY_RANK,
    # A story's overrides of its engine profile (#113): one row per story.
    "story_profile_overrides": _STORY_RANK,
    # A story's bindings to its providers (#204): one row per provider, by its name.
    "story_provider_bindings": f"{_STORY_RANK}, t.provider_name",
    "policies": f"{_STORY_RANK}, t.created_at, t.name",
    "client_events": f"{_STORY_RANK}, t.client_event_id",
    "audit_log": f"{_STORY_RANK} NULLS FIRST, t.at, t.kind",
    "config_changes": "t.at, t.config_revision, t.setting",
    # The subject index (#105, #123): by record (its own natural position), field, subject and
    # a mention's position (ADR-154).
    "subject_references": (
        f"{_STORY_RANK}, t.record_table, {_RECORD_RANK}, t.field NULLS FIRST, t.ref_kind, "
        f"t.subject_kind, {_SUBJECT_RANK}, t.span_start NULLS FIRST"
    ),
    # Message feedback (#112): a principal's rating of a message variant, and its history.
    "message_feedback": f"{_STORY_RANK}, t.turn, t.variant, t.principal",
    "feedback_history": (
        f"{_STORY_RANK}, t.turn, t.variant, t.principal, t.replaced_at, t.rated_at, t.kind"
    ),
    # The structured stores (#131): entities by name, story predicates by name, propositions,
    # closed sets and proposals in the order they were written.
    "entities": f"{_STORY_RANK}, t.kind, t.canonical_name",
    "entity_aliases": f"{_STORY_RANK}, t.alias, t.created_at",
    "predicates": f"{_STORY_RANK}, t.name",
    "propositions": f"{_STORY_RANK}, t.created_at, t.valid_span, t.polarity",
    "closed_sets": f"{_STORY_RANK}, t.created_at, t.valid_from NULLS FIRST",
    "predicate_proposals": f"{_STORY_RANK}, t.created_at, t.status",
    # Bitemporal canon (#133): versions in recording order, then by valid-time.
    "facts": (
        f"{_STORY_RANK}, t.tx_from, t.narrative_turn NULLS FIRST, t.valid_from NULLS FIRST, "
        "t.valid_to NULLS LAST"
    ),
    # Belief partitions (#159): by holder name, then the belief's held position and level;
    # the projection by holder name and since-position.
    "beliefs": (
        f"{_STORY_RANK}, {_HOLDER_RANK}, t.held_from_turn, t.held_from_slot_k, "
        "t.held_from_beat, t.held_from_step, t.confidence_level, t.polarity, t.tx_from"
    ),
    "belief_transitions": (
        f"{_STORY_RANK}, {_HOLDER_RANK}, t.position_turn, t.position_slot_k, t.position_beat, "
        "t.position_step, t.kind, t.confidence_level, t.tx_from"
    ),
    # Exposures (#164): by witness name, then the exposure position and state.
    "exposures": (
        f"{_STORY_RANK}, {_WITNESS_RANK}, t.position_turn, t.position_slot_k, t.position_beat, "
        "t.position_step, t.state"
    ),
    # Divergences (#166): by speaker name, then the say beat's position.
    "divergences": (
        f"{_STORY_RANK}, {_SPEAKER_RANK}, t.position_turn, t.position_slot_k, t.position_beat, "
        "t.position_step, t.created_at"
    ),
    "belief_state": (
        f"{_STORY_RANK}, {_HOLDER_RANK}, t.since_turn, t.since_slot_k, t.since_beat, "
        "t.since_step, t.current_level, t.polarity"
    ),
    "nested_belief_state": (
        f"{_STORY_RANK}, {_HOLDER_RANK}, t.since_turn, t.since_slot_k, t.since_beat, "
        "t.since_step, t.depth, t.current_level, t.polarity"
    ),
    # Memory records (#135): by narrative position, beat and kind, then by text.
    "memories": (
        f"{_STORY_RANK}, t.narrative_turn NULLS FIRST, t.turn_variant NULLS FIRST, "
        "t.beat NULLS FIRST, t.kind, t.created_at, t.text"
    ),
    # The structured projections (#137): by the source fact's position and valid-time, then
    # the names of what the row joins; scenes by turn and variant.
    "relationships": f"{_STORY_RANK}, {_STRUCTURED_RANK}, {_RELATION_RANK}",
    "placement": f"{_STORY_RANK}, {_STRUCTURED_RANK}, {_PLACED_RANK}",
    "scene_state": f"{_STORY_RANK}, t.turn, t.variant",
    # Commitments (#146): thunks and ledger entries by narrative position and beat, then by
    # what they are about (the predicate's name, the open slot, the sketch).
    "thunks": (
        f"{_STORY_RANK}, t.narrative_turn NULLS FIRST, t.turn_variant NULLS FIRST, "
        f"t.beat NULLS FIRST, {_THUNK_PREDICATE_RANK}, t.open_slot, t.proposition_sketch::text"
    ),
    "promissory_ledger": (
        f"{_STORY_RANK}, t.narrative_turn NULLS FIRST, t.turn_variant NULLS FIRST, "
        f"t.beat NULLS FIRST, t.kind, t.discharged_mode NULLS FIRST, {_ENTRY_THUNK_RANK}"
    ),
    # The hot set's overflow episodes (#147): by the turn each opened, then the set.
    "overflow_episodes": f"{_STORY_RANK}, t.opened_turn, t.scope, t.closed_turn NULLS LAST",
    # Claim detection's shadow samples (#148): by the sampled turn, then what they found.
    "extraction_shadow": (
        f"{_STORY_RANK}, t.narrative_turn NULLS FIRST, t.turn_variant NULLS FIRST, t.status, "
        "t.extraction_claims, t.missed_count, t.missed::text"
    ),
    # Escalation records (#155): by the turn, then the pass and the claim.
    "escalations": (
        f"{_STORY_RANK}, t.narrative_turn NULLS FIRST, t.turn_variant NULLS FIRST, t.pass, "
        "t.claim_id NULLS FIRST, t.gate_reason, t.predicate_shape, t.final_kind"
    ),
    # Speech acts (#150): by the beat's position, then the labels.
    "utterances": (
        f"{_STORY_RANK}, t.narrative_turn NULLS FIRST, t.turn_variant NULLS FIRST, "
        "t.objective_relation, t.belief_relation, t.intent, t.classification NULLS FIRST, "
        "t.created_at"
    ),
    # States (#185): declarations by name; changes by their State's name, scope (the cast
    # ordinal of its character) and position, then kind and record time; values likewise.
    "state_definitions": f"{_STORY_RANK}, t.name",
    # Scheduled events (#196): versions by position, then planned time and status.
    "scheduled_events": (
        f"{_STORY_RANK}, t.narrative_turn, t.slot_k, t.beat, t.step, t.turn_variant, "
        "t.planned_offset_minutes, t.status"
    ),
    # Character bench (#831): versions by character, then position.
    "character_bench": (
        f"{_STORY_RANK}, {_CAST_RANK}, t.narrative_turn, t.slot_k, t.beat, t.step, "
        "t.turn_variant, t.benched"
    ),
    # Story images (#261): by position, then audience and camera, then the asset's checksum.
    "story_images": (
        f"{_STORY_RANK}, t.at_turn, t.at_slot_k, t.at_beat, t.at_step, t.at_variant, "  # noqa: S608
        "t.audience_viewpoint, t.camera_pov::text, "
        "(SELECT m.checksum FROM media_assets m WHERE m.id = t.asset_id)"
    ),
    "state_changes": (
        f"{_STORY_RANK}, {_STATE_RANK}, {_SCOPE_RANK} NULLS FIRST, t.narrative_turn, "
        "t.slot_k, t.beat, t.step, t.turn_variant, t.tx_from, t.kind, t.reason"
    ),
    "state_values": f"{_STORY_RANK}, {_STATE_RANK}, {_SCOPE_RANK} NULLS FIRST",
    # External values (#205): by State, scope and the position they were read at.
    "external_values": (
        f"{_STORY_RANK}, {_STATE_RANK}, {_SCOPE_RANK} NULLS FIRST, t.position_turn, "
        "t.position_slot_k, t.position_beat, t.position_step, t.position_variant, t.version"
    ),
    # The outbox (#210): rows by their declaring position, then provider, value and
    # status; outcome records by when they were received.
    "external_effect_outbox": (
        f"{_STORY_RANK}, t.narrative_turn, t.slot_k, t.beat, t.step, t.turn_variant, "
        "t.provider_name, t.value_name, t.status, t.created_at"
    ),
    "outbox_outcomes": f"{_STORY_RANK}, t.received_at, t.kind",
    # Reconciliation marks (#211): by when they were marked, then reason.
    "reconciliation_marks": f"{_STORY_RANK}, t.since, t.reason, t.resolved_by NULLS FIRST",
    # Engine-proposed States (#192): by name.
    "state_proposals": f"{_STORY_RANK}, t.name",
    # Dependency edges (#220): by the dependent's position, then type, tables and kinds.
    "dependency_edges": (
        f"{_STORY_RANK}, t.position_turn NULLS FIRST, t.position_slot_k NULLS FIRST, "
        "t.position_beat NULLS FIRST, t.position_step NULLS FIRST, t.edge_type, "
        "t.dependent_table, t.target_kind, t.acquisition_kind NULLS FIRST, t.created_at"
    ),
    # Backfill (#228): backfills by when they were asked for; chunks by index; conflicts by
    # their subject; coverage by capability and range.
    "story_backfills": f"{_STORY_RANK}, t.created_at, t.kind, t.status",
    "certification_runs": f"{_STORY_RANK} NULLS FIRST, t.created_at, t.fingerprint",
    "backfill_chunks": f"{_STORY_RANK}, t.chunk_index",
    "backfill_conflicts": f"{_STORY_RANK}, t.subject::text, t.status",
    "capability_coverage": (
        f"{_STORY_RANK}, t.capability, t.from_turn, t.to_turn NULLS LAST, t.source"
    ),
    # Amendments (#221): by when they were recorded, then kind; parts by their amendment's
    # time and their ordinal.
    "amendments": f"{_STORY_RANK}, t.tx_time, t.kind, t.status",
    "amendment_parts": (
        f"{_STORY_RANK}, (SELECT a.tx_time FROM amendments a WHERE a.id = t.amendment_id), "  # noqa: S608
        "t.ordinal, t.status"
    ),
    # Rewrite sessions and their questions (#223), directives (#226): by when they were made,
    # then their natural keys.
    "rewrite_sessions": f"{_STORY_RANK}, t.created_at, t.kind, t.state",
    "rewrite_questions": (
        f"{_STORY_RANK}, (SELECT r.created_at FROM rewrite_sessions r "  # noqa: S608
        "WHERE r.id = t.session_id), t.created_at, t.key"
    ),
    "directives": f"{_STORY_RANK}, t.created_at, t.kind, t.disposition",
    "bundle_jobs": f"{_STORY_RANK}, t.created_at, t.kind, t.status",
    # The read set's change index (#136): by revision, then valid window and change kind.
    "proposition_changes": (
        f"{_STORY_RANK}, t.timeline_revision, t.tx_time, t.valid_window, t.change, t.holder"
    ),
}
"""Each compared table's ``ORDER BY`` (``t`` is the table): natural keys, never an id."""

WHERE: dict[str, str] = {
    "config_changes": "t.scope = 'story'",
    "subject_references": "t.scope = 'story'",
    # The core vocabulary is the engine's, not a story's.
    "predicates": "t.story_id IS NOT NULL",
}
"""Rows of a compared table that are not story state are left out."""


class Normalizer:
    """Maps ids to ``«n»`` (first met, first numbered), timestamps to ``«ts»`` and digests to
    ``«hash»``, and drops ``*_hash`` and ``VOLATILE_KEYS`` keys; see the module docstring."""

    def __init__(self) -> None:
        self.ids: dict[str, str] = {}

    def _id(self, match: re.Match[str]) -> str:
        return self.ids.setdefault(match.group(0), ID_MARK.format(n=len(self.ids)))

    def __call__(self, value: Any) -> Any:
        if isinstance(value, str):
            if HASH_PATTERN.match(value):
                return HASH_MARK
            return TIMESTAMP_PATTERN.sub(TIMESTAMP_MARK, ID_PATTERN.sub(self._id, value))
        if isinstance(value, dt.datetime | dt.date | dt.time):
            return TIMESTAMP_MARK
        if isinstance(value, dt.timedelta | Decimal):
            return str(value)
        if isinstance(value, Mapping):
            return {
                self(k): self(v)
                for k, v in value.items()
                if not (isinstance(k, str) and (k in VOLATILE_KEYS or k.endswith("_hash")))
            }
        if isinstance(value, Sequence | set | frozenset) and not isinstance(value, bytes):
            return [self(v) for v in value]
        return value


async def compared_tables(db: AsyncEngine) -> list[str]:
    """The tables ``state`` reads: see the module docstring. Raises for a story table
    ``ORDER`` does not know."""
    async with db.connect() as conn:
        found = set(
            await conn.scalars(
                text(
                    "SELECT table_name FROM information_schema.columns "  # noqa: S608 - a fixed catalog predicate
                    "WHERE table_schema = 'public' AND column_name = 'story_id' "
                    f"AND {not_a_partition()}"
                )
            )
        )
    tables = (found | {"stories", "deployment_state", "config_changes"}) - OPERATIONAL_TABLES
    unknown = sorted(tables - ORDER.keys())
    if unknown:
        raise ValueError(f"no comparison order for {unknown}; add them to determinism.ORDER")
    return [name for name in ORDER if name in tables]


async def state(db: AsyncEngine, normalizer: Normalizer | None = None) -> dict[str, list[Any]]:
    """The database's Engine Core state, ordered and normalised (see the module docstring)."""
    normalize = normalizer or Normalizer()
    found: dict[str, list[Any]] = {}
    async with db.connect() as conn:
        for table in await compared_tables(db):
            where = f" WHERE {WHERE[table]}" if table in WHERE else ""
            result = await conn.execute(
                text(f'SELECT t.* FROM "{table}" t{where} ORDER BY {ORDER[table]}')  # noqa: S608
            )
            found[table] = [normalize(dict(row)) for row in result.mappings()]
    return found


def differences(left: Any, right: Any, path: str = "$", limit: int = 50) -> list[str]:
    """Every path where two normalised values differ (at most ``limit``)."""
    out: list[str] = []
    _diff(left, right, path, out, limit)
    return out


def _diff(left: Any, right: Any, path: str, out: list[str], limit: int) -> None:
    if len(out) >= limit:
        return
    if isinstance(left, dict) and isinstance(right, dict):
        for key in sorted(left.keys() | right.keys(), key=str):
            if key not in left or key not in right:
                out.append(f"{path}.{key}: only on the {'right' if key in right else 'left'}")
            else:
                _diff(left[key], right[key], f"{path}.{key}", out, limit)
        return
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            out.append(f"{path}: {len(left)} items != {len(right)} items")
        for index, (a, b) in enumerate(zip(left, right, strict=False)):
            _diff(a, b, f"{path}[{index}]", out, limit)
        return
    if left != right:
        out.append(f"{path}: {left!r} != {right!r}")


__all__ = [
    "HASH_PATTERN",
    "ID_PATTERN",
    "OPERATIONAL_TABLES",
    "ORDER",
    "TIMESTAMP_PATTERN",
    "VOLATILE_KEYS",
    "Normalizer",
    "compared_tables",
    "differences",
    "state",
]
