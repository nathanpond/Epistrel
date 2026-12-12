"""Writing a story's settings: ``PATCH /stories/{id}/settings`` (FR-CONC-5,15; #63).

The body is a JSON merge patch (RFC 7396) over ``StorySettings``: a key present changes that
setting, ``null`` resets it to its default, and a key ``StorySettings`` does not define is 422
``validation_error``; one of M2's engine dials, which moved to the story's engine profile (#113,
``SUPERSEDED_STORY_SETTINGS``), is 422 with ``reason: superseded`` and the profile setting that
replaced it (``replacement``; a story overrides it with ``PATCH
/stories/{id}/profile-overrides``). The default output viewpoint is checked against the cast
(``validate_default_viewpoint``: never ``omniscient``, 422 ``viewpoint_unresolved`` for anyone
outside the cast) and stored as ``character:<id>``. A ``simultaneous_tie_break`` of
``state:<name>`` must name a numeric State of the story (#188; 422 ``validation_error``,
``reason: tie_break_state_invalid``). ``delivery = progressive`` with a ``simultaneous``
interaction mode is 422 ``validation_error`` with ``reason: delivery_mode_conflict`` (#1112,
ADR-236), and ``early_delivery`` ``lead`` or ``stream`` without ``delivery = progressive`` is
422 with ``reason: early_delivery_conflict`` (#1164, ADR-258; #1173, ADR-261).

A write that changes anything moves the story's ``config_revision`` by one and records one
``config_changes`` row per changed leaf setting (scope ``story``, the setting's own class,
FR-CONC-15, and the acting principal) through
``record_config_change``, in one transaction under the story row lock, which also records the
write's ``control`` operation and a ``config_changed`` event per row (#64); a write that changes
nothing writes nothing. A prospective setting applies to requests that start after the write;
an interpretive one (``default_output_viewpoint``) also reaches a Lite turn in flight, which is
re-checked at commit (FR-CONC-16). An archived story's settings are read-only (409
``story_archived``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.core.config_changes import ConfigScope, record_config_change
from epistrel.core.enums import StoryStatus
from epistrel.core.errors import InvalidRequest, StoryArchived, StoryNotFound
from epistrel.core.settings_schema import (
    COLUMN_SETTINGS,
    DELIVERY_MODE_CONFLICT,
    EARLY_DELIVERY_CONFLICT,
    SUPERSEDED_STORY_SETTINGS,
    StorySettings,
    flatten,
    merge_patch,
    setting_class,
    state_tie_break_name,
    superseded,
)
from epistrel.core.states import validate_state_tie_break
from epistrel.core.stories import settings_of, split_settings
from epistrel.core.tables import characters, stories
from epistrel.core.viewpoint import validate_default_viewpoint

VIEWPOINT = "default_output_viewpoint"
TIE_BREAK = "simultaneous_tie_break"
DELIVERY = "delivery"
EARLY_DELIVERY = "early_delivery"


@dataclass(frozen=True, slots=True)
class StorySettingsWrite:
    """The story's settings after the write (defaults filled in), its configuration and
    timeline revisions, and whether anything changed."""

    settings: dict[str, Any]
    config_revision: int
    timeline_revision: int
    changed: bool
    replayed: bool = False
    """``True`` when an ``Idempotency-Key`` retry returned this stored result (#61)."""


def check_keys(patch: Mapping[str, Any]) -> None:
    """422 for a key ``StorySettings`` does not define (the patch would be silently kept), and
    for one of M2's engine dials (#113)."""
    for key in patch:
        if key in SUPERSEDED_STORY_SETTINGS:
            raise superseded(key, f"body.{key}")
        if key not in StorySettings.model_fields:
            raise InvalidRequest(
                f"{key!r} is not a story setting", {"field": f"body.{key}", "reason": "unknown"}
            )


def _validated(document: Mapping[str, Any]) -> StorySettings:
    try:
        return StorySettings.model_validate(document)
    except ValidationError as exc:
        found = InvalidRequest.from_errors(exc.errors(), prefix=("body",))
        if any(e.get("type") == DELIVERY_MODE_CONFLICT for e in exc.errors()):
            # #1112 (ADR-236): progressive delivery with a simultaneous interaction mode.
            raise InvalidRequest(
                found.message,
                {**found.details, "field": f"body.{DELIVERY}", "reason": DELIVERY_MODE_CONFLICT},
            ) from None
        if any(e.get("type") == EARLY_DELIVERY_CONFLICT for e in exc.errors()):
            # #1164 (ADR-258): early delivery without progressive delivery.
            raise InvalidRequest(
                found.message,
                {
                    **found.details,
                    "field": f"body.{EARLY_DELIVERY}",
                    "reason": EARLY_DELIVERY_CONFLICT,
                },
            ) from None
        raise found from None


def _dump(settings: StorySettings) -> dict[str, Any]:
    return {
        name: value
        for name, value in settings.model_dump(mode="json").items()
        if name in StorySettings.model_fields
    }


async def update_story_settings(
    db: AsyncEngine, story_id: str, patch: Mapping[str, Any], *, principal: str
) -> StorySettingsWrite:
    """Apply ``patch`` to the story's settings; see the module docstring."""
    check_keys(patch)
    tie_break = patch.get(TIE_BREAK)
    async with db.begin() as conn:
        row = (
            await conn.execute(
                select(
                    stories.c.settings,
                    stories.c.turn_concurrency,
                    stories.c.turn_queue_max,
                    stories.c.config_revision,
                    stories.c.timeline_revision,
                    stories.c.status,
                )
                .where(stories.c.id == story_id)
                .with_for_update()
            )
        ).one_or_none()
        if row is None:
            raise StoryNotFound(f"story {story_id} does not exist", {"story_id": story_id})
        if state_tie_break_name(tie_break) is not None:
            # #188 (FR-MULTI-8): the designated State is a numeric State of the story.
            await validate_state_tie_break(conn, story_id, tie_break, field=f"body.{TIE_BREAK}")
        current_document = settings_of(row)
        current = _dump(_validated(current_document))
        wanted_document = merge_patch(current_document, patch)
        if patch.get(VIEWPOINT) is not None:
            cast = await conn.execute(
                select(characters.c.id).where(characters.c.story_id == story_id)
            )
            wanted_document[VIEWPOINT] = validate_default_viewpoint(
                patch[VIEWPOINT], {r.id for r in cast}, field=f"body.{VIEWPOINT}"
            )
        wanted = _dump(_validated(wanted_document))
        changed = {k for k in wanted if wanted[k] != current.get(k)}
        config_revision = int(row.config_revision)
        if not changed:
            return StorySettingsWrite(
                current, config_revision, int(row.timeline_revision), changed=False
            )
        if row.status == StoryStatus.ARCHIVED.value:
            raise StoryArchived(
                f"story {story_id} is archived; unarchive it to change it", {"story_id": story_id}
            )
        config_revision += 1
        kept = {k: v for k, v in dict(row.settings or {}).items() if k not in wanted}
        document, columns = split_settings(wanted)
        await conn.execute(
            update(stories)
            .where(stories.c.id == story_id)
            .values(
                settings={**kept, **document},
                config_revision=config_revision,
                **{name: columns.get(name) for name in COLUMN_SETTINGS},
            )
        )
        old_leaves = flatten(StorySettings, current)
        new_leaves = flatten(StorySettings, wanted)
        for name in sorted(k for k in new_leaves if new_leaves[k] != old_leaves.get(k)):
            await record_config_change(
                conn,
                config_revision=config_revision,
                setting=name,
                old=old_leaves.get(name),
                new=new_leaves[name],
                actor=principal,
                change_class=setting_class(StorySettings, name),
                scope=ConfigScope.STORY,
                scope_id=story_id,
            )
    return StorySettingsWrite(wanted, config_revision, int(row.timeline_revision), changed=True)


__all__ = ["StorySettingsWrite", "check_keys", "merge_patch", "update_story_settings"]
