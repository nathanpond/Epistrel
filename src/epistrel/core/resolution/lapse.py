"""Scene objects lapse by importance (FR-VERIFY-16; ADR-255; #1160).

A turn mints small objects for continuity ("the tray": ``core.verify.introduce``). They are
tracked while they matter, then **lapse**: they drop out of the turn's name index (and the
render's context), so a later "the tray" resolves to nothing and mints a fresh object, and the
old tray's facts no longer bind. Nothing is deleted (invariant 6): lapse is derived each time a
turn builds its index, from the story's current canon, its clock and its scene, so a rewind, a
swap or a fork sees each lapse as of its own timeline.

**What may lapse.** An entity a turn minted (``entities.minted``, written only by
``core.canon.canonize.introduce``) of kind ``item`` or ``other`` (``LAPSING_KINDS``) that is no
character and nothing makes important. **Important** (never lapses):

- **named**: its name is no description, i.e. it does not start with a determiner ("the",
  "a", a possessive pronoun…), or a later word is capitalized ("the Silver Chalice"), or it has
  an alias an author or a scenario gave it;
- **owned**: its name is a possessive ("Ada's ring"), or a current ``owns`` fact names it;
- **protected or secret**: a current fact naming it is ``author_locked`` or visible to fewer
  than everyone (``visibility.scope`` other than ``objective``/``public``);
- **an author's**: a current fact naming it is the author's or the scenario's (provenance
  ``author``/``seed``: an applied directive, an author edit), or a pending directive's parsed
  changes name it;
- **in a plot thread** (#1221, ADR-274): a salient open thunk in the timeline names it (its
  ``subject_id`` or ``object_id``; the promissory ledger's open threads, FR-COMMIT-7, that the
  render shows under ``## Open threads``). Once the thunk resolves or expires, the object's
  window applies again. A background (not salient) thunk keeps nothing.

Places, events, people and any entity no turn minted never lapse.

**When.** A candidate lapses at the first of:

- **the window**: its last mention (the latest current fact naming it, at the turn and beat it
  was written, or the latest active turn whose claims restated canon about it, a ``supported``
  verdict: ``core.resolution.restated``) is ``object_lapse_minutes`` (a story setting,
  default 60) or more story minutes before the turn, on the world clock (``TimeBasis.at``:
  the stand-in's ten minutes a turn when the clock is off). Each new mention restarts it;
- **the scene's end**: the scene's place as the turn starts is known and is not the place of
  the scene at the turn of its last mention (nobody present now is where it was last seen);
- **nothing names it**: no current fact names it (its claims were rewound, truncated or are
  not in this fork's history).

**Concurrency** (FR-CONC-4,16). The reads (the facts naming each candidate, through
``KeyedLookup.mentions``; the turns restating them, through ``KeyedLookup.restatements``; the
scenes, through ``KeyedLookup.scene``) are recorded in the turn's
read set as retrieved rows, and each decision is remembered with the read set. ``recheck`` (a
``REBASE_CHECKS`` entry) recomputes every decision the current attempt made against current
state, the current ``object_lapse_minutes`` included, and regenerates the turn when one
differs: a re-mention, an ownership fact or a window change landing while the turn ran.

This module reads canon only through ``KeyedLookup`` (it is a keyed reader). Nothing here calls
a model. Log lines carry counts only (invariant 3).
"""

from __future__ import annotations

import hashlib
import logging
import weakref
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import Text, cast, or_, select
from sqlalchemy.ext.asyncio import AsyncConnection

from epistrel.core.errors import InvalidRequest
from epistrel.core.readset import KeyedLookup, StructuredReadSet, register_rebase_check
from epistrel.core.resolution.entities import EntityEntry, EntityIndex
from epistrel.core.resolution.time import Position, TimeBasis, turn_of
from epistrel.core.settings_schema import DEFAULT_OBJECT_LAPSE_MINUTES, StorySettings
from epistrel.core.tables import stories
from epistrel.core.tables.directives import directives

if TYPE_CHECKING:
    from epistrel.core.canon.facts import Mention
    from epistrel.core.events.operation import Operation

log = logging.getLogger(__name__)

LAPSING_KINDS: frozenset[str] = frozenset({"item", "other"})
"""The kinds of minted entity that may lapse; a place or an event never does."""

DETERMINERS: frozenset[str] = frozenset(
    {
        "the", "a", "an", "some", "this", "that", "these", "those",
        "her", "his", "my", "your", "their", "its", "our",
    }
)  # fmt: skip
"""The words a minted description starts with; a name that starts otherwise is a name."""

NAMING_SOURCES: frozenset[str] = frozenset(
    {"catalog_alias", "name_override", "scenario_entity", "persona"}
)
"""Alias sources that name an entity (an author's or a scenario's), unlike a detected one."""

IMPORTANT_PROVENANCES: frozenset[str] = frozenset({"author", "seed"})
"""A fact of these provenances is the author's (an applied directive, an edit) or the
scenario's: the object it names matters to the story."""

OPEN_SCOPES: frozenset[str] = frozenset({"objective", "public"})
"""Visibility scopes every reader sees; any other scope is secret."""

PENDING_DIRECTIVES: tuple[str, ...] = ("steer_queued",)
"""Dispositions of a directive still pending (``core.tables.directives``)."""


def named(entry: EntityEntry) -> bool:
    """Whether ``entry``'s name is a name rather than a description (see the module
    docstring)."""
    if any(source in NAMING_SOURCES for _, source in entry.aliases):
        return True
    words = entry.canonical_name.split()
    if not words or words[0].casefold() not in DETERMINERS:
        return True
    return any(w[:1].isupper() for w in words[1:])


_POSSESSIVE = ("'s", "\u2019s", "s'", "s\u2019")


def owned_name(name: str) -> bool:
    """Whether ``name`` is a possessive ("Ada's ring", with a straight or a curly apostrophe)."""
    return any(w.casefold().endswith(_POSSESSIVE) for w in name.split()[:-1])


def candidates(index: EntityIndex) -> list[EntityEntry]:
    """The entries of ``index`` that may lapse: minted, of a lapsing kind, no character, not
    named and not owned by name. In id order."""
    return sorted(
        (
            e
            for e in index.entries.values()
            if e.minted
            and e.kind in LAPSING_KINDS
            and e.character_id is None
            and not named(e)
            and not owned_name(e.canonical_name)
        ),
        key=lambda e: e.id,
    )


def important(found: Iterable[Mention], owns: str) -> bool:
    """Whether a fact of ``found`` (the facts naming one object) makes it important: an
    ownership fact (``owns``, the predicate's id), a protected or secret fact, or the author's."""
    for fact in found:
        if fact.predicate_id == owns:
            return True
        if fact.author_locked or fact.scope not in OPEN_SCOPES:
            return True
        if fact.provenance in IMPORTANT_PROVENANCES:
            return True
    return False


def window_passed(last_minute: int, now_minute: int, minutes: int) -> bool:
    """Whether ``minutes`` story minutes or more passed from ``last_minute`` to ``now_minute``
    (a story clock that runs back, as after a rewind, passes nothing)."""
    return now_minute - last_minute >= minutes


def window_start(basis: TimeBasis, now_minute: int, minutes: int, turn: int) -> int:
    """The first turn before ``turn`` whose start is still inside the window (fewer than
    ``minutes`` story minutes before ``now_minute``), or ``turn`` when none is. The active
    timeline's clock does not run back, so a binary search finds it."""
    low, high = 0, turn
    while low < high:
        mid = (low + high) // 2
        if window_passed(basis.at((mid, 0)), now_minute, minutes):
            low = mid + 1
        else:
            high = mid
    return low


def scene_ended(last_place: str | None, current_place: str | None) -> bool:
    """Whether the scene its object was last mentioned in has ended: both places are known and
    differ."""
    return last_place is not None and current_place is not None and last_place != current_place


def last_mention(found: Sequence[Mention], restated: int | None = None) -> tuple[int, int] | None:
    """The latest ``(turn, beat)`` of ``found`` (a version written outside a turn reads as
    turn 0) and of ``restated`` (the latest turn whose claims restated canon about the object,
    read as its first beat: a verdict records no beat), or ``None`` when no current fact names
    the object (a restatement of a fact no longer current does not keep it)."""
    if not found:
        return None
    latest = max((f.narrative_turn or 0, f.beat or 0) for f in found)
    return latest if restated is None else max(latest, (restated, 0))


@dataclass(frozen=True, slots=True)
class _Decided:
    attempt: int
    story_id: str
    position: tuple[int, int]
    digest: str


_DECIDED: dict[int, tuple[weakref.ref[StructuredReadSet], list[_Decided]]] = {}


def _digest(lapsed: Iterable[str]) -> str:
    return hashlib.sha256(",".join(sorted(lapsed)).encode()).hexdigest()


def _remember(read_set: StructuredReadSet, decided: _Decided) -> None:
    key = id(read_set)
    entry = _DECIDED.get(key)
    if entry is None or entry[0]() is not read_set:
        entry = (weakref.ref(read_set, lambda _: _DECIDED.pop(key, None)), [])
        _DECIDED[key] = entry
    entry[1].append(decided)


def recorded(read_set: StructuredReadSet) -> list[_Decided]:
    """The lapse decisions the read set's current attempt made."""
    entry = _DECIDED.get(id(read_set))
    if entry is None or entry[0]() is not read_set:
        return []
    return [d for d in entry[1] if d.attempt == read_set.attempt]


async def lapse_minutes(conn: AsyncConnection, story_id: str) -> int:
    """The story's ``object_lapse_minutes`` (60 for a story without it)."""
    document = await conn.scalar(select(stories.c.settings).where(stories.c.id == story_id))
    if document is None:
        return DEFAULT_OBJECT_LAPSE_MINUTES
    return StorySettings.from_row(document).object_lapse_minutes


async def _directed(conn: AsyncConnection, story_id: str, ids: Sequence[str]) -> set[str]:
    """The ids of ``ids`` a pending (queued, not yet consumed) directive's parsed changes name."""
    rows = await conn.scalars(
        select(cast(directives.c.changes, Text)).where(
            directives.c.story_id == story_id,
            directives.c.disposition.in_(PENDING_DIRECTIVES),
            directives.c.consumed_by_operation_id.is_(None),
        )
    )
    texts = list(rows)
    return {i for i in ids if any(i in t for t in texts)}


async def _threaded(conn: AsyncConnection, story_id: str, ids: Sequence[str]) -> set[str]:
    """#1221 (ADR-274): the ids a plot thread names, of the threads naming one of ``ids``: a
    salient thunk in the timeline and effectively open (as ``core.commit.threads`` lists them),
    with one of ``ids`` as its subject or object. Lapse is decided at the head turn, so every
    thread in the timeline was raised before it: no position bound is needed. #1229 item 5
    (ADR-275): every such thread counts, though the render lists at most
    ``threads.MAX_THREADS``, and whether or not commitment is on; both err toward keeping."""
    from epistrel.core.commit.lifecycle import open_clause
    from epistrel.core.tables.commitments import thunks

    t = thunks.alias("t")
    rows = await conn.execute(
        select(t.c.subject_id, t.c.object_id).where(
            t.c.story_id == story_id,
            t.c.salient.is_(True),
            open_clause(t),
            or_(t.c.subject_id.in_(ids), t.c.object_id.in_(ids)),
        )
    )
    return {str(i) for r in rows for i in (r.subject_id, r.object_id) if i is not None}


async def _place(lookup: KeyedLookup, story_id: str, as_of: int, *, starting: bool) -> str | None:
    try:
        scene = await lookup.scene(story_id, as_of=as_of, starting=starting)
    except InvalidRequest:  # no scene projection yet: no place known
        return None
    return None if scene.location is None else scene.location.entity_id


async def lapsed(
    conn: AsyncConnection,
    story_id: str,
    index: EntityIndex,
    *,
    position: Position,
    lookup: KeyedLookup,
    basis: TimeBasis | None = None,
    minutes: int | None = None,
) -> frozenset[str]:
    """The ids of ``index``'s minted objects that have lapsed at ``position`` (a turn, or
    ``(turn, beat)``), the turn the index is for (see the module docstring). The reads are
    recorded in ``lookup``'s read set, and so is the decision (``recheck``)."""
    from epistrel.core.propositions.vocabulary import OWNS
    from epistrel.core.resolution.context import load_time_basis

    found = candidates(index)
    turn = turn_of(position)
    if not found:
        return frozenset()
    ids = [e.id for e in found]
    minutes = minutes if minutes is not None else await lapse_minutes(conn, story_id)
    basis = basis or await load_time_basis(conn, story_id)
    rows = await lookup.mentions(story_id, ids, through_position=(turn, 0))
    by_entity: dict[str, list[Mention]] = {i: [] for i in ids}
    for row in rows:
        for name in row.names:
            by_entity.setdefault(name, []).append(row)
    directed = await _directed(conn, story_id, ids) | await _threaded(conn, story_id, ids)
    now = basis.at((turn, 0))
    # A restatement matters only for an object some current fact still names, and only if it is
    # later than that fact and inside the window: the scan starts at the earliest such turn.
    open_ids = [
        e
        for e in ids
        if by_entity.get(e) and e not in directed and not important(by_entity[e], OWNS)
    ]
    restated: dict[str, int] = {}
    if open_ids:
        since = max(
            min(turn_of(last_mention(by_entity[e]) or (0, 0)) for e in open_ids),
            window_start(basis, now, minutes, turn),
        )
        for again in await lookup.restatements(
            story_id, open_ids, before_turn=turn, since_turn=since
        ):
            for name in again.names:
                restated[name] = max(restated.get(name, 0), again.narrative_turn)
    out: set[str] = set()
    pending: dict[str, int] = {}
    for entity in ids:
        mentions = by_entity.get(entity, [])
        if entity in directed or important(mentions, OWNS):
            continue
        last = last_mention(mentions, restated.get(entity))
        if last is None or window_passed(basis.at(last), now, minutes):
            out.add(entity)
        else:
            pending[entity] = last[0]
    if pending:
        current = await _place(lookup, story_id, max(turn - 1, 0), starting=turn > 0)
        if current is not None:
            places: dict[int, str | None] = {}
            for entity, at in sorted(pending.items()):
                if at not in places:
                    places[at] = await _place(lookup, story_id, max(at, 0), starting=False)
                if scene_ended(places[at], current):
                    out.add(entity)
    result = frozenset(out)
    _remember(
        lookup.read_set,
        _Decided(lookup.read_set.attempt, story_id, (turn, 0), _digest(result)),
    )
    log.debug("lapse: %d candidates, %d lapsed", len(ids), len(result))
    return result


def without(index: EntityIndex, gone: Iterable[str]) -> EntityIndex:
    """``index`` without the entries ``gone`` names (the same index when it names none)."""
    drop = set(gone)
    if not drop & set(index.entries):
        return index
    return EntityIndex(e for i, e in index.entries.items() if i not in drop)


async def current_index(
    conn: AsyncConnection,
    story_id: str,
    index: EntityIndex,
    *,
    position: Position,
    lookup: KeyedLookup,
    basis: TimeBasis | None = None,
) -> EntityIndex:
    """``index`` as a turn at ``position`` resolves names against: its lapsed objects left out
    (``lapsed``)."""
    gone = await lapsed(conn, story_id, index, position=position, lookup=lookup, basis=basis)
    return without(index, gone)


async def recheck(conn: AsyncConnection, op: Operation) -> bool:
    """The rebase re-check (``core.readset.REBASE_CHECKS``): every lapse decision the turn's
    current attempt made, recomputed against current state (its canon, scene, clock and
    ``object_lapse_minutes``); ``False`` (regenerate) when one differs."""
    from epistrel.core.resolution.context import load_index

    source = op.read_set_source
    if not isinstance(source, StructuredReadSet):
        return True
    wanted: dict[tuple[str, tuple[int, int]], set[str]] = {}
    for decided in recorded(source):
        wanted.setdefault((decided.story_id, decided.position), set()).add(decided.digest)
    if not wanted:
        return True
    scratch = StructuredReadSet()
    lookup = KeyedLookup(conn, scratch)
    indexes: dict[str, EntityIndex] = {}
    for (story_id, position), digests in wanted.items():
        if story_id not in indexes:
            indexes[story_id] = await load_index(conn, story_id)
        again = await lapsed(conn, story_id, indexes[story_id], position=position, lookup=lookup)
        if digests != {_digest(again)}:
            log.debug("rebase re-check: a lapse decision changed")
            return False
    return True


register_rebase_check(recheck)


__all__ = [
    "DETERMINERS",
    "LAPSING_KINDS",
    "candidates",
    "current_index",
    "important",
    "lapse_minutes",
    "lapsed",
    "last_mention",
    "named",
    "owned_name",
    "recheck",
    "recorded",
    "scene_ended",
    "window_passed",
    "window_start",
    "without",
]
