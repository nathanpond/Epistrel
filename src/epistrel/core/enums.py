"""The engine's closed vocabularies (docs/02 §4.4, §4.10), mirrored by Postgres enum types.

Each ``StrEnum`` value is the database label; ``PG_ENUM_TYPES`` maps the Postgres type names
(schema-qualified outside ``public``).
"""

from __future__ import annotations

from enum import StrEnum


class EventCategory(StrEnum):
    """What a view may read (FR-STORE-25)."""

    NARRATIVE_STATE = "narrative_state"
    INPUT = "input"
    DERIVED = "derived"
    AMENDMENT = "amendment"
    AUDIT = "audit"
    CONTROL = "control"


class OperationKind(StrEnum):
    """The unit of work an operation is (FR-STORE-24). Only ``turn`` allocates a turn index."""

    TURN = "turn"
    INTER_TURN = "inter_turn"
    GENESIS = "genesis"
    CONSOLIDATION = "consolidation"
    REWRITE_SESSION = "rewrite_session"
    BACKFILL = "backfill"
    IMPORT = "import"
    CONTROL = "control"
    MAINTENANCE = "maintenance"
    STORY_IMAGE = "story_image"
    """#261 (FR-IMG-5): a story image placed or deleted at a beat of a turn, anchored at that
    turn and its active variant, so it follows the turn's membership."""


class Membership(StrEnum):
    """Timeline membership of an operation and so of its records (docs/02 §4.4, §4.6)."""

    ACTIVE = "active"
    DISCARDED = "discarded"
    DORMANT = "dormant"
    SUPERSEDED = "superseded"
    PRUNED = "pruned"
    """#247 (FR-STORE-32): terminal; the operation's records were pruned, its row is a marker."""


class Provenance(StrEnum):
    """Who originated a record (FR-STORE-2)."""

    PLAYER = "player"
    ENGINE = "engine"
    CONSUMER = "consumer"
    SYSTEM = "system"


class Authority(StrEnum):
    """Whether a record is canon (FR-STORE-2)."""

    AUTHORITATIVE = "authoritative"
    NON_AUTHORITATIVE = "non_authoritative"


class OperationStatus(StrEnum):
    """Where an operation is in its life: inserted ``in_flight`` at begin, finalised once.

    ``queued``: a turn waiting in its story's ``turn_queue`` (#63); it becomes ``in_flight``
    when the queue's drainer starts it."""

    QUEUED = "queued"
    IN_FLIGHT = "in_flight"
    COMMITTED = "committed"
    ABANDONED = "abandoned"
    FAILED = "failed"


class StoryStatus(StrEnum):
    """Where a story is in its lifecycle (#50). Stored as checked text, not a Postgres enum.

    ``archived`` is read-only: truth-changing work is refused with ``story_archived``.
    ``paused`` is reserved for M3's rating and reactivation checks.
    ``blocked_by_erasure``: the erasure ledger holds an erasure this database has not applied
    (a restored backup that predates it; FR-ADMIN-7, #125). Every read and write of the story is
    refused with 503 ``erasure_pending`` until the reconciler has reapplied it; the status it
    had is kept in ``stories.status_before_block`` and restored then.
    ``importing`` (#250, FR-STORE-7): the story's import job has not finished; every read and
    write of it is refused with 409 ``story_importing`` (``core.importing``).
    """

    ACTIVE = "active"
    ARCHIVED = "archived"
    PAUSED = "paused"
    BLOCKED_BY_ERASURE = "blocked_by_erasure"
    IMPORTING = "importing"


class EntryStatus(StrEnum):
    """A catalog entry's version status (FR-CAT-2; #103, #108): ``draft`` until its first
    publish, then ``published``; ``archived`` entries still read but cannot be edited,
    published or used to create a story until they are unarchived. Postgres enum
    ``catalog.entry_status``."""

    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class RecordProvenance(StrEnum):
    """Where a structured record came from (#133; shared by ``facts`` and #135's memories):
    the author or the scenario's seed, the engine's consolidation, an in-world source, a
    render, the director or the player, an external authority (with its timestamp in the
    record's reference), a resolution, a backfill, or a consumer purpose's result stored as a
    character's memory (#827). Postgres enum ``record_provenance``."""

    AUTHOR = "author"
    SEED = "seed"
    SYSTEM_CONSOLIDATED = "system_consolidated"
    IN_WORLD = "in_world"
    RENDER = "render"
    DIRECTOR = "director"
    PLAYER = "player"
    EXTERNAL = "external"
    RESOLUTION = "resolution"
    BACKFILL = "backfill"
    CONSUMER_PURPOSE = "consumer_purpose"
    """#827 (FR-MODEL-17): a consumer purpose's result, stored as its viewpoint character's
    memory; trust tier ``in_world``."""


class FactAuthority(StrEnum):
    """Who stands behind a fact version (FR-BITEMP-4; #133): the author (a retcon, a seed),
    the engine, or an external authority. Postgres enum ``fact_authority``."""

    AUTHOR = "author"
    ENGINE = "engine"
    EXTERNAL = "external"


class HolderKind(StrEnum):
    """Whose record a proposition wrapper is (#133): ``canon`` for objective facts (#150's
    utterances add theirs). Postgres enum ``holder_kind``."""

    CANON = "canon"


class FactCommitState(StrEnum):
    """Whether a fact's value is settled (FR-COMMIT-1; #133 creates it, #146 owns its
    semantics): ``committed`` (the default), ``introduced`` (narrated with an open qualifier),
    ``pending`` (awaiting a dependence in the same turn) or ``revised`` (#146 adds it; #154's
    regeneration revert writes it). ``core.commit.lifecycle.TRANSITIONS`` names the moves.
    Postgres enum ``fact_commit_state``."""

    COMMITTED = "committed"
    INTRODUCED = "introduced"
    PENDING = "pending"
    REVISED = "revised"


class ThunkState(StrEnum):
    """A thunk's stored state (FR-COMMIT-5,10; #146): ``open`` (undetermined), ``resolved``
    (a dependence fixed its value) or ``expired`` (pruned past ``thunks_max_open``, or its
    subject erased: ignored from then on). A ``resolved`` row whose resolving operation left the
    timeline reads as ``open`` (``core.commit.lifecycle``). Postgres enum ``thunk_state``."""

    OPEN = "open"
    RESOLVED = "resolved"
    EXPIRED = "expired"


class OpenSlot(StrEnum):
    """Which argument of a thunk's proposition is undetermined (#146): its ``subject``
    ("someone knocked"), its ``object`` or its ``literal``. Postgres enum ``thunk_open_slot``."""

    SUBJECT = "subject"
    OBJECT = "object"
    LITERAL = "literal"


class LedgerKind(StrEnum):
    """A promissory-ledger entry's kind (FR-COMMIT-7; #146): a ``salient_reference``.
    Postgres enum ``ledger_kind``."""

    SALIENT_REFERENCE = "salient_reference"


class DischargeMode(StrEnum):
    """How a ledger entry was discharged (FR-COMMIT-7,13; #146): by a ``dependence`` on the
    value, by a follow-up ``render`` that settled it, or by the deterministic ``minimal`` commit
    at budget exhaustion. Postgres enum ``ledger_discharge_mode``."""

    DEPENDENCE = "dependence"
    RENDER = "render"
    MINIMAL = "minimal"


class MemoryKind(StrEnum):
    """A memory record's tier (FR-MEM-1..3; #135): ``episodic`` (one observable beat),
    ``semantic`` (a distilled standing fact) or ``reflection`` (a higher-level abstraction; the
    last two are written by #143's consolidation). Postgres enum ``memory_kind``."""

    EPISODIC = "episodic"
    SEMANTIC = "semantic"
    REFLECTION = "reflection"


class MemoryTrustTier(StrEnum):
    """How far a memory is trusted (FR-MEM-4; #135), derived mechanically from its provenance
    (``core.memory.records.trust_tier_of``): ``author`` (the author or a scenario seed),
    ``external`` (an external authority), ``engine`` (consolidation, a resolution)
    ``in_world`` (what happened or was said in the story) or ``backfill`` (re-derived from the
    transcript, #228; the lowest). Postgres enum
    ``memory_trust_tier``."""

    AUTHOR = "author"
    EXTERNAL = "external"
    ENGINE = "engine"
    IN_WORLD = "in_world"
    BACKFILL = "backfill"
    """#228: re-derived from the transcript, the lowest tier (below ``in_world``)."""


TRUST_RANK: dict[MemoryTrustTier, int] = {
    MemoryTrustTier.AUTHOR: 4,
    MemoryTrustTier.EXTERNAL: 3,
    MemoryTrustTier.ENGINE: 2,
    MemoryTrustTier.IN_WORLD: 1,
    MemoryTrustTier.BACKFILL: 0,
}
"""#228's explicit order of the trust tiers (higher wins a tie), never the enum's order:
``author > external > engine > in_world > backfill``."""


class RetrievalTier(StrEnum):
    """Whether a memory is searched (FR-MEM-8; #135 creates it, #147 retires): ``hot`` or
    ``retired``, independent of timeline membership. Postgres enum ``retrieval_tier``."""

    HOT = "hot"
    RETIRED = "retired"


class BeliefConfidenceLevel(StrEnum):
    """A belief's categorical confidence (FR-BELIEF-4's dual confidence; #159 creates it, #160
    projects the scalar onto it): ``unknown`` (suspended: the holder neither holds nor denies
    it), ``suspected``, ``believed`` or ``known``, weakest first. Postgres enum
    ``belief_confidence_level``."""

    UNKNOWN = "unknown"
    SUSPECTED = "suspected"
    BELIEVED = "believed"
    KNOWN = "known"


class BeliefKind(StrEnum):
    """What a belief record holds (#159 pre-declares every kind; #167 writes the last three):
    a ``first_order`` belief about the world, an ``attributed`` belief about what another
    character believes, a belief about a ``speech_act`` (that someone said something), or a
    ``nested`` belief deeper than one level. Postgres enum ``belief_kind``."""

    FIRST_ORDER = "first_order"
    ATTRIBUTED = "attributed"
    SPEECH_ACT = "speech_act"
    NESTED = "nested"


class BeliefTransitionKind(StrEnum):
    """The typed cause of a belief-set change (FR-EPI-7, FR-BELIEF-2; #160): the acquisition
    operations ``observation``, ``testimony``, ``inference``, ``discovery``, ``correction``,
    ``forgetting`` and ``revision``, plus ``author`` (author direction, a seed), ``resolution``
    (a thunk binding's knowledge obligation, FR-COMMIT-14) and ``author_fiat`` (#598,
    FR-RESP-14: a presupposition of the ``co_author`` player's narration the narrated character
    had no path to, accepted as its knowledge). Postgres enum ``belief_transition_kind``."""

    OBSERVATION = "observation"
    TESTIMONY = "testimony"
    INFERENCE = "inference"
    DISCOVERY = "discovery"
    CORRECTION = "correction"
    FORGETTING = "forgetting"
    REVISION = "revision"
    AUTHOR = "author"
    RESOLUTION = "resolution"
    AUTHOR_FIAT = "author_fiat"


class DependencyEdgeType(StrEnum):
    """Why a record depends on a fact (FR-DIRECT-7; #220): it was a reason for an event or a
    decision (``causes``), narration assumes it true (``presupposes``), a belief or inference
    was drawn from it (``derives``), a passing reference names it (``mentions``), or a speech
    act claims it, true or not (``asserts``). Postgres enum ``dependency_edge_type``."""

    CAUSES = "causes"
    PRESUPPOSES = "presupposes"
    DERIVES = "derives"
    MENTIONS = "mentions"
    ASSERTS = "asserts"


class DependencyTarget(StrEnum):
    """What a dependency edge points at (#220): a fact version, a proposition, an entity, an
    amendment part (FR-REWRITE-11) or a State's value (``target_id`` the State's definition id,
    ``target_subject_id`` its scope key). Postgres enum ``dependency_target``."""

    FACT = "fact"
    PROPOSITION = "proposition"
    ENTITY = "entity"
    AMENDMENT_PART = "amendment_part"
    STATE = "state"


class AntecedentKind(StrEnum):
    """What a belief transition's antecedent is (FR-EPI-14 (a) to (d); #160): a committed
    ``record``, a verified ``staged_beat`` earlier in the same turn, a verified ``render_step``
    earlier in the same render, or a reconciled thunk ``resolution``. Postgres enum
    ``antecedent_kind``."""

    RECORD = "record"
    STAGED_BEAT = "staged_beat"
    RENDER_STEP = "render_step"
    RESOLUTION = "resolution"


class BeliefHoldState(StrEnum):
    """Whether a belief is ``held``, ``decayed`` (a forgetting transition lowered it; #143's
    consolidation reads these) or ``corrected`` (a correction closed it; #160). Postgres enum
    ``belief_hold_state``."""

    HELD = "held"
    DECAYED = "decayed"
    CORRECTED = "corrected"


class ExposureKind(StrEnum):
    """What a witness's exposure record holds (FR-BELIEF-5; #164): the ``content`` of an
    utterance it heard (a claim it may later come to believe), or only its ``envelope`` (reserved:
    an envelope is an eager ``spoke_to``/``spoke`` observation and writes no exposure). Postgres
    enum ``exposure_kind``."""

    CONTENT = "content"
    ENVELOPE = "envelope"


class ExposureFidelity(StrEnum):
    """How much of the utterance the witness caught: ``full``, or ``partial`` (a render-limited
    eavesdropper: only the claims inside its ``partial_text``). Postgres enum
    ``exposure_fidelity``."""

    FULL = "full"
    PARTIAL = "partial"


class ExposureState(StrEnum):
    """An exposure's stored state: ``unresolved`` until a narrative turn needing the witness's
    belief resolves it (``resolved``). The effective state is read through the resolving
    operation's membership (``core.epistemic.exposure``). Postgres enum ``exposure_state``."""

    UNRESOLVED = "unresolved"
    RESOLVED = "resolved"


class CharacterWeight(StrEnum):
    """A modeled character's narrative weight (FR-EPI-10; #163): ``minor`` (modeled lazily by
    interaction or salience: a sparse partition, a smaller consolidation window and hot budget,
    never a default render) or ``major`` (the cast, the player's character, an author-created or
    author-promoted character). Postgres enum ``character_weight``."""

    MINOR = "minor"
    MAJOR = "major"


class StateType(StrEnum):
    """A State's value type (FR-STATE-1; #185): a number (``numeric``, never a float), a
        boolean, one of the definition's ``allowed_values`` (``enum``), or short text (at most 200
        characters), or the built-in world ``clock`` (#193: an offset in minutes from the story's
    start, changed only by its advances). Postgres enum ``state_type``."""

    NUMBER = "number"
    BOOLEAN = "boolean"
    ENUM = "enum"
    TEXT = "text"
    CLOCK = "clock"


class StateScope(StrEnum):
    """Whether a State has one value for the ``story`` or one per ``character`` (the player's
    gold apart from Jenni's). Postgres enum ``state_scope``."""

    STORY = "story"
    CHARACTER = "character"


class StateVisibility(StrEnum):
    """Who sees a State: the player (``player_visible``, gold) or nobody but the narrator and an
    ``omniscient`` read (``hidden``, an NPC's trust score). Postgres enum ``state_visibility``."""

    PLAYER_VISIBLE = "player_visible"
    HIDDEN = "hidden"


class StateOwner(StrEnum):
    """Who holds a tracked value (FR-STATE-2): Epistrel (``story``) or a registered provider
    (``external``, FR-EXT). Postgres enum ``state_owner``."""

    STORY = "story"
    EXTERNAL = "external"


class StateCreatedBy(StrEnum):
    """Who declared a State (FR-STATE-3): the story's ``genesis`` (a scenario's declaration),
    the ``consumer`` API, the ``author``, or an approved engine ``proposal``. Postgres enum
    ``state_created_by``."""

    GENESIS = "genesis"
    CONSUMER = "consumer"
    AUTHOR = "author"
    PROPOSAL = "proposal"


class StateChangeKind(StrEnum):
    """What one ``state_changes`` row does to the value: ``set`` it, add a signed ``delta``, or
    one side of a transfer (FR-STATE-12, #188), which also carries its signed ``delta``.
    Postgres enum ``state_change_kind``."""

    SET = "set"
    DELTA = "delta"
    TRANSFER_IN = "transfer_in"
    TRANSFER_OUT = "transfer_out"


class StateChangeSource(StrEnum):
    """Where a change came from (FR-STATE-4): a narrative ``turn``, the ``author``, the
    ``consumer`` API, a ``rule``; the world clock's advances (``pacing``, ``declared_skip``,
    ``estimate``, ``player``, #193); an ``external`` provider; a late ``settlement``
    (FR-EXT-21); a genesis ``seed`` at position 0 (#202); or a ``backfill`` (#228). Postgres enum
    ``state_change_source``."""

    TURN = "turn"
    AUTHOR = "author"
    CONSUMER = "consumer"
    RULE = "rule"
    PACING = "pacing"
    DECLARED_SKIP = "declared_skip"
    ESTIMATE = "estimate"
    PLAYER = "player"
    EXTERNAL = "external"
    SETTLEMENT = "settlement"
    SEED = "seed"
    BACKFILL = "backfill"
    """#228, #709: a backfill's re-derived clock advance (FR-PROF-9; migration 0129)."""


class StateContingency(StrEnum):
    """How a change depends on external effects (FR-STATE-14, #216): ``unconditional``, a
    ``reservation`` or ``conditional``. Postgres enum ``state_contingency``."""

    UNCONDITIONAL = "unconditional"
    RESERVATION = "reservation"
    CONDITIONAL = "conditional"


class StateChangeStatus(StrEnum):
    """A change's settlement status (FR-STATE-14; #216): only ``committed`` rows count toward
    the value. At intent a reservation is ``held`` and a conditional change ``pending``; a
    settlement marks the intent row ``converted`` (and writes a new ``committed`` row at the
    settling position), ``released`` (a hold) or ``dropped`` (a conditional change). Postgres
    enum ``state_change_status``."""

    COMMITTED = "committed"
    HELD = "held"
    PENDING = "pending"
    RELEASED = "released"
    CONVERTED = "converted"
    DROPPED = "dropped"


class StateProposalStatus(StrEnum):
    """Where an engine-proposed State stands (FR-STATE-3; #192): ``proposed`` (awaiting the
    author), ``approved`` (its definition was created) or ``dismissed`` (never proposed again).
    Postgres enum ``state_proposal_status``."""

    PROPOSED = "proposed"
    APPROVED = "approved"
    DISMISSED = "dismissed"


class ClockMode(StrEnum):
    """How the world clock advances (FR-CLOCK-5; #193): ``paced`` (the pacing rule and validated
    skips), ``manual`` (explicit skips only) or ``external`` (a provider's, #209). Postgres enum
    ``clock_mode``."""

    PACED = "paced"
    MANUAL = "manual"
    EXTERNAL = "external"


class TimeAwareness(StrEnum):
    """How precisely the story's characters know the time (#200; set through #193's
    ``PATCH /clock``): ``exact``, ``approximate`` or ``none``. Postgres enum ``time_awareness``."""

    EXACT = "exact"
    APPROXIMATE = "approximate"
    NONE = "none"


class ScheduledStatus(StrEnum):
    """Where a canon scheduled event stands (FR-CLOCK-9,18; #196): ``pending`` (not yet due),
    ``possibly_due`` (due under some readings of a partial anchor, #197), ``due`` (the clock
    reached its planned time), ``surfaced`` (presented to a render), then ``completed``,
    ``missed`` (still surfaced past its planned time plus its grace) or ``cancelled``; a
    reschedule returns it to ``pending``. Postgres enum ``scheduled_status``."""

    PENDING = "pending"
    POSSIBLY_DUE = "possibly_due"
    DUE = "due"
    SURFACED = "surfaced"
    COMPLETED = "completed"
    MISSED = "missed"
    CANCELLED = "cancelled"


class ExternalValueSource(StrEnum):
    """Where an ``external_values`` version came from (FR-EXT-2,7,20; #205): a live ``read``,
    the ``last_known`` recorded value or ``unknown`` under the provider's unavailability policy
    (#206), a write's ``confirmation`` carrying the resulting values, or one ``post_effect_read``
    after a confirmed effect (#215, FR-EXT-20). Postgres enum ``external_value_source``."""

    READ = "read"
    LAST_KNOWN = "last_known"
    UNKNOWN = "unknown"
    CONFIRMATION = "confirmation"
    POST_EFFECT_READ = "post_effect_read"


class StagedTurnStage(StrEnum):
    """Where a staged turn is (FR-EXT-16,19; #212): a turn with an effect on a ``synchronous``
    write-capable provider commits as a workflow of atomic stages, tracked on its operation
    (``operations.turn_stage``; ``NULL`` for every ordinary turn and every other operation).
    ``operations.status`` is ``committed`` from the intent commit on. Not ``TurnStage``: that
    name is #174's same-turn overlay (``core.epistemic.stage``). Postgres enum ``turn_stage``."""

    INTENT_COMMITTED = "intent_committed"
    AWAITING_OUTCOME = "awaiting_outcome"
    OUTCOME_RECORDED = "outcome_recorded"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


UNFINISHED_TURN_STAGES: frozenset[StagedTurnStage] = frozenset(
    {
        StagedTurnStage.INTENT_COMMITTED,
        StagedTurnStage.AWAITING_OUTCOME,
        StagedTurnStage.OUTCOME_RECORDED,
    }
)
"""A staged turn that has not completed (nor been abandoned): it still holds its story's turn
slot, history reads it ``incomplete``, and the lapsed-lease reclaim and the orphan sweep leave
it alone (#213 resumes it)."""

PROGRESSIVE_SPEAKER_STAGE = "speaker"
"""#1113 (ADR-236): the ``stage_log`` entry of a progressive turn's speaker stage (one per
primary, with its ``character_id`` and ``part``); a staged turn that logs one is progressive."""
PROGRESSIVE_INCOMPLETE_STAGE = "incomplete"
"""#1113 (ADR-236): the ``stage_log`` entry (``status``: the reason) of a progressive turn that
ended after a speaker stage without completing. Its ``turn_stage`` is ``abandoned``, its slot is
given back, and history reads it ``incomplete`` with the beats its stages committed."""
PROGRESSIVE_SETTLEMENT_STAGE = "settlement"
"""#1114 (ADR-241): the ``stage_log`` entry of a progressive turn's deferred settlement, the
stage after its completion (the last delivery): ``done``, or ``failed`` with its ``reason`` (a
code) when the turn ended ``settlement_incomplete``. Its commit gives the slot back."""
SETTLEMENT_INCOMPLETE = "settlement_incomplete"
"""#1114 (ADR-241): the degradation step of a progressive turn whose deferred settlement failed
after its last delivery: its delivered stages stay committed, its epistemic records are not
written."""
PRIOR_SETTLEMENT_INCOMPLETE = "prior_settlement_incomplete"
"""#1114 (ADR-241): the degradation step of a progressive turn that ran after a turn that ended
``settlement_incomplete`` (it read the story without that turn's epistemic records)."""


PG_ENUM_TYPES: dict[str, type[StrEnum]] = {
    "event_category": EventCategory,
    "operation_kind": OperationKind,
    "membership": Membership,
    "provenance": Provenance,
    "authority": Authority,
    "operation_status": OperationStatus,
    "catalog.entry_status": EntryStatus,
    "record_provenance": RecordProvenance,
    "fact_authority": FactAuthority,
    "holder_kind": HolderKind,
    "fact_commit_state": FactCommitState,
    "thunk_state": ThunkState,
    "thunk_open_slot": OpenSlot,
    "ledger_kind": LedgerKind,
    "ledger_discharge_mode": DischargeMode,
    "memory_kind": MemoryKind,
    "memory_trust_tier": MemoryTrustTier,
    "retrieval_tier": RetrievalTier,
    "belief_confidence_level": BeliefConfidenceLevel,
    "belief_kind": BeliefKind,
    "belief_transition_kind": BeliefTransitionKind,
    "antecedent_kind": AntecedentKind,
    "belief_hold_state": BeliefHoldState,
    "character_weight": CharacterWeight,
    "exposure_kind": ExposureKind,
    "exposure_fidelity": ExposureFidelity,
    "exposure_state": ExposureState,
    "state_type": StateType,
    "state_scope": StateScope,
    "state_visibility": StateVisibility,
    "state_owner": StateOwner,
    "state_created_by": StateCreatedBy,
    "state_change_kind": StateChangeKind,
    "state_change_source": StateChangeSource,
    "state_contingency": StateContingency,
    "state_change_status": StateChangeStatus,
    "state_proposal_status": StateProposalStatus,
    "clock_mode": ClockMode,
    "time_awareness": TimeAwareness,
    "external_value_source": ExternalValueSource,
    "scheduled_status": ScheduledStatus,
    "turn_stage": StagedTurnStage,
    "dependency_edge_type": DependencyEdgeType,
    "dependency_target": DependencyTarget,
}
"""Postgres enum type name (``<schema>.<name>`` outside ``public``) → the Python enum whose
values it holds (creation order)."""
