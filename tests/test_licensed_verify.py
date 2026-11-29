"""#1060's licence through ``verify_detected`` and ``Verifier.verify`` (no database; the played
turns are ``tests/integration/test_m12_1060_licensed.py``, the text rules
``tests/test_licensed.py``). Bobby is the licensed speaker; every claim is his ``do``.

- ``test_a_licensed_uncertain_claim_passes`` (#1095): a *normalizable* claim that ends
  uncertain (Boston, world knowledge, at ``verification.level = extraction``) takes ``pass``
  when licensed and is not repaired; unlicensed it takes the profile's ``repair``. Neither
  becomes a canon request (a licensed claim never canonizes).
- ``test_a_licensed_claim_canon_refutes_is_still_repaired`` (#1095, ADR-222's "What still
  repairs"): licensed or not, a contradicted claim (the garden while canon has him in the
  kitchen) and a denied one (Ann's whereabouts, another character's secret: ``unpermitted``)
  need repair, with the verdict's own disposition (``None``), never ``pass``.
- ``test_a_licensed_protected_value_is_still_repaired`` (#1093): a protected-content claim in
  a licensed beat, unnormalizable (``protected_value``) or normalized, is repaired under both
  ``directive_support`` values.
- ``test_the_licence_ends_with_its_claim`` (#1096): in one ``verify_detected`` call, an
  unlicensed unnormalizable claim after a licensed normalized one is repaired (the context
  variable the licence sets is reset).
- ``test_a_licensed_compound_claim_passes_whole`` (#1096): a partly covered claim whose
  remainder is uncertain passes as a whole when licensed, not only its remainder.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any, cast

import pytest

from epistrel.core.membership import Position as NarrativePosition
from epistrel.core.membership import step_of
from epistrel.core.propositions.vocabulary import CORE_BY_NAME
from epistrel.core.verify.detect import DetectedClaim, Detection
from epistrel.core.verify.normalize import Unnormalizable
from epistrel.core.verify.permission import Denied, EntityInfo, Reason
from epistrel.core.verify.rules import Holder, Verdict, VerdictKind, VerdictReason
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.verify import extraction
from epistrel.orchestrator.verify.extraction import CheckedClaim, DetectionOutcome
from epistrel.orchestrator.verify.licensed import directed
from epistrel.orchestrator.verify.verifier import RecordsSource, Verifier, VerifyConfig
from tests import verify_support as vs
from tests.test_u_04 import HOUSE, KITCHEN, NAMES

OHIO = vs.prop(vs.BOBBY, vs.LOCATED_AT, vs.OHIO, vs.years(2010, 2014))
BOSTON = vs.prop(vs.BOBBY, vs.LOCATED_AT, vs.BOSTON, vs.years(2011, 2012))
GARDEN = vs.prop(vs.BOBBY, vs.LOCATED_AT, vs.GARDEN, vs.span(50, 60))
ANN = vs.prop(vs.ANN, vs.LOCATED_AT, vs.GARDEN, vs.span(0, 10))


def _verifier(*canon: object) -> Verifier:
    source = RecordsSource(
        vs.records(*canon),  # type: ignore[arg-type]
        vs.REGISTRY,
        entity_names=NAMES,
        entities={
            vs.BOBBY: EntityInfo(vs.BOBBY, "person", vs.BOBBY),
            vs.ANN: EntityInfo(vs.ANN, "person", vs.ANN),
            vs.KITCHEN: EntityInfo(vs.KITCHEN, "place"),
        },
        placed=frozenset({vs.BOBBY}),
    )
    return Verifier(source, VerifyConfig(level="extraction"), models=None, budget=TurnBudget())


def _claim(proposition: object = None, **fields: object) -> DetectedClaim:
    found = DetectedClaim(
        span=(2, 0, 5),
        layer="extraction",
        category="extracted",
        channel="do",
        speaker=vs.BOBBY,
        proposition=proposition,  # type: ignore[arg-type]
    )
    return replace(found, **fields)  # type: ignore[arg-type]


async def _checked(
    v: Verifier, *claims: DetectedClaim, licensed: Callable[[DetectedClaim], bool] | None
) -> list[CheckedClaim]:
    return await extraction.verify_detected(
        v, DetectionOutcome(Detection(claims, ())), (1, 0), operation_id="op", licensed=licensed
    )


def _always(_: DetectedClaim) -> bool:
    return True


@pytest.mark.parametrize("licensed", [True, False])
async def test_a_licensed_uncertain_claim_passes(licensed: bool) -> None:
    v = _verifier(OHIO)
    (checked,) = await _checked(v, _claim(BOSTON), licensed=_always if licensed else None)
    assert checked.result is not None
    assert (checked.result.kind, checked.result.reason) == (
        VerdictKind.UNCERTAIN,
        VerdictReason.WORLD_KNOWLEDGE,
    )
    assert checked.result.disposition == ("pass" if licensed else "repair")
    assert checked.result.needs_repair is not licensed
    assert v.canon_requests() == []


@pytest.mark.parametrize("licensed", [True, False])
async def test_a_licensed_claim_canon_refutes_is_still_repaired(licensed: bool) -> None:
    v = _verifier(KITCHEN, *HOUSE)
    contradicted, denied = await _checked(
        v, _claim(GARDEN), _claim(ANN), licensed=_always if licensed else None
    )
    assert contradicted.result is not None
    assert contradicted.result.kind is VerdictKind.CONTRADICTED
    assert (contradicted.result.needs_repair, contradicted.result.disposition) == (True, None)
    assert denied.result is not None
    assert denied.result.permission == Denied(Reason.OTHER_CHARACTER_SECRET)
    assert (denied.result.needs_repair, denied.result.repair_tag) == (True, "unpermitted")
    assert denied.result.disposition is None
    assert v.canon_requests() == []


@pytest.mark.parametrize("mode", ["support", "selfonly"])
@pytest.mark.parametrize("normalized", [True, False])
async def test_a_licensed_protected_value_is_still_repaired(mode: str, normalized: bool) -> None:
    def licensed(_: DetectedClaim) -> bool:
        # The beat a directive bears on, under the story's mode: the licence holds.
        return directed("takes the idol", ["Take the idol."], mode=mode, about_actor=True)  # type: ignore[arg-type]

    assert licensed(_claim())
    v = _verifier(OHIO)
    claim = _claim(
        BOSTON if normalized else None,
        layer="detector",
        category="protected_content",
        protected_ref="fact:x",
        unnormalized=None
        if normalized
        else Unnormalizable(VerdictReason.UNRESOLVED_ENTITY, "protected_value"),
    )
    (checked,) = await _checked(v, claim, licensed=licensed)
    assert checked.result is not None
    assert checked.result.needs_repair, checked.result
    assert checked.result.disposition != "pass"


async def test_the_licence_ends_with_its_claim() -> None:
    v = _verifier(OHIO)
    first = _claim(BOSTON)
    second = _claim(unnormalized=Unnormalizable(VerdictReason.UNRESOLVED_ENTITY))
    licensed, unlicensed = await _checked(v, first, second, licensed=lambda c: c is first)
    assert licensed.result is not None
    assert licensed.result.disposition == "pass"
    assert unlicensed.result is not None
    assert (unlicensed.result.disposition, unlicensed.result.needs_repair) == ("repair", True)


@pytest.mark.parametrize("licensed", [True, False])
async def test_a_licensed_compound_claim_passes_whole(licensed: bool) -> None:
    # Ohio 0-50 covers the first part; Boston 60-100 leaves the rest uncertain (world knowledge).
    v = _verifier(
        vs.prop(vs.BOBBY, vs.LOCATED_AT, vs.OHIO, vs.span(0, 50)),
        vs.prop(vs.BOBBY, vs.LOCATED_AT, vs.BOSTON, vs.span(60, 100)),
    )
    claim = _claim(vs.prop(vs.BOBBY, vs.LOCATED_AT, vs.OHIO, vs.span(0, 80)))
    (checked,) = await _checked(v, claim, licensed=_always if licensed else None)
    result = checked.result
    assert result is not None
    assert (result.kind, result.verdict.reason) == (
        VerdictKind.UNCERTAIN,
        VerdictReason.PARTIAL_COVERAGE,
    )
    (part,) = result.sub_results
    assert part.verdict.reason is VerdictReason.WORLD_KNOWLEDGE
    expected = "pass" if licensed else "repair"
    assert (result.disposition, part.disposition) == (expected, expected)
    assert result.needs_repair is not licensed


class _Beliefs:
    """#166's inputs for a hallucination with no database: the speaker holds a belief the claim
    contradicts (``check``), that belief is open (not ``secret``), nothing beyond the speaker's
    view settles the claim (``hidden``) and nothing licenses it (``licence``)."""

    settings: object = None

    def position(self, position: tuple[int, int] | None) -> NarrativePosition | None:
        if position is None:
            return None
        turn, beat = position
        return NarrativePosition(turn, 0, 0, beat, step_of(beat))

    async def check(self, claim: object, believer: str, at: object) -> Verdict:
        return Verdict(VerdictKind.CONTRADICTED, holder=Holder.belief(believer), position=at)

    async def strongest(self, belief_ids: object) -> tuple[str, ...]:
        return ("belief:ohio",)

    async def own_age(self, claim: object, believer: str) -> bool:
        return False

    async def secret(self, belief_ids: object) -> bool:
        return False

    async def hidden(self, claim: object, believer: str, at: object) -> None:
        return None

    async def licence(self, claim: object, believer: str, at: object, cites: object) -> None:
        return None

    async def fiat_known(self, claim: object, character: str | None, at: object) -> bool:
        return False


@pytest.mark.parametrize("licensed", [True, False])
async def test_a_licensed_hallucination_is_still_repaired(licensed: bool) -> None:
    """#1098 (ADR-222's "What still repairs"): Bobby's sincere ``say`` that he was in Boston,
    which canon leaves open (uncertain: world knowledge) and his own open belief (Ohio)
    contradicts, with nothing licensing it: #166's hallucination. Licensed, its uncertain verdict
    takes ``pass``, and it is still repaired as a hallucination and never canonized."""
    v = _verifier(OHIO)
    v.beliefs = cast(Any, _Beliefs())
    (checked,) = await _checked(
        v, _claim(BOSTON, channel="say"), licensed=_always if licensed else None
    )
    result = checked.result
    assert result is not None
    assert result.kind is VerdictKind.UNCERTAIN
    assert result.disposition == ("pass" if licensed else "repair")
    assert result.speech is not None
    assert result.speech.decision.classification == "hallucination_repaired"
    assert result.hallucinated
    assert (result.needs_repair, result.repair_tag) == (True, "hallucination")
    assert v.canon_requests() == []


@pytest.mark.parametrize("licensed", [True, False])
async def test_a_licensed_compound_claim_ending_novel_takes_no_licence(licensed: bool) -> None:
    """#1099 (2), #1096's scope: Ohio 0-50 covers the first part of "Ohio 0-80"; canon holds
    nothing of the rest, so the remainder and the aggregate end ``novel``. The licence's
    ``pass`` is for an uncertain aggregate only: this one takes no disposition, licensed or
    not. (A contradicted part decides the whole claim outright, never as a remainder.)"""
    v = _verifier(vs.prop(vs.BOBBY, vs.LOCATED_AT, vs.OHIO, vs.span(0, 50)))
    claim = _claim(vs.prop(vs.BOBBY, vs.LOCATED_AT, vs.OHIO, vs.span(0, 80)))
    (checked,) = await _checked(v, claim, licensed=_always if licensed else None)
    result = checked.result
    assert result is not None
    assert (result.kind, result.verdict.reason) == (
        VerdictKind.NOVEL,
        VerdictReason.PARTIAL_COVERAGE,
    )
    (part,) = result.sub_results
    assert part.kind is VerdictKind.NOVEL
    assert (result.disposition, part.disposition) == (None, None)


@pytest.mark.parametrize("licensed", [True, False])
async def test_a_licensed_word_toward_an_off_scene_character_is_repaired(licensed: bool) -> None:
    """#1099 (4), #979/#1019: Bobby's licensed ``do`` that he speaks to Ann, who is not in the
    turn's present set. The toward-another-character exception needs the other present, so the
    claim is denied and repaired, licence or not, never canonized."""
    v = _verifier()
    v.present = frozenset({vs.BOBBY})
    spoke = vs.prop(vs.BOBBY, CORE_BY_NAME["spoke_to"].id, vs.ANN, vs.span(0, None))
    (checked,) = await _checked(v, _claim(spoke), licensed=_always if licensed else None)
    result = checked.result
    assert result is not None
    assert result.denied is not None, result
    assert (result.needs_repair, result.repair_tag) == (True, "unpermitted")
    assert result.disposition != "pass"
    assert v.canon_requests() == []
