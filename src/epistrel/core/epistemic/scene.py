"""The authoritative scene perception routing reads (FR-TURN-10; #161).

``load_scene_state(conn, story_id, turn)`` answers ``core.epistemic.perception.SceneState`` as
of the start of narrative turn ``turn`` (``turn_moves`` the placement changes the turn's own
beats committed, by beat), from authoritative state only, never from a consumer's roster:

- **placements**: #137's ``placement`` projection, the latest current row of each character's
  entity at a location written before the turn (``through`` the turn's start; valid at its
  story-time, ``story_time_at``); a row the turn itself wrote is a move at its ``since_beat``,
  and a row the turn's own negated ``located_at`` closed with no new placement is an exit with no
  destination (unplaced, ``None``) at the negation's beat (#175, carried from #161);
- **the topology**: canon's current ``located_in`` (containment) and ``adjacent_to`` (adjacency,
  with its ``barrier`` qualifier, ``door_open`` when none is declared; the latest declaration of a
  pair is its barrier) facts, and **the channels**: current ``on_channel`` facts, each a
  participant and a channel token. These are read through ``core.readset.KeyedLookup`` (keyed in
  the caller's read set when one is given), since the epistemic model never reads ``facts``
  itself (FR-EPI-1);
- the story's characters, the languages each understands (``characters.languages``; ``NULL``:
  every language) and its places (``place`` entities), and the scene's location: the player
  character's;
- **consciousness** (#200, FR-CLOCK-15): who canon's current ``unconscious`` facts hold asleep or
  passed out at the turn's start (``SceneState.unconscious``), which routing honors.

**Perception gaps** (#200): ``perception_gaps`` answers the spans in which a character perceived
no time passing (canon holds it unconscious, or, once placed at all, it is placed nowhere), which
``core.world_clock.time_belief`` leaves out of the time a character perceives;
``unconscious_kinds`` gives claim detection the state a waking ends. Only this module and
``core.epistemic.perception`` name the ``unconscious`` predicate
(``check-perception-authority``).

The stored scene is omniscient: a ``latent`` placement counts, since routing is authoritative.

**The turn's present set** (#1019, FR-MULTI-9; ``present_for``, read by ``present_at_turn``):
the characters placed at the **turn actor's** place as the turn starts (#137's placement row,
else a ``present_at`` fact on the actor), read through ``KeyedLookup.scene`` with the actor as
its anchor. The whole cast counts as present only in a story where no character has a
placement at all (``core.projections.structured.story_placed``: a placement row or a
``present_at`` fact, the player's and a benched character's included); an actor with no place
in a placed story has no one else present. A sequestered benched character is never present
(#831), a ``present``-benched one is (#832). Reactive narration (FR-MULTI-9) and the
toward-another-character permission (#979) read it; the ``## Scene`` card keeps the player's
scene.
"""

from __future__ import annotations

import weakref
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection

if TYPE_CHECKING:
    from epistrel.core.events import Operation

from epistrel.core.bench import absent_from_scene
from epistrel.core.epistemic.perception import (
    CO_LOCATION,
    FULL,
    NONE,
    Level,
    RouteBeat,
    SceneState,
    pair,
    turn_audience,
    with_declared,
)
from epistrel.core.input_versions import register_version_reader
from epistrel.core.profiles.capabilities import level_at_least, module_on
from epistrel.core.profiles.effective import effective_configuration
from epistrel.core.profiles.schema import ProfileSettings
from epistrel.core.projections.structured import SceneView, covers, story_placed, through
from epistrel.core.propositions.vocabulary import (
    ADJACENT_TO,
    BARRIERS,
    DEFAULT_BARRIER,
    LOCATED_AT,
    LOCATED_IN,
    ON_CHANNEL,
    UNCONSCIOUS,
)
from epistrel.core.readset import KeyedLookup, StructuredReadSet, register_rebase_check
from epistrel.core.tables import characters, entities, placement, story_heads

PARTITIONS_MODULE = "partitions"
PERCEPTION_MODULE = "perception"


def level_of(settings: ProfileSettings) -> Level:
    """The perception level routing runs at under ``settings``: ``co_location`` or ``full``
    only with per-character partitions on and that level delivered; ``none`` otherwise (every
    M4 profile: nothing is routed, #129)."""
    if not module_on(settings, PARTITIONS_MODULE):
        return NONE
    if level_at_least(settings, PERCEPTION_MODULE, FULL):
        return FULL
    if level_at_least(settings, PERCEPTION_MODULE, CO_LOCATION):
        return CO_LOCATION
    return NONE


async def current_level(conn: AsyncConnection, story_id: str) -> Level:
    """The story's perception level under its effective configuration now (a commit reads it
    under the story lock, so a level changed mid-turn routes under the new one: FR-CONC-16)."""
    found = await effective_configuration(conn, story_id, validate=False)
    return level_of(found.settings)


PERCEPTION_INPUT = "perception_level"
"""#214 (FR-CONC-15, docs/04 S-CONFIG-RACE): a background job's input ``perception_level:<story
id>``, versioned by the story's perception level (``current_level``). A job that derives
visibility from the routing rules (``consolidation``) declares it, so a visibility-rule change
while it runs drops its output and requeues it; the rerun recomputes under the new rules."""


async def _level_version(conn: AsyncConnection, story_id: str) -> str | None:
    from epistrel.core.errors import StoryNotFound

    try:
        return await current_level(conn, story_id)
    except StoryNotFound:
        return None


register_version_reader(PERCEPTION_INPUT, _level_version)


START_SLOT = 32_767
"""Every inter-turn slot after the previous turn: a turn's start is ``(turn - 1, START_SLOT)``."""

Moves = Mapping[int, tuple[tuple[str, str | None], ...]]


def _since(row: Mapping[str, Any]) -> tuple[int, int, int, str]:
    turn = row["since_turn"]
    return (
        -1 if turn is None else int(turn),
        int(row["since_slot"] or 0),
        int(row["since_beat"] or 0),
        str(row["source_fact_id"]),
    )


async def _cast(conn: AsyncConnection, story_id: str) -> tuple[dict[str, str], dict[str, Any]]:
    """The story's characters by entity id, and their rows by character id."""
    found = await conn.execute(
        select(
            characters.c.id,
            characters.c.is_player,
            characters.c.ordinal,
            characters.c.languages,
            entities.c.id.label("entity_id"),
        )
        .select_from(characters.outerjoin(entities, entities.c.character_id == characters.c.id))
        .where(characters.c.story_id == story_id)
        .order_by(characters.c.ordinal)
    )
    by_entity: dict[str, str] = {}
    rows: dict[str, Any] = {}
    for row in found:
        rows[str(row.id)] = row
        if row.entity_id is not None:
            by_entity[str(row.entity_id)] = str(row.id)
    return by_entity, rows


async def load_scene(
    conn: AsyncConnection,
    story_id: str,
    turn: int,
    *,
    read_set: StructuredReadSet | None = None,
) -> tuple[SceneState, Moves]:
    """The scene at the start of ``turn`` and the moves the turn's own beats committed (see
    the module docstring)."""
    from epistrel.core import world_clock  # here: the clock reads States, which import this
    from epistrel.core.membership import Position

    by_entity, cast = await _cast(conn, story_id)
    # #831 (FR-MULTI-13): a sequestered benched character is out of the scene: not placed, on
    # no channel, never a perceiver.
    absent = await absent_from_scene(conn, story_id, turn)
    if absent:
        by_entity = {e: c for e, c in by_entity.items() if c not in absent}
        cast = {c: row for c, row in cast.items() if c not in absent}
    now = await world_clock.story_time_at(conn, story_id, Position(turn))
    start = (turn - 1, START_SLOT)
    rows = [
        dict(r._mapping)
        for r in await conn.execute(
            select(placement).where(
                placement.c.story_id == story_id,
                placement.c.location_id.is_not(None),
                placement.c.entity_id.in_(list(by_entity)),
            )
        )
    ]
    current: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if through(row, start) and covers(row, now):
            held = current.get(str(row["entity_id"]))
            if held is None or _since(row) > _since(held):
                current[str(row["entity_id"])] = row
    placements = {by_entity[e]: str(r["location_id"]) for e, r in current.items()}
    moves: dict[int, list[tuple[str, str | None]]] = defaultdict(list)
    # #518: what is left of a placement the turn closed (its piece before a fluent change,
    # ``core.canon.facts``' remainder: the same entity, place and start) is no move.
    kept = {
        (r["entity_id"], r["location_id"], r["valid_from"])
        for r in rows
        if r["closed_turn"] == turn and not r["closed_slot"]
    }
    for row in sorted(rows, key=_since):
        if (row["entity_id"], row["location_id"], row["valid_from"]) in kept:
            continue
        if row["since_turn"] == turn and not row["since_slot"] and row["closed_by_fact_id"] is None:
            moves[int(row["since_beat"] or 0)].append(
                (by_entity[str(row["entity_id"])], str(row["location_id"]))
            )
    lookup = KeyedLookup(conn, read_set if read_set is not None else StructuredReadSet())
    position = (turn, 0)
    # #175 (from #161): a character the turn's own negated ``located_at`` closed with no new
    # placement left mid-turn with no destination: unplaced from the closing beat's next beat.
    moved_to = {str(r["source_fact_id"]) for r in rows if r["since_turn"] == turn}
    exits = {
        str(r["closed_by_fact_id"]): by_entity[str(r["entity_id"])]
        for r in rows
        if r["closed_turn"] == turn
        and not r["closed_slot"]
        and r["closed_by_fact_id"] is not None
        and str(r["closed_by_fact_id"]) not in moved_to
    }
    if exits:
        entity_of = {c: e for e, c in by_entity.items()}
        closers = await lookup.canon_at(
            story_id,
            predicate=LOCATED_AT,
            subjects=sorted({entity_of[c] for c in exits.values() if c in entity_of}),
            through_position=position,
        )
        for fact in sorted(closers, key=lambda f: (f.beat or 0, str(f.id))):
            who = exits.get(str(fact.id))
            if who is not None and fact.narrative_turn == turn:
                moves[int(fact.beat or 0)].append((who, None))

    async def current_facts(predicate: str) -> list[Any]:
        found = await lookup.canon_at(
            story_id,
            predicate=predicate,
            subjects=None,
            story_time=now,
            through_position=position,
        )
        return [f for f in found if f.proposition.polarity.value == "affirmed"]

    containment: dict[str, list[str]] = defaultdict(list)
    for fact in await current_facts(LOCATED_IN):
        if fact.proposition.object_id is not None:
            containment[str(fact.subject_id)].append(str(fact.proposition.object_id))
    adjacency: dict[tuple[str, str], tuple[Any, str]] = {}
    for fact in await current_facts(ADJACENT_TO):
        other = fact.proposition.object_id
        if other is None:
            continue
        barrier = str(fact.proposition.qualifiers.get("barrier") or DEFAULT_BARRIER)
        if barrier not in BARRIERS:
            barrier = DEFAULT_BARRIER
        key = pair(str(fact.subject_id), str(other))
        order = (fact.narrative_turn or 0, fact.slot_k or 0, fact.beat or 0, str(fact.id))
        declared = adjacency.get(key)
        if declared is None or order > declared[0]:
            adjacency[key] = (order, barrier)
    channels: dict[str, set[str]] = defaultdict(set)
    for fact in await current_facts(ON_CHANNEL):
        literal = fact.proposition.literal
        member = by_entity.get(str(fact.subject_id), str(fact.subject_id))
        if literal is not None and member in cast:
            channels[str(literal.value)].add(member)
    places = frozenset(
        str(p)
        for p in await conn.scalars(
            select(entities.c.id).where(entities.c.story_id == story_id, entities.c.kind == "place")
        )
    )
    player = next((c for c, row in cast.items() if row.is_player), None)
    languages = {
        c: frozenset(str(code).casefold() for code in row.languages)
        for c, row in cast.items()
        if row.languages is not None
    }
    # #200 (FR-CLOCK-15): who canon holds unconscious at the turn's start.
    unconscious = frozenset(
        by_entity.get(str(f.subject_id), str(f.subject_id))
        for f in await current_facts(UNCONSCIOUS)
    )
    scene = SceneState(
        location=placements.get(player) if player is not None else None,
        placements=placements,
        containment={k: tuple(dict.fromkeys(v)) for k, v in containment.items()},
        adjacency={k: barrier for k, (_, barrier) in adjacency.items()},
        channels={k: frozenset(v) for k, v in channels.items()},
        languages=languages,
        characters=frozenset(cast),
        places=places,
        unconscious=unconscious & frozenset(cast),
        entity_of={c: e for e, c in by_entity.items()},
        absent=absent,
    )
    return scene, {beat: tuple(found) for beat, found in moves.items()}


async def load_scene_state(
    conn: AsyncConnection,
    story_id: str,
    turn: int,
    *,
    read_set: StructuredReadSet | None = None,
) -> SceneState:
    """The scene at the start of ``turn`` (``load_scene`` without the turn's moves)."""
    scene, _ = await load_scene(conn, story_id, turn, read_set=read_set)
    return scene


# -- a character's perception gaps (#200) ----------------------------------------------------------

Span = tuple[int, int]
"""A half-open span of story-minutes."""


def _merged(spans: Iterable[tuple[int, int]]) -> list[Span]:
    found: list[list[int]] = []
    for lo, hi in sorted(s for s in spans if s[0] < s[1]):
        if found and lo <= found[-1][1]:
            found[-1][1] = max(found[-1][1], hi)
        else:
            found.append([lo, hi])
    return [(a, b) for a, b in found]


async def _entity_of(conn: AsyncConnection, story_id: str, character_id: str) -> str | None:
    found = await conn.scalar(
        select(entities.c.id).where(
            entities.c.story_id == story_id, entities.c.character_id == character_id
        )
    )
    return None if found is None else str(found)


async def unconscious_spans(
    conn: AsyncConnection,
    story_id: str,
    character_id: str,
    *,
    read_set: StructuredReadSet | None = None,
) -> list[tuple[int, int | None, str | None]]:
    """#200 (FR-CLOCK-15): the story-minute spans canon holds ``character_id`` unconscious, as
    the story stands: ``(start, end, kind)``, ``end`` ``None`` while it still holds. Read through
    ``KeyedLookup`` (the epistemic model never reads ``facts`` itself)."""
    entity = await _entity_of(conn, story_id, character_id)
    lookup = KeyedLookup(conn, read_set if read_set is not None else StructuredReadSet())
    found = await lookup.canon_at(
        story_id, predicate=UNCONSCIOUS, subjects=[entity or character_id]
    )
    spans: list[tuple[int, int | None, str | None]] = []
    for fact in found:
        p = fact.proposition
        if p.polarity.value != "affirmed":
            continue
        lo, hi = p.valid_time.possible()
        if lo is None:
            continue
        kind = p.qualifiers.get("kind")
        spans.append(
            (int(lo), None if hi is None else int(hi), None if kind is None else str(kind))
        )
    return sorted(spans, key=lambda s: s[0])


HEAD_ROW = (2**31 - 1, 0)
"""A ``(turn, slot)`` past every turn: a projection row "as the story stands"."""


async def _placed_spans(
    conn: AsyncConnection, story_id: str, character_id: str
) -> list[tuple[int | None, int | None]] | None:
    """The story-minute spans #137's placement projection places ``character_id`` somewhere,
    as the story stands; ``None``: never placed (the story does not track where it is)."""
    entity = await _entity_of(conn, story_id, character_id)
    if entity is None:
        return None
    rows = [
        dict(r._mapping)
        for r in await conn.execute(
            select(placement).where(
                placement.c.story_id == story_id,
                placement.c.entity_id == entity,
                placement.c.location_id.is_not(None),
            )
        )
    ]
    kept = [r for r in rows if through(r, HEAD_ROW)]
    if not kept:
        return None
    return [(r["valid_from"], r["valid_to"]) for r in kept]


async def perception_gaps(
    conn: AsyncConnection,
    story_id: str,
    character_id: str,
    start: int,
    end: int,
    *,
    read_set: StructuredReadSet | None = None,
) -> list[Span]:
    """#200 (FR-CLOCK-15): the spans of ``[start, end)`` (story-minutes) in which
    ``character_id`` perceived no time passing: while canon holds it unconscious, and, once the
    placement projection places it at all, while it is placed nowhere (absent: #175's unplaced
    character). Merged, in order."""
    if end <= start:
        return []
    gaps: list[Span] = []
    for lo, hi, _ in await unconscious_spans(conn, story_id, character_id, read_set=read_set):
        a, b = max(lo, start), min(end if hi is None else hi, end)
        if a < b:
            gaps.append((a, b))
    placed = await _placed_spans(conn, story_id, character_id)
    if placed:
        first = min((lo for lo, _ in placed if lo is not None), default=None)
        present = _merged(
            (start if lo is None else max(lo, start), end if hi is None else min(hi, end))
            for lo, hi in placed
        )
        cursor = start if first is None else max(start, first)
        for lo, hi in present:
            if lo > cursor:
                gaps.append((cursor, lo))
            cursor = max(cursor, hi)
        if cursor < end:
            gaps.append((cursor, end))
    return _merged(gaps)


async def arrived_at(
    conn: AsyncConnection, story_id: str, character_id: str, now: int
) -> int | None:
    """#200: the story-minute ``character_id``'s current placement started (its scene's start
    for it); ``None`` when no placement with a known start covers ``now``."""
    starts = [
        lo
        for lo, hi in await _placed_spans(conn, story_id, character_id) or ()
        if lo is not None and lo <= now and (hi is None or now < hi)
    ]
    return max(starts) if starts else None


async def unconscious_kinds(
    conn: AsyncConnection,
    story_id: str,
    turn: int,
    *,
    read_set: StructuredReadSet | None = None,
) -> dict[str, str]:
    """#200: the entities canon holds unconscious at the start of ``turn``, each with its
    ``kind`` (``asleep``, ``unconscious``): claim detection reads it, so "Marcus wakes" names
    the state it ends."""
    from epistrel.core import world_clock
    from epistrel.core.membership import Position as NarrativePosition

    now = await world_clock.story_time_at(conn, story_id, NarrativePosition(turn))
    lookup = KeyedLookup(conn, read_set if read_set is not None else StructuredReadSet())
    found = await lookup.canon_at(
        story_id,
        predicate=UNCONSCIOUS,
        subjects=None,
        story_time=now,
        through_position=(turn, 0),
    )
    return {
        str(f.subject_id): str(f.proposition.qualifiers.get("kind") or "unconscious")
        for f in found
        if f.proposition.polarity.value == "affirmed"
    }


_ASSUMED: dict[int, tuple[weakref.ref[StructuredReadSet], int, Level, bool]] = {}


def remember_level(read_set: StructuredReadSet, level: Level, *, cascade: bool = False) -> None:
    """Record the perception level a structured turn's current attempt generated under (its
    qualifiers were validated at it), for ``recheck``; ``cascade`` (#214): a later render of
    the attempt saw an earlier render's beats as routed at that level (a ``sequential`` turn of
    several primaries, FR-MULTI-11)."""
    key = id(read_set)
    _ASSUMED[key] = (
        weakref.ref(read_set, lambda _: _ASSUMED.pop(key, None)),
        read_set.attempt,
        level,
        cascade,
    )


async def recheck(conn: AsyncConnection, op: Operation) -> bool:
    """The rebase re-check of perception (``core.readset.REBASE_CHECKS``; FR-CONC-16): a turn
    whose attempt generated under per-character partitions (``co_location`` or ``full``) and
    whose story has none now (perception ``none``) regenerates, since its beats were rendered
    for partitions that no longer exist. #214 (S-CONFIG-RACE (g), FR-MULTI-11, FR-EPI-14): so
    does a same-turn causal cascade under any level change, since a later render answered an
    earlier one's beat as it was routed then (a whisper heard in full may now be only its
    envelope); the whole turn is regenerated (owner, 2026-10-28: no per-render rebase). Any
    other level change passes: the commit routes under the level current then
    (``current_level``)."""
    source = op.read_set_source
    if not isinstance(source, StructuredReadSet) or op.story_id is None:
        return True
    entry = _ASSUMED.get(id(source))
    if entry is None or entry[0]() is not source or entry[1] != source.attempt:
        return True
    now = await current_level(conn, op.story_id)
    if entry[3] and now != entry[2]:
        return False
    return not (entry[2] != NONE and now == NONE)


register_rebase_check(recheck)


@dataclass(frozen=True, slots=True)
class PlacementBasis:
    """#1137: what ``placed_elsewhere`` reads, whatever the turn's actors, moves and beats: the
    perception level routing runs at and the scene as the story's next turn starts (``None``:
    routing is off, or the story has no next turn)."""

    level: Level
    scene: SceneState | None = None


async def placement_basis(conn: AsyncConnection, story_id: str) -> PlacementBasis:
    """``placed_elsewhere``'s reads (``elsewhere_of`` answers it for any actors and beats)."""
    level = await current_level(conn, story_id)
    if level == NONE:
        return PlacementBasis(level)
    turn = await conn.scalar(
        select(story_heads.c.next_turn_index).where(story_heads.c.story_id == story_id)
    )
    if turn is None:
        return PlacementBasis(level)
    return PlacementBasis(level, await load_scene_state(conn, story_id, int(turn)))


def elsewhere_of(
    basis: PlacementBasis,
    actors: Iterable[str] = (),
    moves: Moves | None = None,
    beats: Sequence[RouteBeat] = (),
    declared: Iterable[Any] = (),
) -> frozenset[str]:
    """``placed_elsewhere`` over its reads (``placement_basis``): pure."""
    scene = basis.scene
    if scene is None:
        return frozenset()
    wanted = tuple(actors)
    if scene.location is None and all(scene.at(a) is None for a in wanted):
        return frozenset()
    routed = list(beats)
    state = with_declared(scene, declared) if routed else scene
    audience = turn_audience(state, wanted, moves, routed, basis.level)
    return frozenset(c for c in scene.placements if c not in audience)


async def placed_elsewhere(
    conn: AsyncConnection,
    story_id: str,
    actors: Iterable[str] = (),
    moves: Moves | None = None,
    beats: Sequence[RouteBeat] = (),
    declared: Iterable[Any] = (),
) -> frozenset[str]:
    """The characters authoritatively placed outside the routing audience of the story's next
    turn (#55's ``present`` set, FR-GUARD-11; #541: everyone else is present): the union over
    the turn's beats of routing's co-located set (``perception.turn_audience``) for the scene's
    location and the ``actors`` (the turn's player and primaries), before and after each
    beat's staged ``moves``, and (#571) everyone routing delivers the turn's ``beats`` to, over
    the scene with the channels and barriers ``declared`` (``perception.with_declared``): a
    located narration reaches its room. Empty when routing is off (perception ``none``:
    everyone is present, as under Lite) or neither the scene nor any actor has a location; an
    unplaced character counts as present, so the minors policy errs toward applying. #1137:
    ``placement_basis`` reads, ``elsewhere_of`` answers."""
    return elsewhere_of(await placement_basis(conn, story_id), actors, moves, beats, declared)


# -- the turn's present set (#1019) ---------------------------------------------------------------


def present_for(
    scene: SceneView | None,
    actor_entity_id: str | None,
    *,
    characters: Mapping[str, str],
    cast: Iterable[str],
    placed: bool,
) -> frozenset[str]:
    """#1019 (FR-MULTI-9): the character ids present with the turn actor (see the module
    docstring). ``scene``: the scene anchored on the actor (``KeyedLookup.scene(...,
    actor=actor_entity_id)``); ``characters``: each cast member's entity id → its character id
    (``entities.character_id``; a cast member with no entity is never present in a placed
    story); ``cast``: every character id the story can count as present (a sequestered benched
    one left out), the whole-cast answer when ``placed`` is false (no character has ever been
    placed). The set holds the actor's own character and the player's when they are there; the
    caller drops whom it does not count."""
    if not placed:
        return frozenset(cast)
    if scene is None or actor_entity_id is None or scene.location is None:
        return frozenset()
    return frozenset(characters[e.entity_id] for e in scene.present if e.entity_id in characters)


async def present_at_turn(
    conn: AsyncConnection,
    story_id: str,
    actor_character_id: str,
    turn: int,
    *,
    read_set: StructuredReadSet | None = None,
) -> tuple[bool, frozenset[str]]:
    """#1019: whether the story has any placement (``story_placed``) and the present set of
    narrative turn ``turn`` (``present_for``), as it starts (the scene as of ``turn - 1``'s
    inter-turn slots at ``turn``'s start time, #1060: a placement written between the turns
    counts) with
    ``actor_character_id`` acting; read through ``KeyedLookup`` (``read_set`` when given).
    With no anchor (an actor with no entity, or turn 0, before the first turn, 1) a placed
    story's present set is empty, never the whole cast (#1085)."""
    from epistrel.core.errors import InvalidRequest

    by_entity, rows = await _cast(conn, story_id)
    absent = await absent_from_scene(conn, story_id, turn)
    cast = [c for c in rows if c not in absent]
    placed = await story_placed(conn, story_id)
    if not placed:
        return False, present_for(None, None, characters=by_entity, cast=cast, placed=False)
    actor = next((e for e, c in by_entity.items() if c == actor_character_id), None)
    if actor is None or turn - 1 < 0:
        return True, frozenset()
    lookup = KeyedLookup(conn, read_set if read_set is not None else StructuredReadSet())
    try:
        found = await lookup.scene(story_id, as_of=turn - 1, actor=actor, starting=True)
    except InvalidRequest:
        return True, frozenset()
    return True, present_for(found, actor, characters=by_entity, cast=cast, placed=True)


__all__ = [
    "PARTITIONS_MODULE",
    "PERCEPTION_INPUT",
    "PERCEPTION_MODULE",
    "START_SLOT",
    "Moves",
    "PlacementBasis",
    "Span",
    "arrived_at",
    "current_level",
    "elsewhere_of",
    "level_of",
    "load_scene",
    "load_scene_state",
    "perception_gaps",
    "placed_elsewhere",
    "placement_basis",
    "present_at_turn",
    "present_for",
    "recheck",
    "remember_level",
    "unconscious_kinds",
    "unconscious_spans",
]
