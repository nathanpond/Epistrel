"""Places and placements a consumer sets directly, with no model call (#943; FR-ADMIN-1,
FR-TURN-9, FR-STORE-31; ADR-228).

Perception routing (``co_location``, ``full``) reads canon ``located_at`` facts through #137's
``placement`` projection, and a placement projects only when its object is one of the story's
entities. A blank story has no place entity until a scenario's genesis or a durable directive
(a model call) makes one. Three layered shapes give a consumer that moves people around a fast,
deterministic path:

- **At genesis** (``StorySpec.places``): ``POST /stories`` takes ``places: [{name,
  descriptors?}]``. Each becomes a ``place`` entity in the genesis operation's commit
  (``core.resolution.entities.add_entities``: guarded and indexed for erasure), recorded on
  ``story_created`` (``places [{id, name}]``), and the response answers their ids in request
  order. A name repeated among the places, or a cast member's name, is 422 ``validation_error``
  (``reason: duplicate``), ignoring case.
- **Later** (``create_place``, ``POST /stories/{id}/places``): one place entity, created in an
  inter-turn slot operation (``N⁺k`` after the head turn; ``core.world_clock.slots``) under the
  story lock, with a ``place_defined`` event; it bumps the timeline revision. The duplicate
  rule is the same (a place or a character of the story with that name), checked again under
  the lock. An entity has no timeline membership, so a truncation keeps the place, as it keeps
  every entity.
- **Moves** (``set_placement``, ``PUT /stories/{id}/characters/{cid}/placement``): an author
  ``located_at`` fact (``provenance = authority = author``, ``objective``, unbounded valid-time)
  written by an inter-turn slot operation **at the slot's position** (its ``slot_k``). Canon's
  functional key supersedes the character's previous placement, and the projection closes the
  previous row at the closer's position, so a read through turn N (a history read of turn N, a
  scene as of N) still finds the old place, and turn N+1 starts at the new one. A position-less
  author fact (``POST /admin/stories/{id}/facts``) closes it at every position instead, which is
  why this route exists. 404 for a character not in the cast; 422 ``validation_error`` with
  ``reason: unknown_place`` (no entity of the story) or ``not_a_place`` (an entity of another
  kind); 409 ``module_off`` for a Lite story (no canon). No author memory is written: the
  placement projection is what routing and the scene read, and a memory per move would add an
  embedding job and retrieval noise to every move. A move closes the author memories of
  placements it supersedes, as an author fact does.

A place's names resolve to its entity: the canonical name is a ``canonical`` alias and its
words (and the request's ``descriptors``) are the entity's descriptors, so "Reef Camp", "the
reef camp" and "the camp" find it and no turn mints a new place for them
(``core.verify.introduce`` mints only when the story's index resolves nothing).

Nothing here calls a model, and the place name passes no input gate (the gate may call one).
Log lines carry identifiers and counts only (invariant 3).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from epistrel.core.errors import InvalidRequest, StoryCharacterNotFound
from epistrel.core.ids import ULID_PATTERN, new_ulid
from epistrel.core.resolution.entities import EntitySpec, descriptors_of, words_of
from epistrel.core.tables import characters, entities
from epistrel.core.trimmed import trim_as_sent

log = logging.getLogger(__name__)

PLACE = "place"
PLACE_NAME_MAX = 200
DESCRIPTOR_MAX = 60
DESCRIPTORS_MAX = 20
GENESIS_PLACES_MAX = 200
"""At most this many places in one ``POST /stories``."""

PlaceName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=PLACE_NAME_MAX),
    BeforeValidator(trim_as_sent(PLACE_NAME_MAX)),
]
Descriptor = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=DESCRIPTOR_MAX),
    BeforeValidator(trim_as_sent(DESCRIPTOR_MAX)),
]


class PlaceSpec(BaseModel):
    """A place to create: its ``name`` (its canonical name and an alias) and optional
    ``descriptors``, the words a description of it matches ("hut", "beach"); the name's own
    words are descriptors already."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        json_schema_extra={"examples": [{"name": "Reef Camp", "descriptors": ["camp", "beach"]}]},
    )

    name: PlaceName
    descriptors: list[Descriptor] = Field(default_factory=list, max_length=DESCRIPTORS_MAX)


class PlacementRequest(BaseModel):
    """``PUT /stories/{id}/characters/{cid}/placement``: the place the character is at from the
    next turn on (a ``place`` entity of the story)."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        json_schema_extra={"examples": [{"place_id": "01J9Z8Q4N5V6W7X8Y9Z0A1B2C9"}]},
    )

    place_id: Annotated[str, StringConstraints(pattern=ULID_PATTERN)]


@dataclass(frozen=True, slots=True)
class PlaceRef:
    """A place entity: its id and name."""

    id: str
    name: str


@dataclass(frozen=True, slots=True)
class PlaceCreated:
    """A place added to a running story: the entity, the slot operation and its position, and
    the story's revision after it."""

    id: str
    name: str
    operation_id: str
    position: dict[str, int]
    timeline_revision: int
    replayed: bool = False
    """``True`` when an ``Idempotency-Key`` retry returned this stored result (#61)."""


@dataclass(frozen=True, slots=True)
class PlacementSet:
    """A character placed: the ``located_at`` fact written, the fact versions it closed, the
    slot operation and its position, and the story's revision after it."""

    character_id: str
    place_id: str
    fact_id: str
    superseded: tuple[str, ...]
    operation_id: str
    position: dict[str, int]
    timeline_revision: int
    replayed: bool = False
    """``True`` when an ``Idempotency-Key`` retry returned this stored result (#61)."""


# -- names -----------------------------------------------------------------------------------


def _key(name: str) -> str:
    return name.strip().casefold()


def check_genesis_places(places: Sequence[PlaceSpec], cast_names: Iterable[str]) -> None:
    """422 ``validation_error`` at ``body.places[i].name`` (``reason: duplicate``) for a place
    name repeated among the places or held by a cast member, ignoring case."""
    taken = {_key(n) for n in cast_names}
    seen: set[str] = set()
    for index, place in enumerate(places):
        key = _key(place.name)
        if key in seen or key in taken:
            raise InvalidRequest(
                f"place {index}'s name is another place's or a character's",
                {"field": f"body.places[{index}].name", "reason": "duplicate"},
            )
        seen.add(key)


def place_spec(place: PlaceSpec) -> EntitySpec:
    """The ``place`` entity of ``place``: its name, and its name's words and ``descriptors`` as
    descriptors."""
    words = [*descriptors_of(place.name), *(w for d in place.descriptors for w in words_of(d))]
    return EntitySpec(
        kind=PLACE, canonical_name=place.name, descriptors=tuple(dict.fromkeys(words))
    )


async def add_places(
    conn: AsyncConnection,
    story_id: str,
    places: Sequence[tuple[str, PlaceSpec]],
    *,
    operation_id: str | None,
) -> None:
    """Record ``places`` (``(entity_id, spec)``) as the story's place entities, in the caller's
    transaction."""
    if not places:
        return
    specs = [place_spec(p) for _, p in places]
    from epistrel.core.propositions.store import add_entity

    for (entity_id, _), spec in zip(places, specs, strict=True):
        await add_entity(
            conn,
            story_id,
            spec.kind,
            spec.canonical_name,
            entity_id=entity_id,
            descriptors=spec.descriptors,
            operation_id=operation_id,
        )


async def _name_free(conn: AsyncConnection, story_id: str, name: str) -> None:
    """422 at ``body.name`` (``reason: duplicate``) when a place or a character of the story has
    the name, ignoring case."""
    key = _key(name)
    place = await conn.scalar(
        select(entities.c.id)
        .where(
            entities.c.story_id == story_id,
            entities.c.kind == PLACE,
            func.lower(entities.c.canonical_name) == key,
        )
        .limit(1)
    )
    person = await conn.scalar(
        select(characters.c.id)
        .where(characters.c.story_id == story_id, func.lower(characters.c.name) == key)
        .limit(1)
    )
    if place is not None or person is not None:
        raise InvalidRequest(
            "the story already has a place or a character of this name",
            {"field": "body.name", "reason": "duplicate"},
        )


# -- POST /stories/{id}/places ----------------------------------------------------------------


async def create_place(
    db: AsyncEngine,
    story_id: str,
    request: PlaceSpec,
    *,
    principal: str,
    idempotency_key: str | None = None,
) -> PlaceCreated:
    """Add ``request`` to the story as a place entity (see the module docstring)."""
    from epistrel.core.enums import Provenance
    from epistrel.core.events.types import PlaceDefined
    from epistrel.core.stories import require_writable
    from epistrel.core.world_clock.slots import open_inter_turn, slot_position

    await require_writable(db, story_id)
    async with db.connect() as conn:
        await _name_free(conn, story_id, request.name)
    entity_id = new_ulid()
    found: dict[str, Any] = {}

    async def step(conn: AsyncConnection) -> None:
        await _name_free(conn, story_id, request.name)
        await add_places(conn, story_id, [(entity_id, request)], operation_id=op.operation_id)
        found["position"] = slot_position(op).document()

    op = open_inter_turn(
        db,
        story_id,
        source=Provenance.CONSUMER,
        principal=principal,
        idempotency_key=idempotency_key,
    )
    async with op:
        op.append(
            "place_defined",
            PlaceDefined(entity_id=entity_id, name=request.name),
            provenance=Provenance.CONSUMER,
        )
        op.add_commit_step(step)
        await op.commit()
    assert op.timeline_revision is not None  # noqa: S101 - set by a committed story operation
    log.info("place created story=%s place=%s", story_id, entity_id)
    return PlaceCreated(
        id=entity_id,
        name=request.name,
        operation_id=op.operation_id,
        position=found["position"],
        timeline_revision=int(op.timeline_revision),
    )


# -- PUT /stories/{id}/characters/{cid}/placement -------------------------------------------------


async def _check_placement(
    conn: AsyncConnection, story_id: str, character_id: str, place_id: str
) -> None:
    """404 for a character not in the cast; 422 for a place that is no entity of the story
    (``unknown_place``) or no ``place`` (``not_a_place``)."""
    cast = await conn.scalar(
        select(characters.c.id).where(
            characters.c.story_id == story_id, characters.c.id == character_id
        )
    )
    if cast is None:
        raise StoryCharacterNotFound(
            f"story {story_id} has no character {character_id}",
            {"story_id": story_id, "character_id": character_id},
        )
    kind = await conn.scalar(
        select(entities.c.kind).where(entities.c.story_id == story_id, entities.c.id == place_id)
    )
    if kind is None:
        raise InvalidRequest(
            f"place {place_id} is not one of the story's entities",
            {"field": "body.place_id", "reason": "unknown_place"},
        )
    if kind != PLACE:
        raise InvalidRequest(
            f"entity {place_id} is not a place",
            {"field": "body.place_id", "reason": "not_a_place"},
        )


async def set_placement(
    db: AsyncEngine,
    story_id: str,
    character_id: str,
    request: PlacementRequest,
    *,
    principal: str,
    idempotency_key: str | None = None,
) -> PlacementSet:
    """Place the character at ``request.place_id`` from the slot's position on (see the module
    docstring)."""
    from epistrel.core.canon import facts as canon
    from epistrel.core.enums import FactAuthority, Provenance, RecordProvenance
    from epistrel.core.events.types import CharacterPlaced
    from epistrel.core.mutation import _retire_author_memories, require_canon
    from epistrel.core.propositions.model import Interval, Proposition
    from epistrel.core.propositions.vocabulary import LOCATED_AT
    from epistrel.core.stories import require_writable
    from epistrel.core.world_clock.slots import open_inter_turn, slot_position

    await require_writable(db, story_id)
    async with db.connect() as conn:
        await _check_placement(conn, story_id, character_id, request.place_id)
    await require_canon(db, story_id)
    found: dict[str, Any] = {}

    async def step(conn: AsyncConnection) -> None:
        await _check_placement(conn, story_id, character_id, request.place_id)
        position = slot_position(op)
        fact = await canon.commit_fact(
            conn,
            story_id,
            Proposition(
                subject_id=character_id,
                predicate_id=LOCATED_AT,
                object_id=request.place_id,
                valid_time=Interval.of(None, None),
            ),
            provenance=RecordProvenance.AUTHOR,
            authority=FactAuthority.AUTHOR,
            operation=op,
            beat=position.beat,
            slot_k=position.slot_k,
        )
        await _retire_author_memories(conn, story_id, fact.superseded_ids)
        found["fact"] = fact
        found["position"] = position.document()

    op = open_inter_turn(
        db,
        story_id,
        source=Provenance.CONSUMER,
        principal=principal,
        idempotency_key=idempotency_key,
    )
    async with op:
        op.append(
            "character_placed",
            CharacterPlaced(character_id=character_id, place_id=request.place_id),
            provenance=Provenance.CONSUMER,
        )
        op.add_commit_step(step)
        await op.commit()
    assert op.timeline_revision is not None  # noqa: S101 - set by a committed story operation
    fact = found["fact"]
    log.info(
        "character placed story=%s character=%s fact=%s superseded=%d",
        story_id,
        character_id,
        fact.id,
        len(fact.superseded_ids),
    )
    return PlacementSet(
        character_id=character_id,
        place_id=request.place_id,
        fact_id=fact.id,
        superseded=tuple(fact.superseded_ids),
        operation_id=op.operation_id,
        position=found["position"],
        timeline_revision=int(op.timeline_revision),
    )


__all__ = [
    "GENESIS_PLACES_MAX",
    "PlaceCreated",
    "PlaceRef",
    "PlaceSpec",
    "PlacementRequest",
    "PlacementSet",
    "add_places",
    "check_genesis_places",
    "create_place",
    "place_spec",
    "set_placement",
]
