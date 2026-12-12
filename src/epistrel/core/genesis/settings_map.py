"""Which capability each scenario setting needs (FR-SCN-11, FR-PROF-18; #122).

A scenario's ``story_settings_defaults`` (and each role's participation) are stored with the
story whatever its pipeline: a setting whose capability a story materialized at genesis can use
is applied; any other is kept ``inactive`` under ``stories.settings.inactive`` as ``{name:
{value, capability}}``, waiting for the capability, and listed in the creation report. The
usable capabilities (``genesis_capabilities``) are those the deployment has delivered (#106's
``DELIVERED``, as ``catalog.checks.base.delivered_capabilities`` names them) that need no
``structured`` pipeline (FR-PROF-4): the settings and the creation's checks are decided before
the profile is, so they are the Lite view for every story. A structured story's own
materialization (#149, ``core.genesis.structured``) runs the seed checks against its cast.
``player_authority`` (#180) is applied to every story: its structured effects need ``pipeline =
structured`` and under Lite it reaches the model only as a prompt instruction (``prompt_only``),
so it is never ``inactive``.

``SETTING_CAPABILITIES`` maps every ``story_settings_defaults`` field to the capability it
needs, ``None`` for the settings every story is created with (the turn concurrency, the default
output viewpoint, the audit retention, the story-scoped policies, which Lite uses, the arrival
policy, a story setting only the structured permission check reads, #144, kept in place so a
later upgrade finds it, the player view, #177, always active: a no-op wherever perception is
``none``, Lite included, so never ``inactive``, the player authority, #180, prompt-only under
Lite, the co-author knowledge, #598, a no-op under Lite and without partitions, and the
ambiguous-retcon timing, #240, read only by a structured rewrite, the backfill conflict
policy, #230, read when a backfill starts, the automatic illustration mode and its per-turn
cap, #265, which Lite stories use too, the delivery, #1112, and next-speaker speculation,
#1117, both no-ops under Lite, and the object lapse window, #1160, read only by a structured
turn). A
capability no #106 module covers is named by the setting's own area (``providers``). The
build-time check ``unmapped_settings`` keeps the dict complete.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from epistrel.core.catalog.checks.base import delivered_capabilities
from epistrel.core.catalog.scenario_models import StorySettingsDefaults
from epistrel.core.profiles import schema

MULTI_CHARACTER: Final = "multi_character"

SETTING_CAPABILITIES: Final[Mapping[str, str | None]] = {
    "interaction_mode": MULTI_CHARACTER,
    "sequence_order": MULTI_CHARACTER,
    "simultaneous_tie_break": MULTI_CHARACTER,
    "reactive_interjections": MULTI_CHARACTER,
    "primary_selection": MULTI_CHARACTER,
    "max_primaries": MULTI_CHARACTER,
    "turn_concurrency": None,
    "player_authority": None,
    "co_author_knowledge": None,
    "directive_support": None,
    "object_lapse_minutes": None,
    "delivery": None,
    "speculate": None,
    "early_delivery": None,
    "default_output_viewpoint": None,
    "ambiguous_retcon_timing": None,
    "backfill_conflict_policy": None,
    "audit_retention_days": None,
    "allow_new_arrivals": None,
    "player_view": None,
    "policies": None,
    "illustration_mode": None,
    "max_auto_images_per_turn": None,
    "required_providers": "providers",
}
"""Each ``story_settings_defaults`` field and the capability it needs (``None``: applied at
genesis)."""

PROMPT_ONLY: Final[frozenset[str]] = frozenset({"player_authority"})
"""The applied settings whose only Lite effect is a prompt instruction (#180, FR-RESP-11): the
capability map's ``prompt_only`` (#181 lists them)."""

PARTICIPATION: Final = "participation"
"""A role's default participation (``cast.roles[].participation``) is stored as the inactive
setting ``participation.<role id>`` under ``multi_character``."""


def unmapped_settings() -> list[str]:
    """``story_settings_defaults`` fields with no entry in ``SETTING_CAPABILITIES`` (and entries
    naming no field): ``[]`` when the map is complete."""
    fields = set(StorySettingsDefaults.model_fields)
    return sorted(fields ^ set(SETTING_CAPABILITIES))


STRUCTURED: Final = "structured"


def genesis_capabilities() -> frozenset[str]:
    """The capabilities a story's settings may use at genesis (see the module docstring): the
    delivered ones, less the ``structured`` pipeline and every module that requires it at any
    level (read from ``schema.DEPENDENCIES``)."""
    structured_only = {
        rule.module
        for rule in schema.DEPENDENCIES
        if rule.requires == (schema.STRUCTURED,) and not rule.levels and rule.when is None
    }
    return frozenset(
        name
        for name in delivered_capabilities()
        if name != STRUCTURED and name not in structured_only
    )


def is_used(capability: str | None) -> bool:
    """Whether a setting needing ``capability`` is applied to a story at genesis."""
    return capability is None or capability in genesis_capabilities()


__all__ = [
    "MULTI_CHARACTER",
    "PARTICIPATION",
    "PROMPT_ONLY",
    "SETTING_CAPABILITIES",
    "genesis_capabilities",
    "is_used",
    "unmapped_settings",
]
