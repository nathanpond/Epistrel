"""The structured read set: query keys, retrieved rows and the change index (FR-CONC-3,11,12;
docs/02 §4.4; #136).

A structured turn's read set is #47's Lite members plus what its deterministic lookups relied on:

- **query keys** (``QueryKey``): every lookup a verdict, a precondition or a blocker depends on
  is made through ``KeyedLookup``, which records ``(subjects | *, predicate, object | literal |
  *, holder, viewpoint, valid window, result_hash)`` beside the result, **an empty result
  included** (it hashes to ``EMPTY_RESULT``). ``KEYED_READERS`` names the modules whose reads of
  ``facts``/``propositions`` are verdict-bearing (#140's ``verify``, #144's permission check,
  #146's thunk lookups, ``core.commit.matching``); ``python -m tools.gates check-keyed-readers``
  fails the build when one of them reads those tables other than through ``KeyedLookup``.
- **retrieved rows** (``Retrieved``): semantic retrieval used only as generation context,
  ``{table, id, version}`` (``version``: a fact's ``tx_from``, a memory's ``membership_tx``).
  They are never keyed: a change to one does not regenerate the turn (it rebases).

``StructuredReadSet`` is the ``ReadSetSource`` of such a turn (``run_with_revalidation(read_set=
...)``), beside ``LiteReadSet``: its ``hashes`` are the Lite members' (so guidance, instruction
and definition edits still regenerate), and every attempt starts a fresh set of keys
(``start_attempt``, called by the operation's read phase).

**The change index** (``core.tables.readset.proposition_changes``). Every canon write records
the propositions it added and closed in the same transaction (``record_fact_change``, a
``FACT_HOOKS`` hook of #133; ``record_change`` for #144's beliefs and #150's utterances), stamped
with the story's revision after the writing operation commits (``COMMIT_REVISION_SETTING``,
which ``Operation`` sets in its lock statement). At commit, under the story lock,
``touched_keys`` intersects the turn's keys with the changes committed since its
``base_revision`` in **one query**: same predicate and holder; a subject in the key's
(``same_as``-expanded) subject set, or any subject for ``*``; the key's object, a set object
containing it, the key's literal, or anything for ``*``; valid windows that may overlap (the
outer bounds, i.e. ``propositions.model.overlaps`` is not ``False``); and the key's viewpoint
able to see the change (a ``latent`` fact a speaker cannot see does not touch the speaker's
keys). A ``same_as`` change touches every key whose subject set holds either side, and a key of
a symmetric predicate matches either direction. A hit is "read set touched": the turn
regenerates within its budget, then 409 ``revision_conflict``. A turn whose base is below
``stories.changes_pruned_through_revision`` (the retention sweep pruned what it would need)
counts as touched too. With no hit the turn rebases: ``REBASE_CHECKS`` (#140's verify, #144's
permission checks) re-run against current state, and a failing one regenerates.

Log lines carry counts only (invariant 3).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator
from sqlalchemy import func, insert, select, text
from sqlalchemy.dialects.postgresql import Range
from sqlalchemy.ext.asyncio import AsyncConnection

from epistrel.core.concurrency import LiteReadSet, ReadSet
from epistrel.core.errors import RevisionConflict
from epistrel.core.ids import new_ulid
from epistrel.core.propositions.model import NUMERIC_KINDS, Proposition, TypedLiteral
from epistrel.core.settings_schema import OMNISCIENT
from epistrel.core.tables import stories
from epistrel.core.tables.readset import proposition_changes

if TYPE_CHECKING:
    from epistrel.core.canon.facts import Fact, FactChange, FactLink, Mention, Reading
    from epistrel.core.epistemic.partitions import Belief
    from epistrel.core.events.operation import Operation
    from epistrel.core.membership import Position, Through
    from epistrel.core.projections.structured import ProfileView, RelationshipView, SceneView
    from epistrel.core.propositions.registry import Registry
    from epistrel.core.resolution.restated import Restatement
    from epistrel.core.verify.rules import OwnedValue

logger = logging.getLogger(__name__)

KEYED_READERS: tuple[str, ...] = (
    "epistrel.core.resolution.context",
    "epistrel.core.resolution.identity",
    "epistrel.core.resolution.lapse",
    "epistrel.core.retrieval.pipeline",
    "epistrel.core.verify.rules",
    "epistrel.core.verify.normalize",
    "epistrel.core.verify.merge",
    "epistrel.core.verify.neighborhood",
    "epistrel.core.verify.permission",
    "epistrel.core.commit.matching",
)
"""Modules whose ``facts``/``propositions`` reads decide a verdict, a precondition or a blocker, or
that read canon and the structured projections at turn time: each reads them only through
``KeyedLookup`` (``tools.gates check-keyed-readers``; the projections ``relationships``,
``placement`` and ``scene_state`` through ``KeyedLookup.profile``/``relationships``/``scene``,
#137/#141/#442). #139's resolution context (a subject's ``born``/``age`` for "when he was seven",
the scene and the relationships), #141's retrieval pipeline and #140's verify modules (``rules``,
``normalize``, ``merge``) are listed, and #142's ``neighborhood`` (its canon through
``KeyedLookup.canon_rows`` and its projections through ``KeyedLookup.profile``), and #144's
permission check (its lock and placement reads); #146's thunk and ledger lookups
(``core.commit.matching``)."""

READSET_MAX_KEYS = 2_000
"""``readset_max_keys``: a turn recording more keys than this conflicts (409
``revision_conflict``, reason ``read_set_overflow``) rather than dropping keys."""

EMPTY_RESULT = hashlib.sha256(b"").hexdigest()
"""The ``result_hash`` of a lookup that found nothing."""

COMMIT_REVISION_SETTING = "epistrel.commit_revision"
"""Transaction-local: the story's timeline revision once the operation committing in this
transaction has (set by ``Operation`` in its lock statement); change rows are stamped with it."""

CANON = "canon"
UTTERANCE_PREFIX = "utterance:"
BELIEF = "belief"
BELIEF_PREFIX = "belief:"
"""A belief holder's query key holder is ``belief:<holder_character_id>`` (#159): its change
rows are ``holder = 'belief'`` with the holder as ``speaker_id``."""

ChangeKind = Literal["add", "supersede", "close"]

OWNER_READING = "owner"
"""The ``QueryKey.reading`` of an owner lookup (#191, ``KeyedLookup.owned``): the owner's values,
apart from a canon read of the same predicate (which finds no fact)."""

INTERSECTION_ENABLED = True
"""Off only under ``epistrel.testing.faults.readset_intersection_disabled`` (the negative run
of S-ABSENT-FACT, which must then fail)."""


class ReadSetInconsistent(RuntimeError):
    """The same key looked up twice within one attempt answered differently: the turn read two
    states of the story, so its read set cannot say what it depended on."""


def result_hash(found: Iterable[tuple[str, datetime]]) -> str:
    """SHA-256 over the sorted ``(fact_id, tx_from)`` pairs; ``EMPTY_RESULT`` when empty."""
    pairs = sorted((str(i), t.isoformat()) for i, t in found)
    if not pairs:
        return EMPTY_RESULT
    return hashlib.sha256(json.dumps(pairs, separators=(",", ":")).encode()).hexdigest()


def literal_hash(literal: TypedLiteral) -> str:
    """A literal's canonical hash: numeric kinds by value (``40`` is ``40.0``), every other kind
    by kind, value and unit (``Proposition.object_key``)."""
    if literal.kind in NUMERIC_KINDS:
        key: list[Any] = ["number", float(literal.value)]
    else:
        key = [literal.kind.value, literal.value, literal.unit]
    return hashlib.sha256(json.dumps(key, separators=(",", ":")).encode()).hexdigest()


def holder_of(speaker_id: str | None) -> str:
    """``canon``, or ``utterance:<speaker_id>`` for an utterance holder (no wildcard holder)."""
    return CANON if speaker_id is None else f"{UTTERANCE_PREFIX}{speaker_id}"


# -- the read set ----------------------------------------------------------------------------


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class QueryKey(_Model):
    """One keyed lookup: what it asked and the hash of what it found.

    ``subjects`` is the ``same_as``-expanded subject set, sorted (``None``: any subject, ``*``);
    exactly one of ``object_id`` and ``literal`` or neither (``*``); ``valid_window`` the outer
    bounds ``[lo, hi)`` of the fetch window (``None`` open); ``holder`` ``canon``,
    ``utterance:<speaker_id>`` or ``belief:<holder_id>`` (#159); ``viewpoint`` the read's
    visibility filter."""

    subjects: tuple[str, ...] | None
    predicate_id: str
    object_id: str | None = None
    literal: dict[str, Any] | None = None
    holder: str = CANON
    viewpoint: str = OMNISCIENT
    valid_window: tuple[int | None, int | None] = (None, None)
    reading: str = "overlap"
    """How the window was read: ``every``/``any`` (true at one story-time, #133's readings) or
    ``overlap`` (any fact whose window may meet it); part of what the key asked."""
    symmetric: bool = False
    through: tuple[int, int, int, int] | None = None
    """The narrative bound the read was made through, as ``core.membership.Position.key()``
    (``(turn, slot_k, beat, step)``; ``None``: the corrected record now). #164's exposure frames
    read through the exposure position, and the read set is their proof (EXPOSURE-FRAME)."""
    result_hash: str = EMPTY_RESULT

    @model_validator(mode="after")
    def _shape(self) -> QueryKey:
        if self.object_id is not None and self.literal is not None:
            raise ValueError("a query key has one object: an entity, a literal or *")
        if self.subjects is not None:
            object.__setattr__(self, "subjects", tuple(sorted(set(self.subjects))))
        if self.holder != CANON and not self.holder.startswith((UTTERANCE_PREFIX, BELIEF_PREFIX)):
            raise ValueError(
                "a query key's holder is canon, utterance:<speaker_id> or belief:<holder_id>"
            )
        lo, hi = self.valid_window
        if lo is not None and hi is not None and lo >= hi:
            raise ValueError("a query key's window is [lo, hi) with lo < hi")
        return self

    def identity(self) -> tuple[Any, ...]:
        """What the key asked (everything but its result)."""
        return (
            self.subjects,
            self.predicate_id,
            self.object_id,
            json.dumps(self.literal, sort_keys=True) if self.literal is not None else None,
            self.holder,
            self.viewpoint,
            self.valid_window,
            self.reading,
            self.symmetric,
            self.through,
        )

    def view(self) -> dict[str, Any]:
        """The key as ``GET /operations/{id}`` shows it to an omniscient read (ids only)."""
        return {
            "subject": "*" if self.subjects is None else list(self.subjects),
            "predicate": self.predicate_id,
            "object": self.object_id
            if self.object_id is not None
            else (self.literal if self.literal is not None else "*"),
            "holder": self.holder,
            "window": list(self.valid_window),
            "result_hash": self.result_hash,
        }


class Retrieved(_Model):
    """A row read as generation context only (semantic retrieval): never keyed."""

    table: str
    id: str
    version: str


RebaseCheck = Callable[[AsyncConnection, "Operation"], Awaitable[bool]]
"""A deterministic re-check a structured turn's rebase runs under the story lock (#140's
verify, #144's permission checks): ``False`` regenerates. It also runs after an interpretive
configuration change (FR-CONC-16), under the new configuration."""

REBASE_CHECKS: list[RebaseCheck] = []
"""Run in registration order (``register_rebase_check``)."""


def register_rebase_check(check: RebaseCheck) -> RebaseCheck:
    if check not in REBASE_CHECKS:
        REBASE_CHECKS.append(check)
    return check


def remove_rebase_check(check: RebaseCheck) -> None:
    if check in REBASE_CHECKS:
        REBASE_CHECKS.remove(check)


async def run_rebase_checks(conn: AsyncConnection, op: Operation) -> bool:
    """Every ``REBASE_CHECKS`` entry on ``conn``; ``False`` at the first that fails."""
    for check in list(REBASE_CHECKS):
        if not await check(conn, op):
            return False
    return True


@dataclass
class StructuredReadSet:
    """A structured turn's read set (see the module docstring): the Lite members, plus the
    keys and retrieved rows of the current attempt."""

    lite: LiteReadSet = field(default_factory=LiteReadSet)
    max_keys: int = READSET_MAX_KEYS
    keys: dict[tuple[Any, ...], QueryKey] = field(default_factory=dict)
    retrieved: dict[tuple[str, str], Retrieved] = field(default_factory=dict)
    attempt: int = 0
    rebased_to: int | None = None

    keyed = True
    """Marks a ``KeyedReadSetSource`` for ``Operation``."""

    async def hashes(self, conn: AsyncConnection, story_id: str) -> ReadSet:
        return await self.lite.hashes(conn, story_id)

    def start_attempt(self) -> None:
        """A new attempt reads afresh: no key or retrieved row of the last one is kept."""
        self.keys.clear()
        self.retrieved.clear()
        self.attempt += 1
        self.rebased_to = None

    def checkpoint(self) -> Callable[[], None]:
        """#1126 (ADR-276): the keys, retrieved rows and rebase stamp as they are now; the
        callable puts them back. A commit attempt Postgres rolled back recorded the lookups its
        commit steps made against rows that are gone (a thunk minted with a new id on the
        retry hashes differently, ``ReadSetInconsistent``); unlike ``start_attempt`` this keeps
        what the attempt's generation read."""
        keys, retrieved, rebased_to = dict(self.keys), dict(self.retrieved), self.rebased_to

        def restore() -> None:
            self.keys.clear()
            self.keys.update(keys)
            self.retrieved.clear()
            self.retrieved.update(retrieved)
            self.rebased_to = rebased_to

        return restore

    @property
    def query_keys(self) -> list[QueryKey]:
        return list(self.keys.values())

    def record(self, key: QueryKey) -> QueryKey:
        """Add ``key`` (a repeat of an identical lookup dedupes to one entry)."""
        identity = key.identity()
        found = self.keys.get(identity)
        if found is not None:
            if found.result_hash != key.result_hash:
                raise ReadSetInconsistent(
                    "a lookup answered differently within one attempt of the turn"
                )
            return found
        if len(self.keys) >= self.max_keys:
            raise RevisionConflict(
                "the turn's read set holds more query keys than readset_max_keys",
                {"reason": "read_set_overflow", "keys": len(self.keys), "attempts": self.attempt},
            )
        self.keys[identity] = key
        return key

    def record_retrieved(self, table: str, row_id: str, version: str | datetime) -> None:
        stamp = version.isoformat() if isinstance(version, datetime) else str(version)
        self.retrieved[(table, row_id)] = Retrieved(table=table, id=row_id, version=stamp)

    def counts(self) -> dict[str, int]:
        return {"keys_count": len(self.keys), "retrieved_count": len(self.retrieved)}

    def document(self, lite: ReadSet | None) -> dict[str, Any]:
        """``operations.read_set`` of the turn: ``{lite, keys, retrieved}`` (and the revision
        the last rebase re-stamped it at)."""
        found: dict[str, Any] = {
            "lite": lite,
            "keys": [k.model_dump(mode="json") for k in self.keys.values()],
            "retrieved": [r.model_dump(mode="json") for r in self.retrieved.values()],
        }
        if self.rebased_to is not None:
            found["rebased_to"] = self.rebased_to
        return found

    async def touched(self, conn: AsyncConnection, story_id: str, base_revision: int) -> list[str]:
        return await touched_keys(conn, story_id, base_revision, self.query_keys)


def read_set_counts(document: Any) -> dict[str, int]:
    """``keys_count`` and ``retrieved_count`` of a stored read set (a Lite one has neither)."""
    if not isinstance(document, dict) or "keys" not in document:
        return {"keys_count": 0, "retrieved_count": 0}
    return {
        "keys_count": len(document.get("keys") or ()),
        "retrieved_count": len(document.get("retrieved") or ()),
    }


def stored_keys(document: Any) -> list[QueryKey]:
    if not isinstance(document, dict):
        return []
    return [QueryKey.model_validate(k) for k in document.get("keys") or ()]


# -- keyed lookups ---------------------------------------------------------------------------


def _bounds(
    story_time: int | None, window: tuple[int | None, int | None] | None
) -> tuple[int | None, int | None]:
    if window is not None:
        return window
    if story_time is not None:
        return (story_time, story_time + 1)
    return (None, None)


def _through_key(through: Through | None) -> tuple[int, int, int, int] | None:
    from epistrel.core.membership import bound_of

    return None if through is None else bound_of(through).key()


def _meets(a: tuple[int | None, int | None], b: tuple[int | None, int | None]) -> bool:
    """``[lo, hi)`` ranges that may share a minute (``None`` open)."""
    lo = [x for x in (a[0], b[0]) if x is not None]
    hi = [x for x in (a[1], b[1]) if x is not None]
    return not lo or not hi or max(lo) < min(hi)


def _object_matches(
    proposition: Proposition, object_id: str | None, literal: TypedLiteral | None
) -> bool:
    if object_id is None and literal is None:
        return True
    if object_id is not None:
        return proposition.object_id == object_id or object_id in (proposition.object_set or ())
    return (
        proposition.literal is not None
        and literal is not None
        and literal.equals(proposition.literal)
    )


class KeyedLookup:
    """The read path for verdict-bearing proposition queries: each lookup records its query key
    and the hash of its result in ``read_set`` (async, on the turn's connection)."""

    def __init__(self, conn: AsyncConnection, read_set: StructuredReadSet) -> None:
        self.conn = conn
        self.read_set = read_set
        self.memo: dict[Any, Any] = {}
        """Derived reads computed once per lookup (#171's ``identities_for`` per holder, and
        each viewpoint a canon read validated, #520)."""

    async def _registry(self, story_id: str, registry: Registry | None) -> Registry:
        """The caller's registry for ``story_id`` (the one it canonicalized with), else a read
        (#520: a check passes its own, so each keyed read does not load it again)."""
        from epistrel.core.propositions.registry import load

        if registry is not None and registry.story_id == story_id:
            return registry
        key = ("registry", story_id)
        if key not in self.memo:
            # #621: once per lookup (a ``turn_cache`` also shares it across the turn).
            self.memo[key] = await load(self.conn, story_id)
        found: Registry = self.memo[key]
        return found

    async def _viewpoint(self, story_id: str, viewpoint: str) -> None:
        """``canon.check_viewpoint``, once per (story, viewpoint) for this lookup (#520: the
        cast read it makes was repeated by every canon read of a check)."""
        from epistrel.core.canon import facts as canon

        key = ("viewpoint", story_id, viewpoint)
        if key not in self.memo:
            await canon.check_viewpoint(self.conn, story_id, viewpoint)
            self.memo[key] = True

    async def canon_at(
        self,
        story_id: str,
        *,
        predicate: str,
        subjects: str | Sequence[str] | None,
        object: str | TypedLiteral | None = None,
        story_time: int | None = None,
        window: tuple[int | None, int | None] | None = None,
        viewpoint: str = OMNISCIENT,
        reading: Reading = "every",
        through_position: Through | None = None,
        registry: Registry | None = None,
    ) -> list[Fact]:
        """The current canon facts of ``predicate`` for ``subjects`` (one id, a ``same_as``-
        expanded set, or ``None`` for any), with ``object`` (an entity id, a literal, or
        ``None`` for any), true at ``story_time`` (or overlapping ``window``, #140's widened
        fetch window; neither: at any time) as ``viewpoint`` may read them; the key and its
        result hash are recorded. Keys are canonicalized with the predicate's symmetric and
        inverse rules (#131): facts are stored in the canonical direction. ``registry``: the
        caller's, read when not given."""
        from epistrel.core.canon import facts as canon

        if story_time is not None and window is not None:
            raise ValueError("a keyed lookup takes a story time or a window, not both")
        subject_set = (
            None
            if subjects is None
            else (subjects,)
            if isinstance(subjects, str)
            else tuple(sorted(set(subjects)))
        )
        object_id = object if isinstance(object, str) else None
        literal = object if isinstance(object, TypedLiteral) else None
        found = (await self._registry(story_id, registry)).get(predicate)
        symmetric = bool(found is not None and found.symmetric)
        inverse_objects: tuple[str, ...] | None = None
        if found is not None and found.inverse_of is not None and literal is None:
            # (S, p⁻¹, o) is (o, p, S): read the canonical direction, the subjects becoming the
            # object filter (a key over several subjects, or any, keeps ``*`` as its object).
            predicate = found.inverse_of
            inverse_objects = subject_set
            subject_set = None if object_id is None else (object_id,)
            object_id = (
                inverse_objects[0] if inverse_objects and len(inverse_objects) == 1 else None
            )
        bounds = _bounds(story_time, window)
        # The window is read in the query (a superset of ``kept``'s, which still decides), so a
        # subject's long history is not fetched to be dropped (#520).
        overlap = bounds if story_time is None and bounds != (None, None) else None
        await self._viewpoint(story_id, viewpoint)
        rows = await canon.canon(
            self.conn,
            story_id,
            story_time=story_time,
            through_position=through_position,
            viewpoint=viewpoint,
            predicate=predicate,
            subject=subject_set[0] if subject_set and len(subject_set) == 1 else None,
            reading=reading,
            viewpoint_checked=True,
            overlapping=overlap,
        )
        if symmetric and subject_set is not None:
            rows += [
                r
                for r in await canon.canon(
                    self.conn,
                    story_id,
                    story_time=story_time,
                    through_position=through_position,
                    viewpoint=viewpoint,
                    predicate=predicate,
                    reading=reading,
                    viewpoint_checked=True,
                    overlapping=overlap,
                )
                if r.proposition.object_id in subject_set and r.subject_id not in subject_set
            ]

        def kept(fact: Fact) -> bool:
            p = fact.proposition
            if inverse_objects is not None and p.object_id not in inverse_objects:
                return False
            direct = (subject_set is None or fact.subject_id in subject_set) and _object_matches(
                p, object_id, literal
            )
            reverse = (
                symmetric
                and subject_set is not None
                and p.object_id in subject_set
                and (object_id is None or p.subject_id == object_id)
            )
            if not (direct or reverse):
                return False
            return story_time is not None or _meets((fact.valid_from, fact.valid_to), bounds)

        result = sorted({f.id: f for f in rows if kept(f)}.values(), key=lambda f: f.id)
        self.read_set.record(
            QueryKey(
                subjects=subject_set,
                predicate_id=predicate,
                object_id=object_id,
                literal=None if literal is None else literal.model_dump(mode="json"),
                holder=CANON,
                viewpoint=viewpoint,
                valid_window=bounds,
                reading=reading if story_time is not None else "overlap",
                symmetric=symmetric,
                through=_through_key(through_position),
                result_hash=result_hash((f.id, f.tx_from) for f in result),
            )
        )
        return result

    async def beliefs(
        self,
        story_id: str,
        *,
        holder: str,
        predicate: str,
        subjects: str | Sequence[str] | None,
        object: str | None = None,
        window: tuple[int | None, int | None] | None = None,
        through: Position | None = None,
        levels: Sequence[Any] | None = None,
        viewpoint: str = OMNISCIENT,
        registry: Registry | None = None,
    ) -> list[Belief]:
        """``holder``'s first-order beliefs (#159's ``partition``) of ``predicate`` for
        ``subjects`` (one id, a ``same_as``-expanded set, or ``None`` for any) with ``object``
        (an entity id, or ``None`` for any), whose valid-time may meet ``window``, held at
        ``through`` (``None``: now) at one of ``levels``; the key (holder
        ``belief:<holder>``) and its result hash are recorded, so a belief change of the holder
        that matches it touches the turn's read set. Canonicalized like ``canon_at`` (with the
        caller's ``registry`` when given)."""
        from epistrel.core.epistemic import partitions

        subject_set = (
            None
            if subjects is None
            else (subjects,)
            if isinstance(subjects, str)
            else tuple(sorted(set(subjects)))
        )
        object_id = object
        found = (await self._registry(story_id, registry)).get(predicate)
        symmetric = bool(found is not None and found.symmetric)
        inverse_objects: tuple[str, ...] | None = None
        if found is not None and found.inverse_of is not None:
            predicate = found.inverse_of
            inverse_objects = subject_set
            subject_set = None if object_id is None else (object_id,)
            object_id = (
                inverse_objects[0] if inverse_objects and len(inverse_objects) == 1 else None
            )
        bounds = _bounds(None, window)
        # The entities ``kept`` can match, read in the query (a superset: ``kept`` still
        # decides), so the holder's whole partition of the predicate is not fetched (#520).
        entities_: tuple[str, ...] | None = (
            subject_set
            if subject_set is not None
            else inverse_objects
            if inverse_objects is not None
            else None
            if object_id is None
            else (object_id,)
        )
        rows = await partitions.partition(
            self.conn,
            story_id,
            holder,
            through=through,
            predicate=predicate,
            levels=levels,
            entities_=entities_,
        )

        def kept(belief: Belief) -> bool:
            p = belief.proposition
            if inverse_objects is not None and p.object_id not in inverse_objects:
                return False
            direct = (subject_set is None or p.subject_id in subject_set) and _object_matches(
                p, object_id, None
            )
            reverse = (
                symmetric
                and subject_set is not None
                and p.object_id in subject_set
                and (object_id is None or p.subject_id == object_id)
            )
            if not (direct or reverse):
                return False
            return _meets((belief.valid_from, belief.valid_to), bounds)

        result = sorted((b for b in rows if kept(b)), key=lambda b: b.id)
        self.read_set.record(
            QueryKey(
                subjects=subject_set,
                predicate_id=predicate,
                object_id=object_id,
                holder=f"{BELIEF_PREFIX}{holder}",
                viewpoint=viewpoint,
                valid_window=bounds,
                symmetric=symmetric,
                through=_through_key(through),
                result_hash=result_hash((b.id, b.tx_from) for b in result),
            )
        )
        return result

    async def owned(
        self,
        story_id: str,
        predicate: str,
        subjects: Sequence[str] | None,
        through: Position | None,
        viewpoint: str = OMNISCIENT,
    ) -> list[OwnedValue]:
        """The owner's values of an owner-lookup ``predicate`` (#191: ``state_value``, a story
        State's fold, ``core.propositions.registry.owner_lookup``) for ``subjects`` (``None``:
        any) at narrative position ``through`` (``None``: now), as ``viewpoint`` may read them
        (a hidden State's value only ``omniscient``). The key is recorded with the
        hash of what was found (refs and values), holder ``canon``; the owner's tables are no
        part of the change index, so a changed value is caught by #140's rebase re-check, which
        re-reads it. An unregistered predicate answers nothing."""
        from epistrel.core.propositions.registry import owner_lookup

        hook = owner_lookup(predicate)
        if hook is None:
            return []
        found = await hook.read(self.conn, story_id, subjects, through, viewpoint)
        pairs = sorted(
            (
                v.ref,
                v.proposition.subject_id,
                None if v.proposition.literal is None else literal_hash(v.proposition.literal),
            )
            for v in found
        )
        digest = (
            EMPTY_RESULT
            if not pairs
            else hashlib.sha256(json.dumps(pairs, separators=(",", ":")).encode()).hexdigest()
        )
        self.read_set.record(
            QueryKey(
                subjects=None if subjects is None else tuple(subjects),
                predicate_id=predicate,
                holder=CANON,
                viewpoint=viewpoint,
                reading=OWNER_READING,
                through=_through_key(through),
                result_hash=digest,
            )
        )
        return found

    async def canon_rows(
        self,
        story_id: str,
        *,
        subject: str | None = None,
        object: str | None = None,
        predicate: str | None = None,
        ids: Sequence[str] | None = None,
        viewpoint: str = OMNISCIENT,
        through_position: Through | None = None,
        limit: int | None = None,
    ) -> list[Fact]:
        """The current canon facts (at any valid-time) with ``subject``, ``object``,
        ``predicate`` or ``ids`` (each only when given) as ``viewpoint`` may read them, up to
        ``limit``, each recorded as a retrieved row (``facts``, its ``tx_from``): the context a
        repair or an entailment call reads around a claim (#142's ``fact_neighborhood``),
        never keyed. Ordered by ``valid_from``, then id."""
        from epistrel.core.canon import facts as canon

        if ids is not None and not ids:
            return []
        rows = await canon.canon(
            self.conn,
            story_id,
            through_position=through_position,
            viewpoint=viewpoint,
            subject=subject,
            object=object,
            predicate=predicate,
            ids=ids,
            limit=limit,
        )
        for fact in rows:
            self.retrieved(CANON_TABLE, fact.id, fact.tx_from)
        return rows

    async def canon_links(
        self,
        story_id: str,
        *,
        subject: str | None = None,
        object: str | None = None,
        viewpoint: str = OMNISCIENT,
        through_position: Through | None = None,
    ) -> list[FactLink]:
        """``canon_rows``' read with ``subject`` or ``object`` (the same selection, order and
        retrieved rows), as lean ``FactLink``s: a neighborhood ranks every neighbor this way
        and decodes in full, through ``canon_rows(ids=...)``, only those it keeps (#470)."""
        from epistrel.core.canon import facts as canon

        await canon.check_viewpoint(self.conn, story_id, viewpoint)
        rows = await canon.canon_links(
            self.conn,
            story_id,
            through_position=through_position,
            viewpoint=viewpoint,
            subject=subject,
            object=object,
        )
        for link in rows:
            self.retrieved(CANON_TABLE, link.id, link.tx_from)
        return rows

    async def mentions(
        self,
        story_id: str,
        entity_ids: Sequence[str],
        *,
        through_position: Through | None = None,
    ) -> list[Mention]:
        """The current canon versions naming any of ``entity_ids`` (``canon.mentions``, one
        statement), each recorded as a retrieved row (``facts``, its ``tx_from``): what a lapse
        decision rests on (FR-VERIFY-16, #1160). A lapse decision is not keyed: it is
        revalidated at commit by its own rebase re-check (``core.resolution.lapse.recheck``),
        which recomputes it against current state."""
        from epistrel.core.canon import facts as canon

        rows = await canon.mentions(
            self.conn, story_id, entity_ids, through_position=through_position
        )
        for row in rows:
            self.retrieved(CANON_TABLE, row.id, row.tx_from)
        return rows

    async def restatements(
        self, story_id: str, entity_ids: Sequence[str], *, before_turn: int, since_turn: int = 0
    ) -> list[Restatement]:
        """The active committed turns before ``before_turn`` whose claims restated canon
        naming any of ``entity_ids`` (``core.resolution.restated``, one statement), each
        recorded as a retrieved row (``operations``, versioned by its membership): a mention
        that restarts a lapse window (FR-VERIFY-16, #1160), revalidated like ``mentions`` by
        ``core.resolution.lapse.recheck``."""
        from epistrel.core.resolution import restated

        rows = await restated.restatements(
            self.conn, story_id, entity_ids, before_turn=before_turn, since_turn=since_turn
        )
        for row in rows:
            self.retrieved(OPERATIONS_TABLE, row.operation_id, row.version)
        return rows

    def retrieved(self, table: str, row_id: str, version: str | datetime) -> None:
        """Record a row read as generation context only (semantic retrieval): not keyed."""
        self.read_set.record_retrieved(table, row_id, version)

    async def canon_context(
        self,
        story_id: str,
        *,
        subjects: Sequence[str],
        story_time: int,
        viewpoint: str = OMNISCIENT,
        through_position: Through | None = None,
        limit: int | None = None,
    ) -> list[Fact]:
        """The current canon facts about each of ``subjects`` true at ``story_time`` as
        ``viewpoint`` may read them (#133's ``canon_at``, its visibility filter included), up
        to ``limit`` per subject, each recorded as a retrieved row (``facts``, its ``tx_from``):
        canon a retrieval puts in a render's context (#141), never keyed. Ordered by subject
        as given, then fact id. #899: every subject in one statement (``canon_at_each``), so
        the count does not grow with the subjects (#451)."""
        from epistrel.core.canon import facts as canon

        found: dict[str, Fact] = {}
        each = await canon.canon_at_each(
            self.conn,
            story_id,
            subjects,
            story_time=story_time,
            through_position=through_position,
            viewpoint=viewpoint,
            limit=limit,
        )
        for rows in each.values():
            for fact in sorted(rows, key=lambda f: f.id):
                found.setdefault(fact.id, fact)
        for fact in found.values():
            self.retrieved(CANON_TABLE, fact.id, fact.tx_from)
        return list(found.values())

    # -- the structured projections (#137) as context ---------------------------------------

    async def profile(
        self,
        story_id: str,
        entity_id: str,
        *,
        as_of: int | None = None,
        viewpoint: str = OMNISCIENT,
    ) -> ProfileView:
        """``entity_id``'s standing profile (#137's ``profile_view``) as of turn ``as_of`` for
        ``viewpoint``, recorded as a retrieved row (``profile:<entity>``, versioned by the facts
        behind it): a turn's reads of the relationship and placement projections go through
        here (#141), as context, never keyed."""
        from epistrel.core.projections.structured import profile_view

        found = await profile_view(self.conn, story_id, entity_id, as_of=as_of, viewpoint=viewpoint)
        sources = [r.source_fact_id for r in found.relationships]
        sources += [] if found.placement is None else [found.placement.source_fact_id]
        sources += [i.source_fact_id for i in found.inventory]
        self.retrieved(PROFILE_TABLE, entity_id, _version_of(found.as_of, sources))
        return found

    async def profiles(
        self,
        story_id: str,
        entity_ids: Sequence[str],
        *,
        as_of: int | None = None,
        viewpoint: str = OMNISCIENT,
        among: Sequence[str] | None = None,
    ) -> list[ProfileView]:
        """The standing profiles of ``entity_ids`` (#137's ``profile_views``: each exactly what
        ``profile`` answers, or with ``among`` only the relationships among those people, #905),
        in their order, in a number of statements that does not grow with their number (#451).
        Each is recorded as ``profile`` records it (``profile:<entity>``, versioned by the facts
        behind it), as context, never keyed. An id that is not one of the story's entities is
        left out."""
        from epistrel.core.projections.structured import profile_views

        found = await profile_views(
            self.conn, story_id, entity_ids, as_of=as_of, viewpoint=viewpoint, among=among
        )
        views: list[ProfileView] = []
        for entity_id in dict.fromkeys(entity_ids):
            view = found.get(entity_id)
            if view is None:
                continue
            sources = [r.source_fact_id for r in view.relationships]
            sources += [] if view.placement is None else [view.placement.source_fact_id]
            sources += [i.source_fact_id for i in view.inventory]
            self.retrieved(PROFILE_TABLE, entity_id, _version_of(view.as_of, sources))
            views.append(view)
        return views

    async def relationships(
        self,
        story_id: str,
        entity_ids: Sequence[str],
        *,
        as_of: int | None = None,
        viewpoint: str = OMNISCIENT,
    ) -> dict[str, tuple[RelationshipView, ...]]:
        """Each of ``entity_ids``' relationships (#137's ``relationships_views``: what its
        ``profile`` answers as ``relationships``) as of turn ``as_of`` for ``viewpoint``, in a
        fixed number of statements whatever their number (#442). Each entity is recorded as a
        retrieved row (``relationships:<entity>``, versioned by the facts behind it), as
        context, never keyed."""
        from epistrel.core.projections.structured import relationships_views

        turn, found = await relationships_views(
            self.conn, story_id, entity_ids, as_of=as_of, viewpoint=viewpoint
        )
        for entity_id, views in found.items():
            sources = [v.source_fact_id for v in views]
            self.retrieved(RELATIONSHIPS_TABLE, entity_id, _version_of(turn, sources))
        return found

    async def relations_between(
        self,
        story_id: str,
        holder: str,
        other: str,
        *,
        projection: str,
        through_position: Through,
        story_time: int | None = None,
        viewpoint: str = OMNISCIENT,
        registry: Registry | None = None,
    ) -> list[tuple[Fact, str]]:
        """The current canon facts of the ``projection``-projecting predicates between
        ``holder`` and ``other`` (entity ids) written at or before ``through_position`` and
        open there, as ``viewpoint`` may read them, affirmed, true at ``story_time`` unless
        their predicate is ``permanent`` (#137's ``_current`` rule), each with its direction as
        ``holder`` sees it (``out``: ``holder`` is the subject, or the predicate is symmetric). The
        other end is the object or a member of a set object, as the projection reads it.
        #164's exposure frame reads trust's relationships here at the frame's full position
        (beat and step included) where the turn-granular projection cannot: one key per
        predicate and direction is recorded (``through`` the frame), an empty result
        included, so the frame's read set is the proof. ``registry``: the caller's, read when
        not given."""
        from epistrel.core.canon import facts as canon
        from epistrel.core.propositions.model import Polarity, TemporalKind

        found_registry = await self._registry(story_id, registry)
        wanted = [
            p
            for p in found_registry.predicates.values()
            if p.projection == projection and p.inverse_of is None
        ]
        if not wanted:
            return []
        ids = {p.id for p in wanted}
        await self._viewpoint(story_id, viewpoint)
        rows: dict[str, list[Fact]] = {"out": [], "in": []}
        for direction, (subject, object_id) in (
            ("out", (holder, other)),
            ("in", (other, holder)),
        ):
            for fact in await canon.canon(
                self.conn,
                story_id,
                through_position=through_position,
                viewpoint=viewpoint,
                subject=subject,
                member=object_id,
                viewpoint_checked=True,
            ):
                if fact.predicate_id in ids and _object_matches(fact.proposition, object_id, None):
                    rows[direction].append(fact)
        bounds = _bounds(story_time, None)
        found: list[tuple[Fact, str]] = []
        for predicate in sorted(wanted, key=lambda p: p.id):
            permanent = predicate.temporal_kind is TemporalKind.PERMANENT
            window = (None, None) if permanent else bounds

            def kept(fact: Fact, pid: str = predicate.id, window: Any = window) -> bool:
                return (
                    fact.predicate_id == pid
                    and fact.proposition.polarity is Polarity.AFFIRMED
                    and _meets((fact.valid_from, fact.valid_to), window)
                )

            out = [f for f in rows["out"] if kept(f)]
            back = [f for f in rows["in"] if kept(f)]
            directions = [("out", holder, other, out + back if predicate.symmetric else out)]
            if not predicate.symmetric:
                directions.append(("in", other, holder, back))
            for direction, subject, object_id, result in directions:
                result = sorted({f.id: f for f in result}.values(), key=lambda f: f.id)
                self.read_set.record(
                    QueryKey(
                        subjects=(subject,),
                        predicate_id=predicate.id,
                        object_id=object_id,
                        holder=CANON,
                        viewpoint=viewpoint,
                        valid_window=window,
                        reading="every" if window != (None, None) else "overlap",
                        symmetric=predicate.symmetric,
                        through=_through_key(through_position),
                        result_hash=result_hash((f.id, f.tx_from) for f in result),
                    )
                )
                found += [(f, direction) for f in result]
        return found

    async def scene(
        self,
        story_id: str,
        *,
        as_of: int | None = None,
        viewpoint: str = OMNISCIENT,
        actor: str | None = None,
        starting: bool = False,
    ) -> SceneView:
        """The scene (#137's ``scene_view``) as of turn ``as_of`` for ``viewpoint``, recorded
        as a retrieved row (``scene:<turn>``, versioned by its location and the entities
        present): a turn's reads of the scene projection go through here (#141). #1019:
        ``actor`` (an entity id) reads the scene at that entity's place (``scene_view``'s
        ``actor``), recorded as ``scene:<turn>:<actor>`` beside the player's. #1060:
        ``starting`` reads it as the next turn starts (``scene_view``'s), recorded with a
        ``:start`` suffix."""
        from epistrel.core.projections.structured import scene_view

        found = await scene_view(
            self.conn, story_id, as_of=as_of, viewpoint=viewpoint, actor=actor, starting=starting
        )
        members = [None if found.location is None else found.location.entity_id]
        members += [e.entity_id for e in found.present]
        row = str(found.turn) if actor is None else f"{found.turn}:{actor}"
        if starting:
            row += ":start"
        self.retrieved(SCENE_TABLE, row, _version_of(found.turn, members))
        return found


CANON_TABLE = "facts"
PROFILE_TABLE = "profile"
RELATIONSHIPS_TABLE = "relationships"
SCENE_TABLE = "scene"
OPERATIONS_TABLE = "operations"
"""The ``Retrieved.table`` names of a canon or projection read made as context through
``KeyedLookup``."""


def _version_of(turn: int, members: Iterable[str | None]) -> str:
    """A projection read's version: the turn it was read as of and what it rested on."""
    body = json.dumps([turn, [m or "" for m in members]], separators=(",", ":"))
    return hashlib.sha256(body.encode()).hexdigest()


# -- the change index ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Change:
    """One row of ``proposition_changes`` to write."""

    proposition: Proposition
    proposition_id: str | None
    change: ChangeKind
    valid_window: tuple[int | None, int | None]
    visibility: dict[str, Any]
    speaker_id: str | None = None
    holder: str | None = None
    """``canon``, ``utterance`` or ``belief`` (#159); ``None``: canon, or ``utterance`` when
    ``speaker_id`` is given."""

    def holder_kind(self) -> str:
        if self.holder is not None:
            return self.holder
        return CANON if self.speaker_id is None else "utterance"


async def _stamp(conn: AsyncConnection, story_id: str) -> Any:
    """The revision a change written now is stamped with (see ``record_change``). #620: read
    once per transaction inside an operation's commit, where ``COMMIT_REVISION_SETTING`` fixes
    it; outside one the story's next revision is read each time."""
    from epistrel.core import turn_memo

    key = ("readset.stamp", story_id)
    found = turn_memo.in_transaction(conn, key)
    if found is not turn_memo.MISSING:
        return found
    setting, following = (
        await conn.execute(
            select(
                func.nullif(func.current_setting(COMMIT_REVISION_SETTING, True), "").cast(
                    stories.c.timeline_revision.type
                ),
                stories.c.timeline_revision + 1,
            ).where(stories.c.id == story_id)
        )
    ).one_or_none() or (None, None)
    if setting is not None:
        turn_memo.put_in_transaction(conn, key, setting)
        return setting
    return following


async def record_change(
    conn: AsyncConnection, story_id: str, operation_id: str, changes: Sequence[Change]
) -> None:
    """Write ``changes`` to the change index in ``conn``'s transaction (the write's own), stamped
    with the revision the committing operation leaves (``COMMIT_REVISION_SETTING``; outside an
    ``Operation`` commit, the story's next revision). Asserted propositions only: #131's
    implications are never indexed. #150's utterance writes call it with ``speaker_id``."""
    if not changes:
        return
    stamped = await _stamp(conn, story_id)
    if stamped is None:
        return
    from epistrel.core import pending

    # #754: held when the commit batches its epistemic writes.
    await pending.execute(
        conn, _CHANGES_INSERT, change_rows(story_id, int(stamped), operation_id, changes)
    )


_CHANGES_INSERT = insert(proposition_changes)


def change_rows(
    story_id: str, revision: int, operation_id: str, changes: Sequence[Change]
) -> list[dict[str, Any]]:
    """The ``proposition_changes`` rows of ``changes``, stamped ``revision`` (``record_change``;
    the scale fixture's bulk builder writes the same rows, #490)."""
    return [
        {
            "id": new_ulid(),
            "story_id": story_id,
            "timeline_revision": revision,
            "proposition_id": c.proposition_id,
            "subject_id": c.proposition.subject_id,
            "predicate_id": c.proposition.predicate_id,
            "object_id": c.proposition.object_id,
            "literal_hash": None
            if c.proposition.literal is None
            else literal_hash(c.proposition.literal),
            "object_set": None
            if c.proposition.object_set is None
            else list(c.proposition.object_set),
            "holder": c.holder_kind(),
            "speaker_id": c.speaker_id,
            "visibility": c.visibility,
            "valid_window": Range(c.valid_window[0], c.valid_window[1], bounds="[)"),
            "change": c.change,
            "operation_id": operation_id,
        }
        for c in changes
    ]


async def record_fact_change(conn: AsyncConnection, change: FactChange) -> None:
    """The ``FACT_HOOKS`` writer (#133): a new version is ``supersede`` when it closed another,
    else ``add``; each closed version is a ``close``; each remainder an ``add``."""

    def row(fact: Fact, kind: ChangeKind) -> Change:
        return Change(
            proposition=fact.proposition,
            proposition_id=fact.proposition_id,
            change=kind,
            valid_window=(fact.valid_from, fact.valid_to),
            visibility=fact.visibility.document(),
        )

    fact = change.fact
    rows = [row(fact, "supersede" if change.superseded_ids else "add")]
    rows += [row(c, "close") for c in change.closed]
    rows += [row(r, "add") for r in change.remainders]
    await record_change(conn, change.story_id, change.operation_id, rows)


TOUCH_SQL = text(
    """
SELECT DISTINCT k.i
FROM jsonb_to_recordset(CAST(:keys AS jsonb)) AS k(
    i int, subjects jsonb, predicate_id text, object_id text, literal_hash text, holder text,
    speaker_id text, viewpoint text, lo bigint, hi bigint, sym boolean)
JOIN proposition_changes c
  ON c.story_id = :story_id
 AND c.timeline_revision > :base
 AND c.holder = k.holder
 AND c.speaker_id IS NOT DISTINCT FROM k.speaker_id
 AND c.valid_window && int8range(k.lo, k.hi, '[)')
 AND (k.viewpoint = 'omniscient'
      OR c.visibility->>'scope' IN ('objective', 'public')
      OR (c.visibility->>'scope' = 'characters'
          AND k.viewpoint LIKE 'character:%'
          AND (c.visibility->'characters') ? substr(k.viewpoint, 11)))
 AND (
      (c.predicate_id = k.predicate_id
       AND (
         ((k.subjects IS NULL OR k.subjects ? c.subject_id::text)
          AND ((k.object_id IS NULL AND k.literal_hash IS NULL)
               OR c.object_id = k.object_id
               OR k.object_id = ANY(CAST(c.object_set AS text[]))
               OR c.literal_hash = k.literal_hash))
         OR (k.sym AND k.subjects ? c.object_id::text
             AND (k.object_id IS NULL OR c.subject_id = k.object_id))))
      OR (c.predicate_id = '01JPRED0000000000000000001' AND k.subjects IS NOT NULL
          AND (k.subjects ? c.subject_id::text OR k.subjects ? c.object_id::text)))
ORDER BY k.i
"""
)
"""The intersection of a turn's keys with the changes since its base: one statement over the
``(story_id, timeline_revision)`` index (see the module docstring). The literals are
``OMNISCIENT``, ``CHARACTER_VIEWPOINT_PREFIX`` (10 characters, so a character id starts at 11) and
``SAME_AS`` (``tests/test_readset.py`` checks them)."""


def _key_rows(keys: Sequence[QueryKey]) -> list[dict[str, Any]]:
    rows = []
    for i, key in enumerate(keys):
        holder = CANON
        speaker = None
        for prefix, kind in ((UTTERANCE_PREFIX, "utterance"), (BELIEF_PREFIX, BELIEF)):
            if key.holder.startswith(prefix):
                holder, speaker = kind, key.holder.removeprefix(prefix)
        rows.append(
            {
                "i": i,
                "subjects": None if key.subjects is None else list(key.subjects),
                "predicate_id": key.predicate_id,
                "object_id": key.object_id,
                "literal_hash": None
                if key.literal is None
                else literal_hash(TypedLiteral.model_validate(key.literal)),
                "holder": holder,
                "speaker_id": speaker,
                "viewpoint": key.viewpoint,
                "lo": key.valid_window[0],
                "hi": key.valid_window[1],
                "sym": key.symmetric,
            }
        )
    return rows


async def touched_keys(
    conn: AsyncConnection, story_id: str, base_revision: int, keys: Sequence[QueryKey]
) -> list[str]:
    """``query_key:<n>`` for each key a change committed since ``base_revision`` matches (one
    query); empty when nothing matches or there are no keys."""
    if not keys or not INTERSECTION_ENABLED:
        return []
    found = await conn.scalars(
        TOUCH_SQL,
        {"keys": json.dumps(_key_rows(keys)), "story_id": story_id, "base": base_revision},
    )
    touched = [f"query_key:{i}" for i in found]
    logger.debug("read set of story %s: %d keys, %d touched", story_id, len(keys), len(touched))
    return touched


__all__ = [
    "BELIEF",
    "BELIEF_PREFIX",
    "CANON",
    "CANON_TABLE",
    "COMMIT_REVISION_SETTING",
    "EMPTY_RESULT",
    "KEYED_READERS",
    "OPERATIONS_TABLE",
    "PROFILE_TABLE",
    "READSET_MAX_KEYS",
    "REBASE_CHECKS",
    "RELATIONSHIPS_TABLE",
    "SCENE_TABLE",
    "Change",
    "KeyedLookup",
    "QueryKey",
    "ReadSetInconsistent",
    "RebaseCheck",
    "Retrieved",
    "StructuredReadSet",
    "change_rows",
    "holder_of",
    "literal_hash",
    "read_set_counts",
    "record_change",
    "record_fact_change",
    "register_rebase_check",
    "remove_rebase_check",
    "result_hash",
    "run_rebase_checks",
    "stored_keys",
    "touched_keys",
]
