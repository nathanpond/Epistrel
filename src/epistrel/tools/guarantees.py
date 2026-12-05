"""Render the guarantee table (``docs/guarantees.md``) from ``GUARANTEES`` (FR-VERIFY-15,
FR-PROF-12, FR-MODEL-2; #132).

    uv run python -m epistrel.tools.guarantees --check   # exit 1 when the file is stale
    uv run python -m epistrel.tools.guarantees --write   # regenerate it

The document states the boundary (*the model proposes; the engine validates structured claims,
effects, and permissions*), then one table of every step (its kind, its metric or
``unmeasured``, and the modules it needs), then one table per preset (Lite, Standard, Full,
Max and Interactive at their latest versions, read from ``core.seeds.profiles`` over the
deployment's seeded defaults, with no database; #227, #1109) saying which steps it provides (a
preset that names its differences from Full lists each with how it is measured), with the
guarantees it does not provide in prose, where its perception is ``none`` that no audience
filtering applies, and under ``lite`` the story settings whose only effect is a prompt
instruction (``core.genesis.settings_map.PROMPT_ONLY``: ``player_authority``) and that the clock
and States run only in their prompt-only, unverified forms (FR-LITE-5; #203).

Rendering refuses a table that does not hold together (``GuaranteeError``), so ``--check`` and
``--write`` both fail:

- a model purpose the Orchestrator's registry delivers has no model-dependent row (C-14: every
  delivered purpose is listed with its metric, or as unmeasured);
- a row names a purpose the registry does not know, or a metric that is neither ``unmeasured``
  nor an NFR-QUAL id docs/03 defines; a model-dependent row has no metric, or a deterministic one
  has one;
- a row needs an undelivered module without saying which milestone delivers it, or says so of a
  step that is delivered;
- a preset's listed difference from Full does not hold (its value is not the listed one, or is
  Full's).

CI runs ``--check`` in the ``lint`` job, byte for byte. Like the capability map, it reads docs/03,
so it runs from a checkout of the repository.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tools.gates.spec import load_spec

from epistrel.core.genesis.settings_map import PROMPT_ONLY
from epistrel.core.profiles import schema
from epistrel.core.profiles.effective import merged_settings
from epistrel.core.profiles.guarantees import (
    BOUNDARY,
    GUARANTEE,
    GUARANTEES,
    PRIVACY_CONTROL,
    PRIVACY_CONTROL_DETAIL,
    UNMEASURED,
    GuaranteeRow,
    Kind,
)
from epistrel.core.profiles.schema import ProfileSettings
from epistrel.core.seeds import profiles as seeds
from epistrel.orchestrator.models import registry
from epistrel.tools.generated import REPO_ROOT
from epistrel.tools.generated import main as generated_main

TABLE_PATH = REPO_ROOT / "docs" / "guarantees.md"
SPEC_PATH = REPO_ROOT / "docs" / "03-requirements-spec.md"
PROG = "epistrel.tools.guarantees"
QUALITY_PREFIX = "NFR-QUAL-"
AUDIENCE = "audience_filtering"


OUTSIDE = """\
**Voice fidelity and plot adherence are not guaranteed** (NFR-QUAL-13). The engine delivers
them structurally: every character render's context carries that character's definition
(personality, dispositions, interaction style, sample dialogue), and the director's context
carries the story's hooks, objectives, guidance and planned reveals (C-25). How the output then
reads is measured as signals only (E-13: repetition, length accuracy, judge-scored voice
consistency and story-driver adherence, NFR-QUAL-15), never floored or gated. The only prose
floor is NFR-QUAL-14 (E-12): an aggregate, relative target that the engine's own interventions
(repairs, composition, polish) are not preferred less than the model's first draft, judged by a
calibrated quality judge. Individual messages may still read worse than their drafts."""
"""The section on what stays outside the guarantee (NFR-QUAL-13; #158)."""


class GuaranteeError(Exception):
    """The table does not hold together (see the module docstring)."""


@dataclass(frozen=True, slots=True)
class SeededProfile:
    """A profile the table is published for: its name, id, latest version and that version's
    settings as seeded."""

    name: str
    profile_id: str
    settings: Mapping[str, Any]
    version: int = 1
    description: str | None = None
    """What the profile is for, published above its table (#1109: profiles have no description
    column)."""
    differences: tuple[tuple[str, Any, str], ...] = ()
    """The settings it changes from Full (path, value, how the difference is measured), listed
    under its description with Full's value beside each (#1109)."""

    def effective(self) -> ProfileSettings:
        """Its settings over the deployment's seeded defaults, as a fresh deployment runs it."""
        return merged_settings(seeds.profile_defaults(), self.settings)


SEEDED: tuple[SeededProfile, ...] = (
    SeededProfile(seeds.LITE_NAME, seeds.LITE_PRESET_ID, seeds.LITE_SETTINGS),
    SeededProfile(seeds.STANDARD_NAME, seeds.STANDARD_PRESET_ID, seeds.STANDARD_SETTINGS),
    SeededProfile(seeds.FULL_NAME, seeds.FULL_PRESET_ID, seeds.FULL_SETTINGS, seeds.FULL_VERSION),
    SeededProfile(seeds.MAX_NAME, seeds.MAX_PRESET_ID, seeds.MAX_SETTINGS),
    SeededProfile(
        seeds.INTERACTIVE_NAME,
        seeds.INTERACTIVE_PRESET_ID,
        seeds.INTERACTIVE_SETTINGS,
        description=seeds.INTERACTIVE_DESCRIPTION,
        differences=seeds.INTERACTIVE_DIFFERENCES,
    ),
)
"""The presets (FR-PROF-3; #227), in the order Lite, Standard, Full, Max, Interactive (#1109),
each at its latest version as seeded (Full is the seeded ``Structured`` row's version 4; its
earlier versions are not published)."""

QUALIFIERS_NOTE = (
    "Audience filtering at `co_location` routes each beat to the characters present: the "
    "whisper, aside and eavesdrop qualifiers (FR-TURN-10) are not applied, so a whispered or "
    "aside line reaches everyone in the place."
)
"""The footnote under a table whose perception is ``co_location`` (Standard; #227)."""


def problems(
    rows: Sequence[GuaranteeRow] = GUARANTEES,
    *,
    delivered: Sequence[str] | None = None,
    known: Sequence[str] | None = None,
    spec_path: Path = SPEC_PATH,
) -> list[str]:
    """Why ``rows`` cannot be published (empty when they can). ``delivered`` and ``known`` are
    the registry's delivered and known purposes (default: read from it)."""
    if delivered is None:
        delivered = [*registry.DELIVERED, *registry.PORTS]
    delivered = list(delivered)
    if known is None:
        known = [*registry.DELIVERED, *registry.PORTS, *registry.RESERVED]
    defined = {d.id for d in load_spec(spec_path).definitions}
    found: list[str] = []
    ids = [row.id for row in rows]
    found += [f"{row}: two rows have this id" for row in sorted(set(ids)) if ids.count(row) > 1]
    covered = {p for row in rows if row.kind is Kind.model_dependent for p in row.purposes}
    found += [
        f"{purpose}: a delivered model purpose with no model-dependent row"
        for purpose in delivered
        if purpose not in covered
    ]
    for row in rows:
        found += [f"{row.id}: {p!r} is not a model purpose" for p in row.purposes if p not in known]
        if row.kind is Kind.model_dependent:
            if row.metric is None:
                found.append(f"{row.id}: a model-dependent step needs a metric or {UNMEASURED!r}")
            elif row.metric != UNMEASURED and (
                not row.metric.startswith(QUALITY_PREFIX) or row.metric not in defined
            ):
                found.append(f"{row.id}: {row.metric!r} is not an NFR-QUAL requirement")
        elif row.metric is not None:
            found.append(f"{row.id}: a deterministic step has no eval metric")
        if not row.delivered and row.delivered_in is None:
            found.append(f"{row.id}: needs an undelivered module but names no milestone")
        if row.delivered and row.delivered_in is not None:
            found.append(f"{row.id}: is delivered but says {row.delivered_in}")
    return found


def _needs(row: GuaranteeRow) -> str:
    if not row.in_story:
        return "none (outside stories)"
    parts = [need.describe() for need in row.requires]
    if row.setting is not None:
        parts.append(row.setting.describe())
    if row.story_setting is not None:
        parts.append(f"story setting {row.story_setting.describe()}")
    return "; ".join(parts) or "none (every profile)"


def _metric(row: GuaranteeRow) -> str:
    if row.metric is None:
        return "— (tested, not measured)"
    return row.metric


def _purposes(row: GuaranteeRow) -> str:
    return ", ".join(f"`{p}`" for p in row.purposes) or "—"


def _cell(row: GuaranteeRow, effective: ProfileSettings) -> str:
    provided = row.provided(effective)
    if provided is None:
        return "outside stories"
    if provided:
        return "provided"
    if not row.delivered and row.delivered_in is not None:
        return f"not provided ({row.delivered_in})"
    return "not provided"


KIND_LABEL = {Kind.deterministic: "deterministic", Kind.model_dependent: "model-dependent"}


def _value(value: Any) -> str:
    return f"`{value}`"


def _differences(profile: SeededProfile) -> list[str]:
    """What ``profile`` says it is for, and each setting it changes from Full, with Full's value
    and how the difference is measured (``GuaranteeError`` when a listed setting does not hold
    the listed value, or equals Full's)."""
    lines = [profile.description, ""] if profile.description else []
    if not profile.differences:
        return lines
    effective = profile.effective().model_dump(mode="json")
    full = merged_settings(seeds.profile_defaults(), seeds.FULL_SETTINGS).model_dump(mode="json")
    lines += [
        "What differs from Full, and how each difference is measured:",
        "",
        "| Setting | Full | " + profile.name + " | Measured by |",
        "|---|---|---|---|",
    ]
    for path, value, measured in profile.differences:
        found, before = effective, full
        for part in path.split("."):
            found, before = found[part], before[part]
        if found != value or before == value:
            raise GuaranteeError(f"{profile.name}: {path} is {found!r}, Full's {before!r}")
        lines.append(f"| `{path}` | {_value(before)} | {_value(value)} | {measured} |")
    return [*lines, ""]


def _profile(profile: SeededProfile) -> list[str]:
    effective = profile.effective()
    lines = [
        f"### {profile.name}",
        "",
        f"Profile `{profile.profile_id}`, version {profile.version} as seeded.",
        "",
        *_differences(profile),
        "| Step | Id | Kind | Under this profile |",
        "|---|---|---|---|",
    ]
    lines += [
        f"| {row.step} | `{row.id}` | {KIND_LABEL[row.kind]} | {_cell(row, effective)} |"
        for row in GUARANTEES
    ]
    labeled = [row for row in GUARANTEES if row.label is not None]
    missing = [row for row in labeled if not row.provided(effective)]
    held = [row for row in labeled if row.provided(effective)]
    lines.append("")
    if missing:
        names = ", ".join(row.name for row in missing)
        lines += [f"**Not provided under {profile.name}:** {names}.", ""]
    if held:
        names = ", ".join(row.name for row in held)
        lines += [f"**Provided under {profile.name}:** {names}.", ""]
    separation = GUARANTEE["structural_knowledge_separation"]
    if not separation.provided(effective):
        lines += [separation.note, ""]
    audience = GUARANTEE[AUDIENCE]
    if audience.provided(effective) and audience.story_setting is not None:
        lines += [
            f"Audience filtering is provided under the default `{audience.story_setting.path} = "
            f"{audience.story_setting.values[0]}`; a story set to `player_view = story` gets "
            "**no audience filtering** (every beat in full, never a `think` or `latent`).",
            "",
        ]
    if schema.level_of(effective, "pipeline") == "lite":
        prompt_only = ", ".join(f"`{name}`" for name in sorted(PROMPT_ONLY))
        lines += [
            f"Story settings whose only effect under this profile is a prompt instruction: "
            f"{prompt_only}. Under `lite`, `player_authority` (FR-RESP-11) only tells the model "
            "whose actions the player may narrate: nothing checks that the reply honours it.",
            "",
            "Under `lite`, the world clock and States run only in their prompt-only forms "
            "(FR-LITE-5), and nothing about them is checked: the prompt shows the current time, "
            "the scheduled events and the player-visible States' values, the clock advances by "
            "pacing, and States change only through the State API.",
            "",
        ]
    if schema.level_of(effective, "perception") == "co_location":
        lines += [QUALIFIERS_NOTE, ""]
    if not audience.provided(effective) and schema.level_of(effective, "perception") is None:
        lines += [
            "Perception is `none` under this profile, so **no audience filtering applies**: a "
            "character viewpoint still never receives any character's `think` or `latent` "
            "content, and every other beat is returned in full (FR-RESP-12).",
            "",
        ]
    return lines


QUALITY_BOUNDARY_START = "<!-- boundary -->"
QUALITY_BOUNDARY_END = "<!-- /boundary -->"
"""The prose between these markers says what certification means (#233); outside it the
document never says a floor is met or a configuration certified
(``tests/integration/test_c_18_m7.py``)."""


def render(spec_path: Path = SPEC_PATH) -> str:
    """The guarantee table document; ``GuaranteeError`` when the table does not hold together."""
    found = problems(spec_path=spec_path)
    if found:
        raise GuaranteeError("; ".join(found))
    lines = [
        "# Guarantee table",
        "",
        "<!-- Generated by `uv run python -m epistrel.tools.guarantees --write` from",
        "     `epistrel.core.profiles.guarantees.GUARANTEES`; do not edit by hand.",
        "     CI checks it with `--check`. -->",
        "",
        f"**{BOUNDARY}**",
        "",
        f"**{PRIVACY_CONTROL}** {PRIVACY_CONTROL_DETAIL}",
        "",
        "Each step below is either **deterministic**, performed by rules and proven by tests, or",
        "**model-dependent**, performed by a model and measured by the eval metric shown (an",
        "NFR-QUAL requirement), or marked `unmeasured` where no metric is defined yet. A step",
        "applies to a story when every module it needs is on in the story's effective",
        "configuration (FR-PROF-12; see [capability-map.md](capability-map.md)). A step that",
        "needs a module this deployment has not delivered yet names the milestone that delivers",
        "it. Only the claims detected in an output are checked: nothing in this table makes a",
        "claim about the rest of an output's prose.",
        "",
        "The same table is served per profile by `GET /engine-profiles/{id}/guarantees` and,",
        "for a story's effective configuration, by `GET /stories/{id}/guarantees`. The impact",
        "report's `guarantees_lost` names the deterministic rows a change would lose, by id.",
        "",
        QUALITY_BOUNDARY_START,
        "A metric named here is what measures a step, not a claim that its floor is met.",
        "A configuration is certified only by an eval run against its exact fingerprint",
        "(FR-PROF-15,16): `GET /certifications` lists the records, every respond response",
        "states its `quality_status`, and `docs/evals/INDEX.md` publishes each preset's runs.",
        QUALITY_BOUNDARY_END,
        "",
        "## Steps",
        "",
        "| Step | Id | Kind | Metric | Needs | Model purposes |",
        "|---|---|---|---|---|---|",
    ]
    lines += [
        f"| {row.step} | `{row.id}` | {KIND_LABEL[row.kind]} | {_metric(row)} | {_needs(row)} "
        f"| {_purposes(row)} |"
        for row in GUARANTEES
    ]
    lines += ["", "## Notes", ""]
    lines += [
        f"- `{row.id}`: "
        + " ".join(
            x for x in (row.note, f"Lite form: {row.lite_form}." if row.lite_form else "") if x
        )
        for row in GUARANTEES
        if row.note or row.lite_form
    ]
    lines += ["", "## Outside the guarantee: voice and plot", ""]
    lines += OUTSIDE.splitlines()
    lines += ["", "## Per profile", ""]
    for profile in SEEDED:
        lines += _profile(profile)
    return "\n".join(lines).rstrip("\n") + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    """``--check`` or ``--write``; 1 with the reasons when the table does not hold together."""
    try:
        return generated_main(
            argv,
            prog=PROG,
            description="Generate docs/guarantees.md from GUARANTEES.",
            default_path=TABLE_PATH,
            generate=render,
        )
    except GuaranteeError as error:
        print(f"{PROG}: the guarantee table cannot be published: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["SEEDED", "TABLE_PATH", "GuaranteeError", "SeededProfile", "main", "problems", "render"]
