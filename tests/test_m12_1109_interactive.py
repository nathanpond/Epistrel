"""#1109 (ADR-235): the Interactive preset's seed, its eval preset and its guarantee-table rows,
without a database (``tests/integration/test_m12_1109_interactive.py`` reads the seeded row).

- ``test_interactive_is_full_with_two_detection_modes``: Interactive's settings are Full's with
  ``verification.extraction_mode = gated`` and ``commitment.salience = declared``, and nothing
  else differs (complement: Full holds ``always`` and ``rules_and_model``); they validate.
- ``test_primary_selection_is_not_a_profile_setting``: ``primary_selection`` stays a story
  setting (ADR-232), so the profile names no such key and the profile schema refuses one
  (422).
- ``test_the_eval_preset_runs_interactive``: ``--preset interactive`` resolves to the seeded
  profile and constants, is not a certified preset, and E-05's declared variant, E-06 and E-10
  apply under it.
- ``test_the_guarantee_table_states_the_differences``: ``docs/guarantees.md``'s Interactive
  section names each difference with Full's value and its metric, and states the
  ``early_delivery`` default it changes (``stream``, ADR-265; #1203: no longer "not in it yet");
  a listed difference that does not hold refuses to render.
"""

from __future__ import annotations

from typing import Any

import pytest

from epistrel.core.errors import InvalidRequest
from epistrel.core.profiles.effective import merged_settings
from epistrel.core.profiles.validate import validate_profile
from epistrel.core.seeds import profiles as seeds
from epistrel.core.settings_schema import StorySettings
from epistrel.evals import presets
from epistrel.evals.index import CERTIFIED_PRESETS
from epistrel.evals.suites import SUITES
from epistrel.tools import guarantees
from epistrel.tools.guarantees import GuaranteeError, SeededProfile

CHANGED = {
    ("verification", "extraction_mode"): ("always", "gated"),
    ("commitment", "salience"): ("rules_and_model", "declared"),
}


def _effective(settings: Any) -> dict[str, Any]:
    found: dict[str, Any] = merged_settings(seeds.profile_defaults(), settings).model_dump(
        mode="json"
    )
    return found


def _leaves(document: dict[str, Any], prefix: tuple[str, ...] = ()) -> dict[tuple[str, ...], Any]:
    out: dict[tuple[str, ...], Any] = {}
    for key, value in document.items():
        if isinstance(value, dict):
            out.update(_leaves(value, (*prefix, key)))
        else:
            out[(*prefix, key)] = value
    return out


def test_interactive_is_full_with_two_detection_modes() -> None:
    interactive = _leaves(_effective(seeds.INTERACTIVE_SETTINGS))
    full = _leaves(_effective(seeds.FULL_SETTINGS))
    differing = {path for path in full if full[path] != interactive.get(path)}
    assert differing == set(CHANGED)
    for path, (before, after) in CHANGED.items():
        assert (full[path], interactive[path]) == (before, after), path
    assert validate_profile(seeds.interactive_settings()).valid
    assert seeds.interactive_settings() == seeds.INTERACTIVE_SETTINGS
    assert seeds.interactive_settings() is not seeds.interactive_settings()
    assert seeds.INTERACTIVE_PRESET_ID not in {
        seeds.LITE_PRESET_ID,
        seeds.STANDARD_PRESET_ID,
        seeds.FULL_PRESET_ID,
        seeds.MAX_PRESET_ID,
    }
    assert {(path, v) for path, v, _ in seeds.INTERACTIVE_DIFFERENCES} == {
        (".".join(p), after) for p, (_, after) in CHANGED.items()
    }


def test_primary_selection_is_not_a_profile_setting() -> None:
    assert "primary_selection" in StorySettings.model_fields
    assert "primary_selection" not in {path[-1] for path in _leaves(seeds.interactive_settings())}
    named = {**seeds.interactive_settings(), "multi_character": {"primary_selection": "addressed"}}
    with pytest.raises(InvalidRequest, match="Extra inputs"):
        validate_profile(named)


def test_the_eval_preset_runs_interactive() -> None:
    assert "interactive" in presets.PRESET_NAMES
    chosen = presets.PRESETS["interactive"]
    assert (chosen.label, chosen.profile_id, chosen.version) == (
        seeds.INTERACTIVE_NAME,
        seeds.INTERACTIVE_PRESET_ID,
        1,
    )
    assert chosen.settings == seeds.INTERACTIVE_SETTINGS
    effective = chosen.effective()
    assert effective.verification.extraction_mode == "gated"
    assert effective.commitment.salience == "declared"
    assert "interactive" not in CERTIFIED_PRESETS
    for name in ("e05_declared", "e06", "e10", "priv_think_leak", "q04"):
        suite = SUITES[name]
        assert (
            presets.needs(
                chosen,
                requires=suite.requires,
                guarantees=suite.guarantees,
                structured=suite.structured,
            )
            == []
        ), name


def test_the_guarantee_table_states_the_differences() -> None:
    page = guarantees.render()
    section = page[page.index("### Interactive") :]
    assert seeds.INTERACTIVE_DESCRIPTION in section
    assert "`early_delivery` unset is `stream` under Interactive (ADR-265)" in section
    assert "not in it yet" not in section
    assert "| `verification.extraction_mode` | `always` | `gated` | NFR-QUAL-10" in section
    assert "| `commitment.salience` | `rules_and_model` | `declared` | NFR-QUAL-4" in section
    full = page[page.index("### Full") : page.index("### Max")]
    assert "What differs from Full" not in full

    wrong = SeededProfile(
        "Wrong",
        seeds.INTERACTIVE_PRESET_ID,
        seeds.FULL_SETTINGS,
        differences=seeds.INTERACTIVE_DIFFERENCES,
    )
    with pytest.raises(GuaranteeError, match="extraction_mode"):
        guarantees._profile(wrong)
