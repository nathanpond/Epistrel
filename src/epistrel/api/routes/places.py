"""A story's places and its characters' placements, with no model call (#943; ADR-228).

- ``POST /stories/{id}/places`` ``{name, descriptors?}``: a ``place`` entity, created at the next
  inter-turn slot; 201 with its id.
- ``PUT /stories/{id}/characters/{cid}/placement`` ``{place_id}``: the character is at that place
  from the next turn on (an author ``located_at`` fact at the slot's position).

``POST /stories`` takes ``places`` too (``StorySpec.places``). Thin handlers over ``Engine``;
the rules are in ``epistrel.core.places``.
"""

from __future__ import annotations

from fastapi import APIRouter, Response
from fastapi import status as http_status
from fastapi.responses import JSONResponse

from epistrel.api.deps import ContextDep, EngineDep, StoryCharacterId, StoryId
from epistrel.api.idempotency import answered
from epistrel.api.responses import MutationResponse
from epistrel.core.places import PlaceCreated, PlacementRequest, PlacementSet, PlaceSpec

router = APIRouter(prefix="/stories", tags=["stories"])

SLOT_RULES = (
    " An inter-turn slot operation after the head turn (`N⁺k`, FR-STORE-31) under the story "
    "lock: it bumps the story's `timeline_revision`, so a turn generating meanwhile "
    "revalidates. No model call is made. `Idempotency-Key` and `X-Epistrel-Expected-Revision` "
    "are honoured."
)


class PlaceCreatedBody(MutationResponse):
    """The new place: its entity ``id`` and ``name``, the slot operation that created it and
    its ``position`` (``{turn, variant, slot_k, beat, step}``), and the story's revision."""

    id: str
    name: str
    operation_id: str
    position: dict[str, int]

    @classmethod
    def of(cls, created: PlaceCreated) -> PlaceCreatedBody:
        return cls(
            id=created.id,
            name=created.name,
            operation_id=created.operation_id,
            position=dict(created.position),
            timeline_revision=created.timeline_revision,
        )


class CharacterPlacementBody(MutationResponse):
    """The placement: the character, the place, the ``located_at`` fact written
    (``fact_id``), the fact versions it closed (``superseded``: the previous placement), the
    slot operation and its ``position``, and the story's revision."""

    character_id: str
    place_id: str
    fact_id: str
    superseded: list[str]
    operation_id: str
    position: dict[str, int]

    @classmethod
    def of(cls, placed: PlacementSet) -> CharacterPlacementBody:
        return cls(
            character_id=placed.character_id,
            place_id=placed.place_id,
            fact_id=placed.fact_id,
            superseded=list(placed.superseded),
            operation_id=placed.operation_id,
            position=dict(placed.position),
            timeline_revision=placed.timeline_revision,
        )


@router.post(
    "/{story_id}/places",
    status_code=http_status.HTTP_201_CREATED,
    response_model=PlaceCreatedBody,
    operation_id="create_place",
    summary="Add a place to a story",
    description=(
        "Create a `place` entity in the story (#943): `name` (1 to 200 characters) is its "
        "canonical name and an alias, and its words and the optional `descriptors` (at most 20 "
        "words or short phrases) are the words a description of it matches, so the mention "
        'resolver finds it by name ("Reef Camp", "the camp") and a turn never mints a new '
        "place for it. Use its id as `place_id` in `PUT /stories/{id}/characters/{cid}/"
        "placement`. The place exists on every profile; only a structured story places "
        "characters. An entity has no timeline membership, so a truncation keeps the place."
        + SLOT_RULES
        + " Records a `place_defined` event. 404 for an unknown story; 409 `story_archived` or "
        "`story_paused`; 422 `validation_error` with `reason: duplicate` when a place or a "
        "character of the story has the name (ignoring case). Answers 201 with the new "
        "place's id."
    ),
)
async def create_place(
    story_id: StoryId,
    body: PlaceSpec,
    response: Response,
    ctx: ContextDep,
    engine: EngineDep,
) -> JSONResponse:
    created = await engine.create_place(ctx, story_id, body)
    answer = answered(PlaceCreatedBody.of(created), ctx, response, replayed=created.replayed)
    headers = dict(response.headers)
    headers["Location"] = f"/stories/{story_id}/entities/{created.id}/profile"
    return JSONResponse(answer.model_dump(mode="json"), status_code=201, headers=headers)


@router.put(
    "/{story_id}/characters/{character_id}/placement",
    response_model=CharacterPlacementBody,
    operation_id="set_placement",
    summary="Place a story character",
    description=(
        "Say where a character is (#943): an author `located_at` fact (`provenance = "
        "authority = author`, `objective`) from the character to `place_id`, written **at the "
        "slot's position**. It supersedes the character's previous placement (`superseded`) "
        "from that position only: a read through an earlier turn (a history read of it, the "
        "scene as of it) still finds the old place, and perception routing (`co_location`, "
        "`full`) starts the next turn at the new one. A position-less fact from `POST "
        "/admin/stories/{id}/facts` closes the old placement at every position instead. No "
        "author memory is written. Placing a character where it is already writes a new "
        "version all the same."
        + SLOT_RULES
        + " Records a `character_placed` event beside the fact's `fact_committed`. 404 for an "
        "unknown story or a character not in the cast; 422 `validation_error` with `reason: "
        "unknown_place` (no entity of the story) or `not_a_place` (an entity of another kind); "
        "409 `module_off` for a Lite story (it keeps no canon), `story_archived` or "
        "`story_paused`."
    ),
)
async def set_placement(
    story_id: StoryId,
    character_id: StoryCharacterId,
    body: PlacementRequest,
    response: Response,
    ctx: ContextDep,
    engine: EngineDep,
) -> CharacterPlacementBody:
    placed = await engine.set_placement(ctx, story_id, character_id, body)
    return answered(CharacterPlacementBody.of(placed), ctx, response, replayed=placed.replayed)
