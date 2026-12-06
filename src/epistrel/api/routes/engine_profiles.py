"""``/engine-profiles``: engine profiles, named and versioned sets of capability modules and
dials (FR-PROF-1..4, FR-API-6; #106).

- ``POST /engine-profiles``: a new profile at version 1, owned by the requester or the named
  ``owner``; 201. Its settings may name any delivered module (``GET /engine-profiles/schema``);
  what they leave out takes the default.
- ``GET /engine-profiles``: profiles at their latest version, newest first, presets included,
  a page at a time; ``owner`` and ``relation`` narrow the list only when asked, and deleted
  profiles are listed only with ``include_deleted``.
- ``GET /engine-profiles/schema``: the delivered schema, every delivered setting's three tags,
  the delivered modules with their levels, and the model purposes a profile may route.
- ``GET /engine-profiles/{id}``: the profile at its latest version (``?version=n``: that one).
- ``PUT /engine-profiles/{id}``: the name and settings, replaced; a new version only when the
  settings differ. Two-stage (FR-PROF-7, #109): the answer is ``{applied, impact, result}``,
  and a change its impact report warns of applies only with ``ignore_warnings``.
- ``POST /engine-profiles/{id}/copy``: a new profile with the settings of the latest version (or
  ``?version=n``); 201.
- ``POST /engine-profiles/{id}/validate``: validates the body's settings (a dry run), or the
  latest version when there is no body or it holds no settings; it changes nothing
  (``mutating=False``: no ``Idempotency-Key``).
- ``GET /engine-profiles/{id}/versions``: every version, oldest first.
- ``GET /engine-profiles/{id}/guarantees``: the guarantee table of the latest version (or
  ``?version=n``) over the deployment's defaults (FR-VERIFY-15, FR-PROF-12; #132).
- ``DELETE /engine-profiles/{id}``: a soft delete answering the stories still using the profile
  and the scenarios recommending it; the ``retention_sweep`` purges it once no story uses it. A
  fork of a story on a deleted profile runs under it too (a fork copies its story).
- ``PUT /engine-profiles/{id}/owner``, ``POST``/``GET …/relations`` and ``DELETE
  …/relations/{relation}/{principal}``: the profile's owner and relations (``routes.ownership``,
  #104). Nothing gates on them (FR-AUTH-8).

Every handler makes one ``Engine`` call. Writes are deployment-scoped: idempotent under
``Idempotency-Key``, answering the deployment's ``config_revision``. An edit that makes a new
version moves it by one, because every story that follows the profile runs under the new
version from its next turn (a configuration change, FR-PROF-6; #113); every other write leaves
it as it is. Presets are ordinary profiles (FR-PROF-3): the only refusal is deleting the
deployment's default (409, ``reason: is_default``).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, Query, Response
from fastapi import status as http_status
from pydantic import BaseModel, ConfigDict, Field, WithJsonSchema

from epistrel.api.deps import ContextDep, EngineDep, ProfileId, route_flags
from epistrel.api.idempotency import answered
from epistrel.api.responses import DeploymentMutationResponse
from epistrel.api.routes.ownership import mount_ownership_routes
from epistrel.api.routes.stories import (
    OWNER_FILTER_SCHEMA,
    RELATION_FILTERS_SCHEMA,
    RelationFilterParam,
)
from epistrel.core.backfill import Queued
from epistrel.core.context import PRINCIPAL_PATTERN
from epistrel.core.profiles.guarantees import GuaranteeTable
from epistrel.core.profiles.impact import ImpactReport, TwoStageResult
from epistrel.core.profiles.schema import Quality, SettingTags, Tag
from epistrel.core.profiles.store import (
    DEFAULT_PAGE,
    MAX_PAGE,
    VERSION_MAX,
    DeletedProfile,
    EngineProfile,
    ListedProfile,
    ProfileCopy,
    ProfileCreate,
    ProfilePage,
    ProfileSchema,
    ProfileUpdate,
    ProfileValidate,
    ProfileVersion,
    ProfileWarning,
    ProfileWrite,
    UpgradePinned,
)
from epistrel.core.profiles.validate import ProfileValidation, ProfileValidationWarning
from epistrel.core.settings_schema import ConfigClass
from epistrel.core.tables.ownership import EntityType

PROFILES_TAG = "profiles"

router = APIRouter(prefix="/engine-profiles", tags=[PROFILES_TAG])

VersionQuery = Annotated[
    int | None,
    Query(ge=1, le=VERSION_MAX, description="A version's number (default: the latest)."),
]


class ProfileBody(EngineProfile, DeploymentMutationResponse):
    """The profile after a create or a copy, at its latest version, with the deployment's
    ``config_revision`` (which a create or a copy leaves as it is) and the validator's
    ``warnings`` for its settings (#456)."""

    model_config = ConfigDict(frozen=False)

    warnings: list[ProfileValidationWarning] = Field(
        default_factory=list,
        description="What does not make the profile invalid but would refuse its turns, as "
        "`POST /engine-profiles/{id}/validate` answers it: `below_safety_minimum` when "
        "`budgets.model_calls` is below a turn's single-primary safety minimum with the "
        "deployment's model-assisted policies (NFR-PERF-6, FR-PROF-7). The profile is written "
        "all the same.",
    )

    @classmethod
    def of(cls, write: ProfileWrite) -> ProfileBody:
        return cls(
            **write.profile.model_dump(),
            config_revision=write.config_revision,
            warnings=list(write.warnings),
        )


class ProfileEditBody(DeploymentMutationResponse):
    """An edit's two stages (FR-PROF-7): ``applied``; the ``impact`` report over every story
    following the profile, each with the change it sees through its own overrides; and
    ``result``, the profile at its latest version once the edit applied (``null`` when the
    report held it back and nothing was written). ``config_revision`` is the deployment's: one
    more than before when the applied edit made a new version (a configuration change every
    following story runs under from its next turn, #113), unchanged otherwise."""

    applied: bool
    impact: ImpactReport
    result: EngineProfile | None
    backfills: list[Queued] = Field(
        default_factory=list,
        description="#229 (FR-PROF-8): the backfills a confirmed data-producing edit queued "
        "under `upgrade_mode: backfill`, one per following story with history, in queue order "
        "(each story keeps its previous version, unpaused, until its backfill is claimed).",
    )

    @classmethod
    def of(cls, edit: TwoStageResult[ProfileWrite]) -> ProfileEditBody:
        assert edit.config_revision is not None  # noqa: S101 - a deployment-scoped result
        return cls(
            applied=edit.applied,
            impact=edit.impact,
            result=edit.result.profile if edit.result is not None else None,
            config_revision=edit.config_revision,
            backfills=list(edit.result.backfills) if edit.result is not None else [],
        )


class ProfileListBody(BaseModel):
    """A page of profiles at their latest version, newest first, each with its ``quality``
    (#789); ``next_cursor`` fetches the next page (``null`` on the last)."""

    items: list[ListedProfile]
    next_cursor: str | None

    @classmethod
    def of(cls, page: ProfilePage) -> ProfileListBody:
        return cls(items=page.items, next_cursor=page.next_cursor)


class ProfileVersionsBody(BaseModel):
    """Every version of a profile, oldest first."""

    items: list[ProfileVersion]


class ProfileDeletedBody(DeploymentMutationResponse):
    """A deleted profile: when it was deleted, and the warnings: every story that still runs
    under it (``profile_in_use``) and every scenario that recommends it
    (``profile_recommended``), at most 1,000 of each; the two counts name them all. Those
    stories keep running on its last version until it is purged, once no story uses it."""

    id: str
    deleted_at: datetime
    warnings: list[ProfileWarning]
    stories_using: int
    scenarios_recommending: int

    @classmethod
    def of(cls, deleted: DeletedProfile) -> ProfileDeletedBody:
        return cls(
            id=deleted.id,
            deleted_at=deleted.deleted_at,
            warnings=list(deleted.warnings),
            stories_using=deleted.stories_using,
            scenarios_recommending=deleted.scenarios_recommending,
            config_revision=deleted.config_revision,
        )


class SettingTagsBody(BaseModel):
    """One setting's three tags: ``behavioral`` or ``data_producing`` (FR-PROF-6),
    ``interpretive`` or ``prospective`` (FR-CONC-15), and quality ``relevant`` or ``irrelevant``
    (FR-PROF-16)."""

    model_config = ConfigDict(populate_by_name=True)

    tag: Tag
    change_class: ConfigClass = Field(alias="class", serialization_alias="class")
    quality: Quality

    @classmethod
    def of(cls, tags: SettingTags) -> SettingTagsBody:
        return cls(tag=tags.tag, change_class=tags.change_class, quality=tags.quality)


class ProfileSchemaBody(BaseModel):
    """What a profile may set on this deployment: ``schema`` is the JSON Schema of the
    delivered modules and levels (a setting it leaves out is refused, 422 ``invalid_profile``),
    ``tags`` each delivered setting's tags by dotted path, ``delivered`` each delivered module
    with its levels, and ``purposes`` the model purposes ``models.purposes`` may route."""

    model_config = ConfigDict(populate_by_name=True)

    settings_schema: dict[str, Any] = Field(alias="schema", serialization_alias="schema")
    tags: dict[str, SettingTagsBody]
    delivered: dict[str, list[str]]
    purposes: list[str]

    @classmethod
    def of(cls, found: ProfileSchema) -> ProfileSchemaBody:
        return cls(
            settings_schema=found.settings_schema,
            tags={path: SettingTagsBody.of(tags) for path, tags in found.tags.items()},
            delivered=found.delivered,
            purposes=found.purposes,
        )


_SETTINGS_RULES = (
    "The settings may name any delivered module and level (`GET /engine-profiles/schema`); "
    "what they leave out takes the default. A shape error is 422 `validation_error` at the "
    "field; a module or level this deployment has not delivered, or a module whose "
    "dependencies are off (FR-PROF-4), is 422 `invalid_profile` naming each "
    "(`details.undelivered`, `details.missing_dependencies`), and nothing is written."
)


@router.post(
    "",
    status_code=http_status.HTTP_201_CREATED,
    response_model=ProfileBody,
    operation_id="create_profile",
    summary="Create an engine profile",
    description=(
        "Create an engine profile at version 1, owned by `owner` (default: the requesting "
        f"principal; never `system`). {_SETTINGS_RULES}"
    ),
)
async def create_profile(
    body: ProfileCreate, response: Response, ctx: ContextDep, engine: EngineDep
) -> ProfileBody:
    write = await engine.create_profile(ctx, body)
    return answered(ProfileBody.of(write), ctx, response, replayed=write.replayed)


@router.get(
    "",
    response_model=ProfileListBody,
    operation_id="list_profiles",
    summary="List engine profiles",
    description=(
        "Profiles at their latest version, newest first, presets included, `limit` at a time; "
        "`cursor` (a page's `next_cursor`) continues. Deleted profiles are listed only with "
        "`include_deleted=true`. `owner` and `relation` (`name:principal`, or `name:` for any "
        "principal; repeatable, all must hold) narrow the list only when a request asks: they "
        "gate nothing (FR-AUTH-8). Every item carries its `quality` (FR-PROF-16, #789), the "
        "same `{fingerprint, status, floors_met}` `GET /engine-profiles/{id}` reads for it."
    ),
)
async def list_profiles(
    ctx: ContextDep,
    engine: EngineDep,
    owner: Annotated[
        str | None,
        Query(pattern=PRINCIPAL_PATTERN, description="Only the profiles this principal owns."),
        WithJsonSchema(OWNER_FILTER_SCHEMA),
    ] = None,
    relation: Annotated[
        list[RelationFilterParam] | None,
        Query(
            description="Only the profiles with this relation: `name:principal`, or `name:` "
            "for any principal (repeatable; all must hold)."
        ),
        WithJsonSchema(RELATION_FILTERS_SCHEMA),
    ] = None,
    include_deleted: Annotated[bool, Query(description="List deleted profiles too.")] = False,
    preset: Annotated[
        bool | None,
        Query(
            description="Only the presets (`true`: Lite, Standard, Full, Max as shipped, #227, "
            "and Interactive, #1109) "
            "or only the other profiles (`false`)."
        ),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = DEFAULT_PAGE,
    cursor: Annotated[
        str | None, Query(max_length=200, description="The previous page's `next_cursor`.")
    ] = None,
) -> ProfileListBody:
    page = await engine.list_profiles(
        ctx,
        owner=owner,
        relation=relation or (),
        include_deleted=include_deleted,
        limit=limit,
        cursor=cursor,
        preset=preset,
    )
    return ProfileListBody.of(page)


@router.get(
    "/schema",
    response_model=ProfileSchemaBody,
    operation_id="profile_schema",
    summary="Read what an engine profile may set",
    description=(
        "The JSON Schema of the modules and levels this deployment has delivered (FR-PROF-2), "
        "every delivered setting's tags (`behavioral`/`data_producing`, "
        "`interpretive`/`prospective`, quality `relevant`/`irrelevant`), the delivered modules "
        "with their levels, and the model purposes `models.purposes` may route."
    ),
)
async def profile_schema(ctx: ContextDep, engine: EngineDep) -> ProfileSchemaBody:
    return ProfileSchemaBody.of(await engine.profile_schema(ctx))


@router.get(
    "/{profile_id}",
    response_model=EngineProfile,
    operation_id="get_profile",
    summary="Read an engine profile",
    description=(
        "The profile at its latest version; `version` reads another one (404 when it does not "
        "exist). A deleted profile still reads, with its `deleted_at`."
    ),
)
async def get_profile(
    profile_id: ProfileId, ctx: ContextDep, engine: EngineDep, version: VersionQuery = None
) -> EngineProfile:
    return await engine.get_profile(ctx, profile_id, version=version)


@router.put(
    "/{profile_id}",
    response_model=ProfileEditBody,
    operation_id="update_profile",
    summary="Edit an engine profile (a new version)",
    description=(
        "Replace the profile's name and settings. A new version is made only when the settings "
        "differ from the latest version's; a name-only edit makes none, and an edit that "
        "changes nothing records nothing. A preset is edited like any profile (FR-PROF-3). A "
        "deleted profile cannot be edited (422 `profile_deleted`; copy it instead). "
        f"{_SETTINGS_RULES}"
        "\n\nAn edit runs in two stages (FR-PROF-7). Its `impact` report lists every story "
        "that follows the profile's latest version: the capabilities each gains and loses, its "
        "fingerprint before and after with the capabilities enabled and the quality status "
        "after (FR-PROF-16), whether a backfill would be needed (its estimate and turn `range`), "
        "its `upgrade_mode`, and its `queue_position` or `forward_only_gap`. The report's own "
        "`fingerprint_before`, `fingerprint_after`, "
        "`capabilities_after` and `quality_status_after` are null, since each entry states its "
        "story's, unless no story follows the profile: then they state the profile's own, "
        "before and after the edit. When the report has `warnings` and the body does not set "
        "`ignore_warnings` (`ignoreWarnings`), nothing is written and the answer is 200 with "
        "`applied: false` and the report; the `Idempotency-Key` is not kept, so the "
        "confirmation may reuse it. With `ignore_warnings`, or a report without warnings, the "
        "edit applies: `applied: true`, the report, and the profile in `result`. A "
        "data-producing increase for a following story with history (a committed turn still "
        "on its timeline) upgrades it by the body's `upgrade_mode` (`upgradeMode`; FR-PROF-8, "
        "#229): `backfill` (the default) keeps the story on the version it ran on, unpaused, "
        "and queues its backfill (`backfills`), which pauses it only while its own run goes "
        "on, at most `backfill_concurrency` at once across the deployment, and moves it to "
        "the new version on completion; `forward_only` moves it at its next turn, and its "
        "earlier turns keep a coverage gap that retrieval and verification mark until "
        "`POST /stories/{id}/backfill` fills it. Every other story moves to the new version. "
        "Each story's entry is the "
        "change it sees through its own overrides (`PATCH /stories/{id}/profile-overrides`): a "
        "setting a story overrides keeps the story's value. Settings that cannot run are "
        "refused whatever `ignore_warnings` says, and so is an edit under which a following "
        "story's overrides could not run: 422 `invalid_profile` naming those stories in "
        "`details.stories` (at most 1,000; `details.count` counts them all), with nothing "
        "written. The report's `budget_warnings` carry the validator's `below_safety_minimum` "
        "for the new settings, as `POST /engine-profiles/{id}/validate` answers it; they do "
        "not hold the edit."
        "\n\nA new version is a configuration change (FR-PROF-6): every story that follows "
        "the profile runs under it from its next turn, and a turn already running finishes "
        "under the configuration it started with. The answer's `config_revision`, the "
        "deployment's, moves by one, and `GET /admin/config-changes` lists, at that revision, "
        "an `engine_profile:<id>` row (the old and new version numbers, with the strongest "
        "class among the changed settings) and one `engine_profile:<id>.<setting>` row per "
        "setting whose value over the deployment's `profile_defaults` changed, each with its "
        "class. A name-only edit changes no configuration and leaves `config_revision` as it "
        "is."
    ),
)
async def update_profile(
    profile_id: ProfileId,
    body: ProfileUpdate,
    response: Response,
    ctx: ContextDep,
    engine: EngineDep,
) -> ProfileEditBody:
    edit = await engine.update_profile(ctx, profile_id, body)
    return answered(ProfileEditBody.of(edit), ctx, response, replayed=edit.replayed)


@router.post(
    "/{profile_id}/upgrade-pinned",
    response_model=ProfileEditBody,
    operation_id="upgrade_pinned_stories",
    summary="Bring pinned stories to the profile's latest version",
    description=(
        "FR-PROF-7,8 (#229): every story pinned to an older version of this profile (left "
        "behind by an earlier edit or a seed update) moves to its latest version, in two "
        "stages. The `impact` report has one entry per pinned story, the change it sees through "
        "its own overrides. When the report has `warnings` and the body does not set "
        "`ignore_warnings` (`ignoreWarnings`), nothing is written: 200 with `applied: false`. "
        "Confirmed (or without warnings), each pin is cleared: a behavioral change applies at "
        "the story's next turn; a data-producing increase for a story with history follows "
        "`upgrade_mode` (`upgradeMode`): `backfill` (the default) queues its backfill "
        "(`backfills`; the pin is cleared when it completes), `forward_only` clears the pin now "
        "and the earlier turns keep a coverage gap. A story whose own backfill is running is "
        "left as it is. No pinned story: 200 `applied: true` with an empty report. 404 "
        "`not_found` for an unknown profile."
    ),
)
async def upgrade_pinned_stories(
    profile_id: ProfileId,
    body: UpgradePinned,
    response: Response,
    ctx: ContextDep,
    engine: EngineDep,
) -> ProfileEditBody:
    edit = await engine.upgrade_pinned_stories(ctx, profile_id, body)
    return answered(ProfileEditBody.of(edit), ctx, response, replayed=edit.replayed)


@router.post(
    "/{profile_id}/copy",
    status_code=http_status.HTTP_201_CREATED,
    response_model=ProfileBody,
    operation_id="copy_profile",
    summary="Copy an engine profile",
    description=(
        "A new profile at version 1 with the settings of this profile's latest version "
        "(`version`: that one's), owned by `owner` (default: the requesting principal; never "
        "`system`). A preset or a deleted profile is copied like any other; the copy is an "
        "ordinary, live profile."
    ),
)
async def copy_profile(
    profile_id: ProfileId,
    body: ProfileCopy,
    response: Response,
    ctx: ContextDep,
    engine: EngineDep,
    version: VersionQuery = None,
) -> ProfileBody:
    write = await engine.copy_profile(ctx, profile_id, body, version=version)
    return answered(ProfileBody.of(write), ctx, response, replayed=write.replayed)


@router.post(
    "/{profile_id}/validate",
    response_model=ProfileValidation,
    operation_id="validate_profile",
    summary="Validate an engine profile's settings",
    description=(
        "Validate the body's `settings` (a dry run of an edit), or the profile's latest version "
        "when the call sends no body or a body without `settings`, against the delivered "
        "modules and the dependency graph (FR-PROF-2,4). A valid profile is answered 200; an "
        "invalid one is 422 `invalid_profile` naming the missing dependencies and the "
        "undelivered settings. Nothing is written: the call takes no `Idempotency-Key`."
    ),
    **route_flags(mutating=False),
)
async def validate_profile(
    profile_id: ProfileId,
    ctx: ContextDep,
    engine: EngineDep,
    body: Annotated[ProfileValidate | None, Body()] = None,
) -> ProfileValidation:
    return await engine.validate_profile(ctx, profile_id, body)


@router.get(
    "/{profile_id}/versions",
    response_model=ProfileVersionsBody,
    operation_id="list_profile_versions",
    summary="List an engine profile's versions",
    description="Every version of the profile, oldest first: its number, time and author.",
)
async def list_profile_versions(
    profile_id: ProfileId, ctx: ContextDep, engine: EngineDep
) -> ProfileVersionsBody:
    return ProfileVersionsBody(items=await engine.list_profile_versions(ctx, profile_id))


GUARANTEES_DESCRIPTION = (
    "The guarantee table of the profile's latest version (`version`: that one's) over the "
    "deployment's `profile_defaults`, as a story following it without overrides runs "
    "(FR-VERIFY-15, FR-PROF-12; `GET /stories/{id}/guarantees` includes a story's "
    "overrides). A deleted profile still answers; an unknown profile or version is 404. "
    "Each row is one step of the guarantee boundary (FR-VERIFY-15): the model proposes; the "
    "engine validates structured claims, effects, and permissions. `kind` is "
    "`deterministic` (performed by rules) or `model_dependent` (performed by a model); a "
    "model-dependent step names the NFR-QUAL `metric` that measures it, or `unmeasured`, "
    "and a deterministic one has none (`null`). `requires` lists the modules it needs, each "
    "on at `level` or above (any level when `null`, exactly that level when `exact`), and "
    "`setting` a setting value it also needs; `purposes` names the model purposes it calls. "
    "`provided` says whether the step applies under this configuration (`null` for a step "
    "that never runs inside a story), and `delivered_in` names the milestone that delivers "
    "a step this deployment cannot provide yet. The rows are those of `docs/guarantees.md`, "
    "in its order, and the impact report's `guarantees_lost` names the deterministic ones a "
    "change loses by `id`. Only the "
    "claims detected in an output are checked."
)


@router.get(
    "/{profile_id}/guarantees",
    response_model=GuaranteeTable,
    operation_id="get_profile_guarantees",
    summary="Read an engine profile's guarantee table",
    description=GUARANTEES_DESCRIPTION,
)
async def get_profile_guarantees(
    profile_id: ProfileId, ctx: ContextDep, engine: EngineDep, version: VersionQuery = None
) -> GuaranteeTable:
    return await engine.get_profile_guarantees(ctx, profile_id, version=version)


@router.delete(
    "/{profile_id}",
    response_model=ProfileDeletedBody,
    operation_id="delete_profile",
    summary="Delete an engine profile",
    description=(
        "Delete the profile (FR-PROF-1): it leaves listings (`include_deleted` lists it) and can "
        "no longer be made the default (422 `profile_deleted`), while every story that uses it "
        "keeps running on its last version. A fork of such a story runs under it too: a fork "
        "copies its story, profile included, as it copies a retired rating. The answer warns of "
        "those stories and of the scenarios that recommend the profile. The retention sweep "
        "purges it, with its versions, once no story uses it, forks included. The deployment's "
        "default profile cannot be deleted (409 `validation_error`, `reason: is_default`); a "
        "preset is deleted like any profile once it is not the default (FR-PROF-3). Deleting a "
        "deleted profile changes nothing."
    ),
)
async def delete_profile(
    profile_id: ProfileId, response: Response, ctx: ContextDep, engine: EngineDep
) -> ProfileDeletedBody:
    deleted = await engine.delete_profile(ctx, profile_id)
    return answered(ProfileDeletedBody.of(deleted), ctx, response, replayed=deleted.replayed)


mount_ownership_routes(router, EntityType.ENGINE_PROFILE)
