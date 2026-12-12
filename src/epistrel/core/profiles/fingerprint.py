"""A configuration's fingerprint, the capabilities it enables, and its quality status
(FR-PROF-12,16; #109).

**The fingerprint** identifies an effective configuration for quality purposes. It is
``sha256:`` and the SHA-256 hex digest of the canonical JSON (``canonical_json``: keys sorted,
separators ``(",", ":")``, ``ensure_ascii=False``, floats by their shortest ``repr``, decimals
as strings) of::

    {"profile_version": {"profile_id": ..., "version": n},
     "models": {<purpose>: {"id": ..., "reported_version": ...}, ...},
     "quality_relevant_settings": {<dotted path>: value, ..., "prompt_templates": {...}},
     "engine": {"model_call_revision": n}}

- ``profile_version``: the profile and the version the configuration resolves to.
- ``models``: every model purpose the deployment delivers, with the model id a call for it
  uses (``routed_models``: the configuration's own route, ``models.purposes.<purpose>.model``,
  when it names one, as a profile's model wins over the deployment's, #106 and #325; else the
  one the Orchestrator resolves from ``/admin/model-config``) and the version the provider
  reports (``null`` in M3: no adapter reports one). Endpoints and keys never enter it.
- ``quality_relevant_settings``: every setting the schema tags ``Quality.relevant`` at its
  effective value (a setting the stored document leaves out at its default), and each prompt
  template's SHA-256 under ``prompt_templates`` (FR-PROF-16's "prompt-template versions").
  Settings tagged irrelevant (pinned memories) are not in it, so a story override of one keeps
  the fingerprint; a new profile version is a new fingerprint whatever it changes, since the
  version is an input.
- ``engine``: ``model_call_revision`` (#818, owner's R1 (a); ADR-200), the engine's revision of
  what a model call sends that no template hash or setting captures: Python-held prompt
  strings, token ceilings, provider body extras and the structured-mode choice. Each change to
  one bumps ``MODEL_CALL_REVISION`` in the same PR (``tests/test_model_call_revision.py``
  holds the guarded set), so a certification also covers the engine's model calls.

Core never reads the model configuration or the templates: the Orchestrator resolves them and
the Engine passes them in as ``RuntimeFacts``.

**Capabilities** are the modules a configuration turns on, sorted, each by its name or, at a
level that is not simply on, as ``<module>:<level>`` (``verification:entailment``); the pipeline
is named by its level (``lite``, ``structured``; ``capabilities.capability_names``, #129).
**Quality status** is ``{status}``: ``certified``, ``uncertified`` or ``stale``. A fingerprint
is ``certified`` when a valid certification record matches it (#233,
``core.profiles.certification``; the Orchestrator reads them into ``RuntimeFacts.quality``),
with the certification's id and floors; #234 produces ``stale``. Any other fingerprint is
``uncertified``, never ``stale``.

The guarantees a configuration provides are the guarantee table's (``guarantees.GUARANTEES``,
FR-VERIFY-15; #132), which replaced #109's four guarantee strings here: they are its rows'
display labels.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final

from pydantic import BaseModel, ConfigDict, Field

from epistrel.core.profiles import schema
from epistrel.core.profiles.capabilities import capability_names
from epistrel.core.profiles.schema import ProfileSettings, Quality
from epistrel.core.settings_schema import flatten

FINGERPRINT_PREFIX = "sha256:"
FINGERPRINT_PATTERN = r"^sha256:[0-9a-f]{64}$"
MODEL_CALL_REVISION: Final[int] = 17
"""The engine's model-call revision, a fingerprint input (#818; ADR-200). 2: #735's structured
headroom and api.anthropic.com's ``thinking`` extra (ADR-201). 3: #750's render validation
(cast names resolved, a latent's named holder repaired, the cast in an unknown character's
correction). 4: #939's effect syntax (no ``change`` example on the world clock, and the
time-advance line). 5: #1009's strict wire schema (``$ref``s inlined, ``title``s dropped)
and its per-schema fallback when api.anthropic.com finds the grammar too large. 6: #1014's
per-render repair budget (``repair.max_attempts`` counts each render's regenerations, so a turn
with several renders may send more ``regeneration`` calls); also #996's world-clock
correction (a render's or a regeneration's change to the clock is corrected once with
``CLOCK_CORRECTION``, then dropped); also #941's strict-schema warm-up (one extra
``rewrite_parse`` call per api.anthropic.com endpoint and model at start-up, outside every
request); also #1012's subject image framing (``PURPOSE_TEXT["subject"]`` no longer says
"portrait", and ``image_prompt`` takes the purpose's key as ``kind``); also #1017's
consumer-written subject prompt (no ``image_prompt`` call on that path, the job's
``prompt_source``; the engine-written path sends what it did); also #1013's copied lines (a
turn with several primaries regenerates a beat that repeats another speaker's sentence once,
with the new ``no_copy`` constraint, ``ladder.COPY_CONSTRAINT``); also #978's untracked-mention
pass (an extraction claim naming nothing the story holds takes ``pass``, so its beat sends no
``regeneration`` call for it and the generic constraint is not sent for it). 7: #1059's
narrator kinds (the narrator's render takes an author direction with ``NARRATOR_STEERING``
after it, and a narrator beat of a kind it may not return is corrected once with
``NARRATOR_KIND_CORRECTION``, then dropped). 8: #1060's actor beats (an ``unpermitted``
constraint toward another character names that character, not the speaker; a failing ``do``
beat's fallback is a ``say``; the verifier and the present set read the scene as the turn
starts, so fewer ``regeneration`` calls are sent for a between-turn move). 9: #1060's licensed
claims (ADR-222: an uncertain claim of the actor's beat that echoes its own input, or that a
pending directive bears on under ``directive_support``, takes ``pass``, so its beat sends no
``regeneration`` call for it). 10: round 19 (M12): #1122's steering line (cap 2,000 characters,
steers that do not fit together cut at a word boundary, ``RESOLUTION_STEERING_MAX``); #1092's
foreign beats (a character render's beat attributed to someone else is corrected once with
``FOREIGN_ACTOR_CORRECTION``, then dropped); #1120's per-row ``reasoning`` param (``null``,
every existing row, sends today's bodies). 11: round 20 (M12): #1106's standing
epistemic steer in the character render (``epistemic_steering.j2``); #1107's regeneration
prompt carrying its render's viewpoint sections; #1108's ``declared`` salience fields and
instruction (only under ``commitment.salience: declared``); #1118's batched
``importance_scoring`` (one call per run, ``max_tokens`` 550). 12: round 21 (M12): #1127's
fixture placement (a character's own ``do`` beat at a place the turn minted passes with no
``entailment`` call and no regeneration, ADR-234; no template changed). 13: round 23 (M12):
#1117's ``speculation`` optional kind (last in ``OPTIONAL_PRIORITY``; with ``speculate: on`` a
discarded speculation sends extra render and gate calls, ADR-240; ``off`` sends what it did).
14: round 32 (M12): #1167's opener steer (``structured.render.OPENER_INSTRUCTION``, the
generation input ``opener_instruction``; ADR-259), sent only in the first primary's render of
a progressive turn under ``early_delivery: lead``; every other render sends what it did.
15: round 33 (M12): #1172's ``beat_errors`` (``RenderedBeats._structure``'s per-beat rules
moved, unchanged and in the same order; the corrections a retry sends are the same, byte for
byte: the guard hashes the functions' source, so the move alone changed it).
16: #1178/#1181 (M12; ADR-263): a character's claim naming an entity it cannot know is denied
and repaired, and a protected name matches without its determiner, so more ``regeneration``
calls follow; an ``unpermitted`` constraint about such an entity names it as
``ladder.UNKNOWABLE_SUBJECT``, never by its name (``RepairLadder._constraint``).
17: round 40 (M12): #1198, every branch of ``RepairLadder._constraint`` masks an entity the
speaker cannot know, and a hidden conflict naming one says "Do not settle anything about"
it; #1201, the opener steer's gate is ``structured.render.opener_for`` (unchanged: the first
primary under ``lead`` or ``stream``) and ``models.structured._Loop.request``/``settle`` are
guarded too (added, sending what they did).
Bump it with any
change to what a model call sends that no prompt template hash or quality-relevant setting
captures; ``tests/test_model_call_revision.py`` fails until it moves."""
TEMPLATES_KEY = "prompt_templates"
"""The key of the prompt templates' hashes inside ``quality_relevant_settings``."""


class QualityStatusValue(StrEnum):
    """FR-PROF-16's quality statuses. ``certified``: a certification matches the fingerprint;
    ``uncertified``: none ever has (every configuration in M3); ``stale``: the matching one was
    invalidated since (by a canary eval below a floor, or by drift)."""

    certified = "certified"
    uncertified = "uncertified"
    stale = "stale"


def _absent(value: Any) -> bool:
    return value is None


class QualityStatus(BaseModel):
    """A configuration's quality status (FR-PROF-16). ``certified`` (#233) also names the
    certification (``certification_id``), the floors it passed (``floors_passed``: metric ids)
    and the intervention types NFR-QUAL-14's floor covers and lacks evidence for (E-12); those
    fields are present only when ``certified``, so ``uncertified`` reads ``{status}`` alone."""

    model_config = ConfigDict(
        frozen=True,
        title="QualityStatus",
        json_schema_extra={
            "description": "A configuration's quality status (FR-PROF-16): `certified` with the "
            "certification's id, the floors it passed and the intervention types NFR-QUAL-14's "
            "floor covers and lacks evidence for; `uncertified` or `stale` alone otherwise."
        },
    )

    status: QualityStatusValue
    certification_id: str | None = Field(default=None, exclude_if=_absent)
    floors_passed: tuple[str, ...] | None = Field(default=None, exclude_if=_absent)
    intervention_types_covered: tuple[str, ...] | None = Field(default=None, exclude_if=_absent)
    intervention_types_insufficient: tuple[str, ...] | None = Field(
        default=None, exclude_if=_absent
    )
    invalidated_reason: str | None = Field(default=None, exclude_if=_absent)
    """``stale`` (#234): why the certification was invalidated (``canary``, ``drift``)."""
    failed_floors: tuple[str, ...] | None = Field(default=None, exclude_if=_absent)
    """``stale`` (#234): the floors the canary that invalidated it missed."""


UNCERTIFIED = QualityStatus(status=QualityStatusValue.uncertified)


class ModelIdentity(BaseModel):
    """One model purpose's model as a fingerprint names it: the configured model id, and the
    version the provider reports (``null`` until an adapter reports one)."""

    model_config = ConfigDict(frozen=True)

    id: str | None
    reported_version: str | None = None


@dataclass(frozen=True, slots=True)
class RuntimeFacts:
    """What a fingerprint needs besides the settings, resolved by the Orchestrator: each
    delivered model purpose's model, and each prompt template's SHA-256 by name. ``quality``
    (#233) is the deployment's certified fingerprints, each with its status
    (``core.profiles.certification.certified``, read once with the rest): a fingerprint it does
    not name is ``uncertified``."""

    models: Mapping[str, ModelIdentity]
    templates: Mapping[str, str]
    quality: Mapping[str, QualityStatus] = field(default_factory=dict)
    versions: Mapping[str, str] = field(default_factory=dict)
    """#234: each model's latest reported version, by model id."""
    model_call_revision: int = MODEL_CALL_REVISION
    """#818: the engine's model-call revision the fingerprint covers (``MODEL_CALL_REVISION``)."""


def routed_models(
    models: Mapping[str, ModelIdentity],
    settings: ProfileSettings,
    versions: Mapping[str, str] | None = None,
) -> dict[str, ModelIdentity]:
    """``models`` (the deployment's, as the Orchestrator resolves them) under ``settings``'
    routes: a purpose whose route names a model uses that model (with its latest reported
    version, #234), the others keep theirs. A route for a purpose ``models`` does not list adds
    nothing."""
    found = dict(models)
    for purpose, route in settings.models.purposes.items():
        if purpose in found and route.model is not None:
            found[purpose] = ModelIdentity(
                id=route.model, reported_version=(versions or {}).get(route.model)
            )
    return found


@dataclass(frozen=True, slots=True)
class Stamp:
    """What every respond response, effective-configuration read and impact report states about
    a configuration (FR-PROF-16): its fingerprint, the capabilities it enables, and its quality
    status; and the model each purpose uses under it (``routed_models``)."""

    fingerprint: str
    capabilities: tuple[str, ...]
    quality_status: QualityStatus
    models: Mapping[str, ModelIdentity]

    def record(self, profile_id: str, version: int) -> dict[str, Any]:
        """What an operation records in ``config_revisions`` beside its revisions (#112 reads
        it): the fingerprint, the profile and version, each purpose's model, the quality status
        and the capabilities."""
        return {
            "fingerprint": self.fingerprint,
            "profile": profile_id,
            "profile_version": version,
            "models": {
                purpose: model.model_dump(mode="json")
                for purpose, model in sorted(self.models.items())
            },
            "quality_status": self.quality_status.model_dump(mode="json"),
            "capabilities": list(self.capabilities),
        }


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(f"{type(value).__name__} is not JSON")


def canonical_json(value: Any) -> str:
    """``value`` as one text whatever its key order (see the module docstring)."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_json_default
    )


def capabilities(settings: ProfileSettings) -> tuple[str, ...]:
    """The capabilities ``settings`` enables, sorted: each module on, by name or as
    ``<module>:<level>``, and the pipeline by its level (``capabilities.capability_names``)."""
    return capability_names(settings)


RELEVANT_PATHS: frozenset[str] = frozenset(
    path for path, tags in schema.setting_tags().items() if tags.quality is Quality.relevant
)
"""Every setting the schema tags quality-relevant, by dotted path."""


def quality_relevant_settings(
    settings: ProfileSettings, templates: Mapping[str, str]
) -> dict[str, Any]:
    """Every quality-relevant setting by dotted path, at its value under ``settings``, and the
    prompt templates' hashes."""
    values = flatten(ProfileSettings, settings.model_dump(mode="json"))
    relevant: dict[str, Any] = {
        path: value for path, value in values.items() if path in RELEVANT_PATHS
    }
    relevant[TEMPLATES_KEY] = dict(templates)
    return relevant


def fingerprint(
    *, profile_id: str, version: int, settings: ProfileSettings, facts: RuntimeFacts
) -> str:
    """The configuration's fingerprint (see the module docstring)."""
    models = routed_models(facts.models, settings, facts.versions)
    document = {
        "profile_version": {"profile_id": profile_id, "version": version},
        "models": {purpose: model.model_dump(mode="json") for purpose, model in models.items()},
        "quality_relevant_settings": quality_relevant_settings(settings, facts.templates),
        "engine": {"model_call_revision": facts.model_call_revision},
    }
    digest = hashlib.sha256(canonical_json(document).encode("utf-8")).hexdigest()
    return f"{FINGERPRINT_PREFIX}{digest}"


def stamp(
    *, profile_id: str, version: int, settings: ProfileSettings, facts: RuntimeFacts
) -> Stamp:
    """The configuration's fingerprint, capabilities and quality status (``facts.quality``'s
    for the fingerprint, else ``uncertified``)."""
    found = fingerprint(profile_id=profile_id, version=version, settings=settings, facts=facts)
    return Stamp(
        fingerprint=found,
        capabilities=capabilities(settings),
        quality_status=facts.quality.get(found, UNCERTIFIED),
        models=routed_models(facts.models, settings, facts.versions),
    )


__all__ = [
    "FINGERPRINT_PATTERN",
    "FINGERPRINT_PREFIX",
    "MODEL_CALL_REVISION",
    "RELEVANT_PATHS",
    "TEMPLATES_KEY",
    "UNCERTIFIED",
    "ModelIdentity",
    "QualityStatus",
    "QualityStatusValue",
    "RuntimeFacts",
    "Stamp",
    "canonical_json",
    "capabilities",
    "fingerprint",
    "quality_relevant_settings",
    "routed_models",
    "stamp",
]
