"""Unit checks of ``core.verify.permission`` outside the M4 parts (#144): #180's co-author
exception (which replaced M4's stub), #176's reactive exception, #519's hand-over exception,
#979's toward-another-character exception, and the reason precedence. S-NOVELTY-PERMISSION's
M4 matrix is in ``tests/scenario/test_s_novelty_permission.py``."""

from __future__ import annotations

from types import SimpleNamespace
from typing import cast

import pytest

from epistrel.core.propositions.model import (
    Granularity,
    Instant,
    Interval,
    Layer,
    Polarity,
    Predicate,
    Proposition,
)
from epistrel.core.propositions.vocabulary import CORE_BY_NAME
from epistrel.core.verify import permission as pm
from epistrel.core.verify import speech_acts
from epistrel.core.verify.permission import (
    Asserter,
    Basis,
    Denied,
    EntityInfo,
    PermissionFacts,
    Permitted,
    Reason,
)
from epistrel.core.verify.rules import VerdictKind
from epistrel.orchestrator.epistemic import speech
from epistrel.orchestrator.verify.extraction import CheckedClaim
from tests import novelty_support as ns
from tests.scenario.test_s_novelty_permission import (
    BOBBY,
    CAL,
    CAMP,
    ENTITIES,
    JENNI,
    KITCHEN,
    decide,
)


def test_co_author_exception() -> None:
    """#180 (FR-RESP-11) replaces M4's stub: ``co_author`` player input narrating another
    character's observable action (where he is, what he holds, that he spoke) is permitted with
    basis ``co_author`` and canonized with provenance ``player``; his backstory is still
    ``player_authority`` (the player text stands, never canon, never repaired), and so is
    anything about another human's character. Plain player input keeps M4's denial."""
    co_author = Asserter("co_author", CAL)
    assert decide(BOBBY, "located_at", KITCHEN, co_author) == Permitted(Basis.CO_AUTHOR)
    assert decide(BOBBY, "spoke_to", JENNI, co_author) == Permitted(Basis.CO_AUTHOR)
    backstory = decide(BOBBY, "attended_program", CAMP, co_author)
    assert backstory == Denied(Reason.PLAYER_AUTHORITY)
    assert isinstance(backstory, Denied)
    assert not backstory.repaired
    assert decide(BOBBY, "located_at", KITCHEN, Asserter("player", CAL)) == Denied(
        Reason.PLAYER_AUTHORITY
    )
    assert decide(BOBBY, "located_at", KITCHEN, co_author, protected=True) == Denied(
        Reason.PROTECTED_CONTENT
    )
    assert decide(BOBBY, "located_at", KITCHEN, co_author, locked=True) == Denied(
        Reason.LOCKED_CANON
    )
    assert co_author.provenance.value == "player"
    assert Asserter("reactive", JENNI, reactor=BOBBY).provenance.value == "render"


def test_reactive_exception() -> None:
    """#176 (FR-MULTI-9): Jenni's render narrating Bobby's reaction. That he spoke (to her) is
    his observable reaction (``reactive``); a placement change, his backstory, or anything
    about the player through him is not (repaired as the narrator's render would be). A
    reactive asserter names its reactor."""
    narrated = Asserter("reactive", JENNI, reactor=BOBBY)
    assert decide(BOBBY, "spoke", None, narrated) == Permitted(Basis.REACTIVE)
    assert decide(BOBBY, "spoke_to", JENNI, narrated) == Permitted(Basis.REACTIVE)
    assert decide(BOBBY, "located_at", KITCHEN, narrated) == Denied(Reason.OTHER_CHARACTER_SECRET)
    assert decide(BOBBY, "attended_program", CAMP, narrated) == Denied(
        Reason.OTHER_CHARACTER_SECRET
    )
    assert decide(BOBBY, "spoke_to", CAL, narrated) == Denied(Reason.PLAYER_CHARACTER)
    with pytest.raises(ValueError, match="reactor"):
        Asserter("reactive", JENNI)


def test_reason_precedence() -> None:
    """One code per denial, in the documented order (``state_change`` never fires in M4)."""
    assert tuple(Reason) == pm.PRECEDENCE
    assert pm.PRECEDENCE[:3] == (
        Reason.EXTERNAL_VALUE,
        Reason.LOCKED_CANON,
        Reason.STATE_CHANGE,
    )
    assert pm.PRECEDENCE[-1] is Reason.PROTECTED_CONTENT


KEY = "01JD00000000000000000000K1"
"""An item no modeled character is (absent from ``ENTITIES``: world texture)."""


def test_hand_over_exception() -> None:
    """#519 (owner's option (c), FR-VERIFY-11): Jenni's render handing Cal (the player's
    character) the key is her own action, so ``holds(Cal, key)`` with the detected giver Jenni
    is permitted (``own``). Every other claim about Cal is unchanged and stays
    ``player_character``: no giver ("Cal picks up the key", Cal acting), another character as
    the giver (Bobby), another render than the giver's, a director pass, a modeled character
    as the "item", a placement, and a negated ``holds``. Protected content and locked canon
    still win."""
    jenni = Asserter("character", JENNI)
    assert decide(CAL, "holds", KEY, jenni, giver=JENNI) == Permitted(Basis.OWN)
    assert decide(CAL, "holds", KEY, jenni) == Denied(Reason.PLAYER_CHARACTER)
    assert decide(CAL, "holds", KEY, jenni, giver=BOBBY) == Denied(Reason.PLAYER_CHARACTER)
    bobby = Asserter("character", BOBBY)
    assert decide(CAL, "holds", KEY, bobby, giver=JENNI) == Denied(Reason.PLAYER_CHARACTER)
    director = Asserter("director")
    assert decide(CAL, "holds", KEY, director, giver=JENNI) == Denied(Reason.PLAYER_CHARACTER)
    assert decide(CAL, "holds", BOBBY, jenni, giver=JENNI) == Denied(Reason.PLAYER_CHARACTER)
    assert decide(CAL, "located_at", KITCHEN, jenni, giver=JENNI) == Denied(Reason.PLAYER_CHARACTER)
    assert decide(CAL, "holds", KEY, jenni, giver=JENNI, protected=True) == Denied(
        Reason.PROTECTED_CONTENT
    )
    assert decide(CAL, "holds", KEY, jenni, giver=JENNI, locked=True) == Denied(Reason.LOCKED_CANON)
    negated = ns.claim(CAL, CORE_BY_NAME["holds"].id, KEY).model_copy(
        update={"polarity": Polarity.NEGATED}
    )
    given = PermissionFacts(entities=ENTITIES, predicate=CORE_BY_NAME["holds"], giver=JENNI)
    assert pm.permission(negated, jenni, pm.owner_of(negated, given), given) == Denied(
        Reason.PLAYER_CHARACTER
    )


FIAT_ASSERTERS = (
    Asserter("character", JENNI),
    Asserter("character", BOBBY),
    Asserter("reactive", JENNI, reactor=BOBBY),
    Asserter("director"),
    Asserter("player", CAL),
    Asserter("co_author", CAL),
    Asserter("author"),
)
FIAT_CLAIMS = (
    (BOBBY, "located_at", KITCHEN),
    (BOBBY, "attended_program", CAMP),
    (CAL, "located_at", KITCHEN),
    (CAL, "holds", KEY),
    (JENNI, "located_at", KITCHEN),
    (KEY, "located_at", KITCHEN),
)
FIAT_FACTS: tuple[dict[str, object], ...] = (
    {},
    {"protected": True},
    {"locked": True},
    {"state_change": True},
    {"allow_new_arrivals": False, "placed": False},
)


def test_a_fiat_known_claim_is_permitted_where_only_a_secret_denied_it() -> None:
    """#649 (FR-RESP-14, ADR-177), the matrix row: over every asserter kind, a spread of claims
    (another character's placement and backstory, the player character, the speaker itself,
    world texture) and of facts (protected content, locked canon, a state change, the arrival
    policy), ``fiat_known`` changes exactly the cells a character's render (direct, or the
    narrator side of a reactive render, not the reactor's own reaction) is denied
    ``other_character_secret`` in: they become
    ``Permitted(author_fiat)``, or the lower ``policy``/``protected_content`` denial when that
    applies. Every other cell is unchanged."""
    changed = 0
    for asserter in FIAT_ASSERTERS:
        for subject, predicate, obj in FIAT_CLAIMS:
            for facts in FIAT_FACTS:
                plain = decide(subject, predicate, obj, asserter, **facts)
                fiat = decide(subject, predicate, obj, asserter, fiat_known=True, **facts)
                secret = plain == Denied(Reason.OTHER_CHARACTER_SECRET)
                # A reactive render's narrator side (a claim not about the reactor) is the
                # narrator's own render; the reactor's own reaction keeps the reactive rule.
                rendered = asserter.kind == "character" or (
                    asserter.kind == "reactive" and subject != asserter.reactor
                )
                if secret and rendered:
                    changed += 1
                    expected: object = Permitted(Basis.AUTHOR_FIAT)
                    if facts.get("protected"):
                        expected = Denied(Reason.PROTECTED_CONTENT)
                    assert fiat in (expected, Denied(Reason.POLICY)), (asserter, predicate, facts)
                else:
                    assert fiat == plain, (asserter, subject, predicate, facts)
    assert changed > 0
    jenni = Asserter("character", JENNI)
    assert decide(BOBBY, "attended_program", CAMP, jenni, fiat_known=True) == Permitted(
        Basis.AUTHOR_FIAT
    )
    assert decide(BOBBY, "attended_program", CAMP, jenni, fiat_known=True, locked=True) == Denied(
        Reason.LOCKED_CANON
    )
    assert decide(CAL, "located_at", KITCHEN, jenni, fiat_known=True) == Denied(
        Reason.PLAYER_CHARACTER
    )


# -- #979: the toward-another-character exception --------------------------------------------

MAREN = "01JD0000000000000000000T01"
WREN = "01JD0000000000000000000T02"
BOBBY_T = "01JD0000000000000000000T03"
MALIK = "01JD0000000000000000000T04"
ETHAN = "01JD0000000000000000000T05"
CARLOS = "01JD0000000000000000000T06"
MUG = "01JD0000000000000000000T07"
TORCH = "01JD0000000000000000000T08"
INN = "01JD0000000000000000000T09"
TOWARD_ENTITIES = {
    MAREN: EntityInfo(MAREN, "person", MAREN),
    WREN: EntityInfo(WREN, "person", WREN, is_player=True),
    BOBBY_T: EntityInfo(BOBBY_T, "person", BOBBY_T),
    MALIK: EntityInfo(MALIK, "person", MALIK),
    ETHAN: EntityInfo(ETHAN, "person", ETHAN),
    CARLOS: EntityInfo(CARLOS, "person", CARLOS),
    MUG: EntityInfo(MUG, "item"),
    TORCH: EntityInfo(TORCH, "item"),
    INN: EntityInfo(INN, "place"),
}
CAMP_A = frozenset({WREN, MAREN, BOBBY_T, MALIK, ETHAN})
"""The turn's present set: everyone but Carlos, who is at the other camp."""


def _free(name: str) -> Predicate:
    """An extraction backstop's free relation: an auto predicate with the weakest semantics."""
    return Predicate(
        id="01JP0000000000000000000F" + format(abs(hash(name)) % 100, "02d"),
        story_id="01JS00000000000000000000EX",
        name=name,
        layer=Layer.AUTO,
    )


def toward(
    subject: str,
    predicate: str,
    obj: str | None,
    asserter: str | Asserter,
    *,
    free: bool = False,
    **facts: object,
) -> pm.Permission:
    """``subject predicate obj`` asserted in ``asserter``'s render (a ``do`` beat, the turn's
    present set ``CAMP_A``, unless ``facts`` says otherwise)."""
    chosen = _free(predicate) if free else CORE_BY_NAME[predicate]
    found = ns.claim(subject, chosen.id, obj)
    who = asserter if isinstance(asserter, Asserter) else Asserter("character", asserter)
    given = PermissionFacts(
        entities=TOWARD_ENTITIES,
        predicate=chosen,
        **{"present": CAMP_A, "channel": "do", **facts},  # type: ignore[arg-type]
    )
    return pm.permission(found, who, pm.owner_of(found, given), given)


def _toward_ok(found: pm.Permission, basis: Basis) -> bool:
    return isinstance(found, Permitted) and found.basis is basis and found.toward


def test_toward_the_player_is_permitted() -> None:
    """#979 (FR-VERIFY-11, ADR-218): Maren (rendering) acting toward Wren (the player's
    character): she slides or gives him a mug (the hand-over, and the evidence's free relation
    ``slides_cup_to``), nods to him, speaks to him, looks at him, stands beside him. Red before
    the fix: every one was ``player_character``."""
    assert _toward_ok(toward(WREN, "holds", MUG, MAREN, giver=MAREN), Basis.OWN)
    assert _toward_ok(toward(MAREN, "spoke_to", WREN, MAREN), Basis.OWN)
    assert _toward_ok(toward(MAREN, "present_at", WREN, MAREN), Basis.ACTION_TEXTURE)
    for relation in (
        "slides_cup_to",
        "gives_nod_to",
        "nods_to",
        "looks_at",
        "turns_toward",
        "serves_drink_to",
        "slid_mug_to",
        "present_with",
        "beside",
    ):
        found = toward(MAREN, relation, WREN, MAREN, free=True)
        assert _toward_ok(found, Basis.ACTION_TEXTURE), relation
    # A say beat qualifies too; with no present set given, the player still counts.
    assert _toward_ok(toward(MAREN, "spoke_to", WREN, MAREN, channel="say"), Basis.OWN)
    assert _toward_ok(toward(MAREN, "spoke_to", WREN, MAREN, present=None), Basis.OWN)


def _backstory(permission: pm.Permission) -> bool:
    """``speech.own_backstory`` of a sincere, novel, non-writing say claim of Maren's (so the
    only thing deciding it is ``permission``)."""
    result = SimpleNamespace(
        speech=SimpleNamespace(classification=speech_acts.SINCERE, writes=False),
        self_attested=False,
        schedule=None,
        kind=VerdictKind.NOVEL,
        permission=permission,
    )
    return speech.own_backstory(cast(CheckedClaim, SimpleNamespace(result=result)))


def test_a_toward_permission_is_never_own_backstory() -> None:
    """#979 (ADR-218), pinned by #1236 item 3: Maren's ``spoke_to(Maren, Wren)`` is permitted
    with basis ``own`` by the toward-another-character exception (``Permitted.toward``): an
    action toward another character, never the speaker's own backstory, so the commit gives
    her no ``observation`` of it (``speech.own_backstory``'s ``toward`` guard). The complement:
    the same ``own`` permission outside the exception is her own backstory."""
    spoke = toward(MAREN, "spoke_to", WREN, MAREN, channel="say")
    assert _toward_ok(spoke, Basis.OWN)
    assert not _backstory(spoke)
    assert _backstory(Permitted(Basis.OWN))
    assert not _backstory(Permitted(Basis.ACTION_TEXTURE))


PASSIVE_RELATIONS = (
    "is_followed_by",
    "followed_by",
    "was_helped_by",
    "was_sent_by",
    "is_led_by",
    "is_watched_by",
    "was_brought_by",
    "has_been_warned_by",
    "was_promised_to",
    "reports_to",
    # #1206 (ADR-272): a base-form participle after a be-auxiliary, an adverbed idiom
    "is_set_against",
    "was_put_in_charge_of",
    "were_set_upon",
    "is_put_with",
    "was_set_beside",
    "reports_directly_to",
    "answers_directly_to",
    # #1216 (ADR-273): a ``_by`` passive followed by an adverb, with no auxiliary
    "followed_by_closely",
    "watched_by_from_afar",
    "helped_by_again",
    "is_followed_by_closely",
    # #1218 item 1 (ADR-273): a standing relationship with no auxiliary
    "put_in_charge_of",
    # #1220 (ADR-274): a particle between a position participle and the ``by``, and the
    # causative "kept waiting by"
    "waited_on_by",
    "stepped_on_by",
    "sat_on_by",
    "leaned_on_by",
    "walked_out_on_by",
    "stood_up_by",
    "sat_down_by",
    "kept_waiting_by",
    # #1225/#1226/#1229 (ADR-275): the causative passive with a be-auxiliary, ADR-274's accepted
    # collateral and adverb-between forms, and "in charge"/"in command" after any verb
    "was_kept_waiting_by",
    "kept_walking_by",
    "sat_down_by_the_fire",
    "stood_close_by",
    "walked_right_by",
    "placed_in_charge_of",
    "set_in_charge_of",
    "placed_in_command_of",
    "left_in_charge_of",
)
"""#1199 (ADR-269): free relations whose subject is acted on, or that name a standing
relationship; each is about the other character."""

ACTIVE_BY_RELATIONS = {
    "stands_by": "stand",
    "sits_by": "sit",
    "waits_by": "wait",
    "walks_by": "walk",
    "is_standing_by": "stand",
    "stood_by": "stand",
    # #1216 (ADR-273): words after the ``by`` leave a position or movement the subject's own
    "stands_by_quietly": "stand",
    "waits_by_the_door": "wait",
    "walked_by_slowly": "walk",
    # #1220 (ADR-274): a present-tense position verb is never a passive, particle or not
    "sits_down_by": "sit",
    # #1225 (ADR-275): nor is one after the present-tense "keeps"
    "keeps_standing_by": "stand",
    "keeps_walking_by": "walk",
    "keeps_waiting_by": "wait",
    "keeps_sitting_by": "sit",
}
"""#1207 (ADR-272): the speaker's own position or movement ending in ``_by``; each stays an
action toward the other character."""


def test_active_by_relations_stay_permitted() -> None:
    """#1207 (ADR-272): an active ``_by`` form gives its lemma and is ``action_texture`` toward
    the player's character and toward another present character, while the passive ``_by``
    forms beside it stay denied. #1220 (ADR-274): those include a particle between a position
    participle and the ``by`` ("waited_on_by") and the causative "kept_waiting_by"."""
    for relation, lemma in ACTIVE_BY_RELATIONS.items():
        assert pm.action_verb(relation) == lemma, relation
        found = toward(MAREN, relation, WREN, MAREN, free=True)
        assert _toward_ok(found, Basis.ACTION_TEXTURE), relation
        found = toward(MALIK, relation, ETHAN, MALIK, free=True)
        assert _toward_ok(found, Basis.ACTION_TEXTURE), relation
    passives = ("is_followed_by", "was_helped_by", "followed_by", "set_by")
    particles = ("waited_on_by", "stepped_on_by", "sat_on_by", "leaned_on_by")
    for relation in (*passives, *particles, "walked_out_on_by", "kept_waiting_by"):
        assert pm.action_verb(relation) is None, relation
        denied = Denied(Reason.PLAYER_CHARACTER)
        assert toward(MAREN, relation, WREN, MAREN, free=True) == denied, relation
        secret = Denied(Reason.OTHER_CHARACTER_SECRET)
        assert toward(MALIK, relation, ETHAN, MALIK, free=True) == secret, relation


def test_keep_auxiliary_is_only_the_participle() -> None:
    """#1225 (ADR-275): the present tense "keeps" before a position verb and a ``by`` is the
    speaker's own position, toward the player's character and toward a present character; only
    the participle "kept" (bare or after a be-auxiliary) is the causative passive. Fails under
    ADR-274's ``_KEEP = {"keeps", "kept"}``."""
    for relation, lemma in (
        ("keeps_standing_by", "stand"),
        ("keeps_walking_by", "walk"),
        ("keeps_waiting_by", "wait"),
        ("keeps_sitting_by", "sit"),
    ):
        assert pm.action_verb(relation) == lemma, relation
        assert _toward_ok(toward(MAREN, relation, WREN, MAREN, free=True), Basis.ACTION_TEXTURE)
        assert _toward_ok(toward(MALIK, relation, ETHAN, MALIK, free=True), Basis.ACTION_TEXTURE)
    for relation in ("kept_waiting_by", "was_kept_waiting_by", "kept_walking_by"):
        assert pm.action_verb(relation) is None, relation
        denied = Denied(Reason.PLAYER_CHARACTER)
        assert toward(MAREN, relation, WREN, MAREN, free=True) == denied, relation
        secret = Denied(Reason.OTHER_CHARACTER_SECRET)
        assert toward(MALIK, relation, ETHAN, MALIK, free=True) == secret, relation


def test_office_phrases_are_a_relationship_whatever_the_verb() -> None:
    """#1226 (ADR-275): "in charge" or "in command" after any action lemma is a standing
    relationship of office, denied toward the player's character and toward a present
    character; the same verbs' own actions stay ``action_texture``. Fails when the idiom is
    keyed on ``put`` alone (ADR-273)."""
    for relation in (
        "put_in_charge_of",
        "placed_in_charge_of",
        "set_in_charge_of",
        "placed_in_command_of",
        "left_in_charge_of",
        "left_in_command_of",
        "was_placed_in_charge_of",
    ):
        assert pm.action_verb(relation) is None, relation
        denied = Denied(Reason.PLAYER_CHARACTER)
        assert toward(MAREN, relation, WREN, MAREN, free=True) == denied, relation
        secret = Denied(Reason.OTHER_CHARACTER_SECRET)
        assert toward(MALIK, relation, ETHAN, MALIK, free=True) == secret, relation
    for relation, lemma in (
        ("places_the_cup_by", "place"),
        ("sets_down_the_tray_by", "set"),
        ("places_cup_before", "place"),
        ("sets_tray_before", "set"),
        ("puts_cup_before", "put"),
    ):
        assert pm.action_verb(relation) == lemma, relation
        assert _toward_ok(toward(MAREN, relation, WREN, MAREN, free=True), Basis.ACTION_TEXTURE)
        assert _toward_ok(toward(MALIK, relation, ETHAN, MALIK, free=True), Basis.ACTION_TEXTURE)


OFFICE_SHAPES = (
    # #1232 (ADR-278): a determiner or adjective between "in" and the office noun
    "placed_in_the_charge_of",
    "put_in_the_command_of",
    "put_in_full_charge_of",
    "placed_in_sole_command_of",
    "set_in_overall_charge_of",
    # "under" in place of "in"
    "placed_under_command_of",
    "put_under_the_command_of",
    # keeping and custody are offices too
    "placed_in_the_care_of",
    "put_in_care_of",
    "left_in_the_custody_of",
    "is_in_the_service_of",
    "was_placed_in_her_keeping",
    # any "under … of": the ``of`` phrase names the other character as the holder
    "placed_under_the_orders_of",
    "fell_under_the_spell_of",
    # ADR-275's adjacent shape with no "of"
    "put_in_charge",
)
"""#1232 (ADR-278): office and keeping shapes; each is a standing relationship, not an action."""

OFFICE_NEIGHBOURS = {
    # the same verbs' own actions, "in"/"under" with a physical object
    "places_the_cup_in_the_hearth": "place",
    "puts_the_lamp_under_the_table": "put",
    "puts_the_key_in_his_hand": "put",
    # "in … of" with no office noun is a position toward the other character
    "steps_in_front_of": "step",
    "stands_in_the_path_of": "stand",
    # an office noun not after "in"/"under", or not closing the phrase
    "waives_charge_for": "waive",
    "will_charge_to_tab": "charge",
    "waits_in_the_service_corridor": "wait",
}
"""#1232 (ADR-278): forms beside the office shapes that stay the speaker's own action."""


def test_office_shapes_with_words_between_are_a_relationship() -> None:
    """#1232 (ADR-278): an office noun after "in" or "under" with determiners or adjectives
    between ("placed_in_the_charge_of", "put_in_full_charge_of"), "under" for "in"
    ("put_under_the_command_of"), keeping and custody ("put_in_care_of") and any "under … of"
    are a standing relationship: Denied toward the player's character and toward a present
    character. The same verbs' own actions, and "in … of" positions with no office noun
    ("steps_in_front_of"), stay ``action_texture``. Fails under ADR-275's adjacent
    ``("in", "charge")``/``("in", "command")`` match."""
    for relation in OFFICE_SHAPES:
        assert pm.action_verb(relation) is None, relation
        denied = Denied(Reason.PLAYER_CHARACTER)
        assert toward(MAREN, relation, WREN, MAREN, free=True) == denied, relation
        secret = Denied(Reason.OTHER_CHARACTER_SECRET)
        assert toward(MALIK, relation, ETHAN, MALIK, free=True) == secret, relation
    for relation, lemma in OFFICE_NEIGHBOURS.items():
        assert pm.action_verb(relation) == lemma, relation
        assert _toward_ok(toward(MAREN, relation, WREN, MAREN, free=True), Basis.ACTION_TEXTURE)
        assert _toward_ok(toward(MALIK, relation, ETHAN, MALIK, free=True), Basis.ACTION_TEXTURE)


def test_by_rule_edge_forms_as_decided() -> None:
    """#1229 item 7 (ADR-275, the owner's decision): a participle-only irregular form with no
    auxiliary and no ``by`` ("given_to", "shown_to", "spoken_to") stays the speaker's own
    action; a double-auxiliary active ``_by`` form ("has_been_waiting_by") is refused, the safe
    direction."""
    for relation, lemma in (("given_to", "give"), ("shown_to", "show"), ("spoken_to", "speak")):
        assert pm.action_verb(relation) == lemma, relation
        assert _toward_ok(toward(MAREN, relation, WREN, MAREN, free=True), Basis.ACTION_TEXTURE)
    for relation in ("has_been_waiting_by", "will_be_standing_by"):
        assert pm.action_verb(relation) is None, relation
        assert toward(MAREN, relation, WREN, MAREN, free=True) == Denied(Reason.PLAYER_CHARACTER)


def test_toward_the_player_stays_denied() -> None:
    """#979: what is about Wren himself stays ``player_character``: Wren as subject (tired,
    picking up the key, taking it from Maren), his relationships or backstory with Maren as
    subject (``sibling_of``, ``is_sister_of``, ``loves``, ``remembers``), a third character's
    action in Maren's render, a claim naming a third modeled character, a negated, past,
    ``think`` or reactive-fallback claim, and a director pass or reactive narration."""
    denied = Denied(Reason.PLAYER_CHARACTER)
    assert toward(WREN, "tired", None, MAREN, free=True) == denied
    # #1062: Wren acting on an object in Maren's render is about Wren, not toward Maren.
    assert toward(WREN, "looks_at", MUG, MAREN, free=True) == denied
    assert toward(WREN, "holds", MUG, MAREN) == denied  # no giver: Wren picks it up
    took = ns.claim(WREN, CORE_BY_NAME["holds"].id, MUG).model_copy(
        update={"qualifiers": {"from": MAREN}}
    )
    given = PermissionFacts(
        entities=TOWARD_ENTITIES, predicate=CORE_BY_NAME["holds"], present=CAMP_A, channel="do"
    )
    maren = Asserter("character", MAREN)
    assert pm.permission(took, maren, pm.owner_of(took, given), given) == denied
    assert toward(MAREN, "sibling_of", WREN, MAREN) == denied
    for relation in ("is_sister_of", "loves", "remembers", "took_from"):
        assert toward(MAREN, relation, WREN, MAREN, free=True) == denied, relation
    # ADR-269 (#1199): a passive states Wren's action; a standing relationship is backstory.
    for relation in PASSIVE_RELATIONS:
        assert toward(MAREN, relation, WREN, MAREN, free=True) == denied, relation
    assert toward(BOBBY_T, "slides_cup_to", WREN, MAREN, free=True) == denied
    assert toward(WREN, "holds", MUG, MAREN, giver=BOBBY_T) == denied
    assert toward(WREN, "holds", MUG, BOBBY_T, giver=MAREN) == denied
    three = ns.claim(MAREN, CORE_BY_NAME["spoke_to"].id, WREN).model_copy(
        update={"qualifiers": {"about": BOBBY_T}}
    )
    given = PermissionFacts(
        entities=TOWARD_ENTITIES, predicate=CORE_BY_NAME["spoke_to"], present=CAMP_A
    )
    assert pm.permission(three, maren, pm.owner_of(three, given), given) == denied
    negated = ns.claim(MAREN, CORE_BY_NAME["spoke_to"].id, WREN).model_copy(
        update={"polarity": Polarity.NEGATED}
    )
    assert pm.permission(negated, maren, pm.owner_of(negated, given), given) == denied
    assert toward(MAREN, "spoke_to", WREN, MAREN, current=False) == denied
    assert toward(MAREN, "spoke_to", WREN, MAREN, channel="think") == denied
    fallback = Asserter("character", MAREN, fallback=True)
    assert toward(MAREN, "spoke_to", WREN, fallback) == denied
    assert toward(MAREN, "spoke_to", WREN, Asserter("director")) == denied
    reactive = Asserter("reactive", BOBBY_T, reactor=MAREN)
    assert toward(MAREN, "nods_to", WREN, reactive, free=True) == denied
    # An off-scene render (Maren not in the present set) acts toward no one.
    assert toward(MAREN, "spoke_to", WREN, MAREN, present=frozenset({WREN})) == denied
    # Locked canon and protected content still win.
    assert toward(MAREN, "spoke_to", WREN, MAREN, locked=True) == Denied(Reason.LOCKED_CANON)
    assert toward(MAREN, "spoke_to", WREN, MAREN, protected=True) == Denied(
        Reason.PROTECTED_CONTENT
    )


STRANGER = "01JD0000000000000000000T10"
"""An unmodeled person: a ``person`` entity no character is."""
UNRESOLVED = "01JD0000000000000000000T99"
"""An argument id no entity resolves to."""
CLAUSE_ENTITIES = {**TOWARD_ENTITIES, STRANGER: EntityInfo(STRANGER, "person")}


def _clause(
    subject: str,
    predicate: str | Predicate,
    obj: str,
    asserter: str,
    *,
    qualifiers: dict[str, str] | None = None,
    **facts: object,
) -> pm.Permission:
    """``subject predicate obj`` (with ``qualifiers``) in ``asserter``'s ``do`` beat, the turn's
    present set ``CAMP_A``, the entities ``CLAUSE_ENTITIES`` (with the stranger)."""
    chosen = CORE_BY_NAME[predicate] if isinstance(predicate, str) else predicate
    found = ns.claim(subject, chosen.id, obj).model_copy(update={"qualifiers": qualifiers or {}})
    given = PermissionFacts(
        entities=CLAUSE_ENTITIES,
        predicate=chosen,
        **{"present": CAMP_A, "channel": "do", **facts},  # type: ignore[arg-type]
    )
    who = Asserter("character", asserter)
    return pm.permission(found, who, pm.owner_of(found, given), given)


def test_toward_clauses_each_decide() -> None:
    """#1068 (#979): each of ``_toward``'s clauses decides a claim on its own. Every case
    involves exactly one other modeled character (Wren), so ``len(others) != 1`` never decides
    it. Each would be permitted were its clause dropped."""
    denied = Denied(Reason.PLAYER_CHARACTER)
    # Wren only as a qualifier, not the object: the object must be the other character.
    assert _clause(MAREN, "spoke_to", STRANGER, MAREN, qualifiers={"about": WREN}) == denied
    for relation in ("tells_secret_to", "present_at"):
        free = _free(relation)
        assert _clause(MAREN, free, STRANGER, MAREN, qualifiers={"about": WREN}) == denied
    assert _clause(MAREN, _free("present_at"), INN, MAREN, qualifiers={"with": WREN}) == denied
    # The subject must be the render's own character: an item, or an unmodeled person.
    assert _clause(MUG, _free("slides_to"), WREN, MAREN) == denied
    assert _clause(STRANGER, _free("nods_to"), WREN, MAREN) == denied
    # A free relation must be an auto-registered predicate, not an author-layer one.
    authored = _free("gives_gift_to").model_copy(update={"layer": Layer.AUTHOR})
    assert _clause(MAREN, authored, WREN, MAREN) == denied
    assert _toward_ok(_clause(MAREN, _free("gives_gift_to"), WREN, MAREN), Basis.ACTION_TEXTURE)
    # #519's hand-over: the handed item must be no modeled character, and no other argument.
    assert _clause(WREN, "holds", MAREN, MAREN, giver=MAREN) == denied
    held = _clause(WREN, "holds", MUG, MAREN, qualifiers={"from": MAREN}, giver=MAREN)
    assert held == denied
    assert _toward_ok(_clause(WREN, "holds", MUG, MAREN, giver=MAREN), Basis.OWN)
    # An object no entity resolves to is toward no one.
    assert _clause(MAREN, "spoke_to", UNRESOLVED, MAREN, qualifiers={"about": WREN}) == denied


def test_toward_a_present_character_is_permitted() -> None:
    """#979 (widened, owner 2026-11-23): Malik (rendering) acting toward Ethan, who is at the
    same place: he speaks to him, hands him the torch, leans toward and looks at him. Red
    before the fix: every one was ``other_character_secret``."""
    assert _toward_ok(toward(MALIK, "spoke_to", ETHAN, MALIK), Basis.OWN)
    assert _toward_ok(toward(ETHAN, "holds", TORCH, MALIK, giver=MALIK), Basis.OWN)
    for relation in ("leans_toward", "looks_at", "glances_at", "stands_beside", "next_to"):
        found = toward(MALIK, relation, ETHAN, MALIK, free=True)
        assert _toward_ok(found, Basis.ACTION_TEXTURE), relation
    # ADR-253 (#1137, the P-12 evidence): waiting on or deferring to a present character.
    for relation in ("is_waiting", "defers_speaking_to", "watches", "follows"):
        found = toward(MALIK, relation, ETHAN, MALIK, free=True)
        assert _toward_ok(found, Basis.ACTION_TEXTURE), relation
    # Still only Malik's own action: Ethan waiting stays Ethan's.
    secret = Denied(Reason.OTHER_CHARACTER_SECRET)
    assert toward(ETHAN, "is_waiting", MALIK, MALIK, free=True) == secret


def test_toward_a_present_character_stays_denied() -> None:
    """#979: what is about Ethan himself stays ``other_character_secret`` (he is nervous, he
    picks up the torch, Malik is his brother), and so does the same action toward Carlos, who
    is at the other camp, or with no present set given; a claim also naming a third modeled
    character is denied too."""
    secret = Denied(Reason.OTHER_CHARACTER_SECRET)
    assert toward(ETHAN, "nervous", None, MALIK, free=True) == secret
    # #1062: Ethan acting on an object in Malik's render is about Ethan, not toward Malik.
    assert toward(ETHAN, "leans_toward", TORCH, MALIK, free=True) == secret
    assert toward(ETHAN, "holds", TORCH, MALIK) == secret
    assert toward(MALIK, "sibling_of", ETHAN, MALIK) == secret
    assert toward(MALIK, "spoke_to", CARLOS, MALIK) == secret
    assert toward(MALIK, "nods_to", CARLOS, MALIK, free=True) == secret
    # ADR-269 (#1199): a passive states Ethan's action; a standing relationship is backstory.
    for relation in PASSIVE_RELATIONS:
        assert toward(MALIK, relation, ETHAN, MALIK, free=True) == secret, relation
    assert toward(MALIK, "follows", ETHAN, MALIK, free=True).ok  # the active form stays
    assert toward(MALIK, "spoke_to", ETHAN, MALIK, present=None) == secret
    three = ns.claim(MALIK, CORE_BY_NAME["spoke_to"].id, ETHAN).model_copy(
        update={"qualifiers": {"about": CARLOS}}
    )
    given = PermissionFacts(
        entities=TOWARD_ENTITIES, predicate=CORE_BY_NAME["spoke_to"], present=CAMP_A
    )
    malik = Asserter("character", MALIK)
    assert pm.permission(three, malik, pm.owner_of(three, given), given) == secret
    # The present-bench exception is still decided first.
    benched = toward(ETHAN, "holds", TORCH, MALIK, giver=MALIK, bench_present=frozenset({ETHAN}))
    assert benched == Permitted(Basis.BENCH_PRESENT)


def test_action_verb() -> None:
    """#979: a free relation's first token (after a leading auxiliary, ADR-253), lemmatized by
    the suffix table and the irregulars map; anything not on ``OBSERVABLE_ACTION_VERBS``
    fails."""
    for name, lemma in (
        ("slides_cup_to", "slide"),
        ("gives_nod_to", "give"),
        ("turns_toward", "turn"),
        ("serves_drink_to", "serve"),
        ("glances_at", "glance"),
        ("passes_salt_to", "pass"),
        ("touches_arm_of", "touch"),
        ("nodded_to", "nod"),
        ("stepping_toward", "step"),
        ("smiled_at", "smile"),
        ("gave_cup_to", "give"),
        ("sat_beside", "sit"),
        ("stood_near", "stand"),
        ("slid_mug_to", "slide"),
        ("leansToward", "lean"),
        ("whispers_to", "whisper"),
        # ADR-253 (#1137): waiting on, deferring to or attending to another; an auxiliary first
        ("is_waiting", "wait"),
        ("is_waiting_for", "wait"),
        ("defers_speaking_to", "defer"),
        ("watches", "watch"),
        ("keeps_watching", "watch"),
        ("follows", "follow"),
        ("approached", "approach"),
        # ADR-269 (#1199): active forms beside the passives refused below stay actions
        ("is_helping", "help"),
        ("promises_to", "promise"),
        ("reports", "report"),
        ("has_sent", "send"),
    ):
        assert pm.action_verb(name) == lemma, name
    for name in (
        "is_sister_of",
        "is_loyal_to",  # an auxiliary, then no action verb
        "loves",
        "remembers",
        "took_from",
        "trait",
        "present_with",
        "is",
        # ADR-269 (#1199): a passive or a standing relationship is not the subject's own action
        "is_followed_by",
        "followed_by",
        "was_helped_by",
        "is_led_by",
        "was_promised_to",
        "was_sent_to",
        "being_watched",
        "reports_to",
        "answers_to",
        # #1206 (ADR-272): set/put are participles after be; the idiom's particle after an adverb
        "is_set_against",
        "was_put_in_charge_of",
        "were_set_upon",
        "reports_directly_to",
        "answers_directly_to",
        # #1216 (ADR-273): a ``by`` anywhere after a non-position participle
        "followed_by_closely",
        "watched_by_from_afar",
        "helped_by_again",
        # #1218 (ADR-273): "put_in_charge_of" is a relationship; "replies_to" and "passed_by"
        # stay without a lemma (fail safe: Denied), by decision
        "put_in_charge_of",
        "puts_in_charge_of",
        "replies_to",
        "replied_to",
        "passed_by",
        # #1220 (ADR-274): only "<position participle>_by" is the subject's own position
        "waited_on_by",
        "stepped_on_by",
        "sat_on_by",
        "leaned_on_by",
        "walked_out_on_by",
        "stood_up_by",
        "sat_down_by",
        "kept_waiting_by",
        # #1229 item 1 (ADR-274's accepted collateral, pinned by ADR-275)
        "kept_walking_by",
        "sat_down_by_the_fire",
    ):
        assert pm.action_verb(name) is None, name


def test_action_verb__adr_267() -> None:
    """#1156 (ADR-267): the speaker's own speech acts and acts of serving, placing, bringing or
    guiding found in E-06's rejected regenerations, a modal offer or promise and the perfect.
    Complement: knowing, hearing of, believing, having seen, loving or marrying someone are no
    action, modal or not."""
    for name, lemma in (
        ("advises", "advise"),
        ("reports_visitors_asked_for", "report"),
        ("suggests", "suggest"),
        ("invites_to_sit", "invite"),
        ("invited_inside", "invite"),
        ("permits", "permit"),
        ("agrees_to_allow", "agree"),
        ("sets_down_before", "set"),
        ("is_setting", "set"),
        ("placed_bowl_before", "place"),
        ("pulls_stool_for", "pull"),
        ("holds_out_to", "hold"),
        ("sent", "send"),
        ("waives_charge_for", "waive"),
        ("will_serve", "serve"),
        ("will_give", "give"),
        ("will_bring", "bring"),
        ("will_wrap_for", "wrap"),
        ("will_charge_to_tab", "charge"),
        ("would_escort", "escort"),
        ("has_said_to_wren", "say"),
    ):
        assert pm.action_verb(name) == lemma, name
    for name in (
        "heard",
        "heard_of",
        "has_heard",
        "has_seen",
        "knows",
        "believes",
        "will_marry",
        "would_love",
        "is_willing_to_give",
    ):
        assert pm.action_verb(name) is None, name


def test_a_modal_offer_toward_the_player_is_permitted() -> None:
    """#1156 (ADR-267): Maren's "I'll serve you a bowl" and "I'll walk you over" (``will_serve``,
    ``will_escort`` of Wren) on a ``say`` beat are her own action texture. Complement: the same
    on a ``think`` beat, or about the player hearing of someone (``has_heard``), is still
    ``player_character``; so is Wren as the subject."""
    for relation in ("will_serve", "will_escort", "advises", "sets_down_before"):
        found = toward(MAREN, relation, WREN, MAREN, free=True, channel="say")
        assert _toward_ok(found, Basis.ACTION_TEXTURE), relation
    thought = toward(MAREN, "will_serve", WREN, MAREN, free=True, channel="think")
    assert thought == Denied(Reason.PLAYER_CHARACTER)
    heard = toward(MAREN, "has_heard", WREN, MAREN, free=True, channel="say")
    assert heard == Denied(Reason.PLAYER_CHARACTER)
    acting = toward(WREN, "will_serve", MAREN, MAREN, free=True, channel="say")
    assert acting == Denied(Reason.PLAYER_CHARACTER)


def _at(when: Interval | Instant) -> Proposition:
    return Proposition(
        subject_id=MAREN, predicate_id=CORE_BY_NAME["spoke_to"].id, object_id=WREN, valid_time=when
    )


def test_current() -> None:
    """#979: a claim is present-time when its valid time does not end before the turn starts:
    an open interval, an instant at or after the turn's start; a past interval or instant is
    history."""
    start = 600
    assert pm._current(_at(Interval.of(start, None)), start)
    assert pm._current(_at(Interval.of(None, None)), start)
    assert not pm._current(_at(Interval.of(0, start)), start)
    assert pm._current(_at(Instant.of(start, Granularity.MINUTE)), start)
    assert not pm._current(_at(Instant.of(start - 60, Granularity.MINUTE)), start)


def test_a_greeting_toward_present_characters_is_permitted() -> None:
    """#1060 (owner 2026-11-27, ADR-220): Malik greets, welcomes, addresses, introduces himself
    to or thanks Ethan, who is present; and he welcomes Ethan with Maren (several present
    characters, one claim). Red before the fix: every one was ``other_character_secret``."""
    for relation in ("greets", "welcomes", "addresses", "introduces_himself_to", "thanks"):
        assert _toward_ok(toward(MALIK, relation, ETHAN, MALIK, free=True), Basis.ACTION_TEXTURE)
    several = _clause(MALIK, _free("welcomes"), ETHAN, MALIK, qualifiers={"with": MAREN})
    assert _toward_ok(several, Basis.ACTION_TEXTURE)
    to_the_player = _clause(MAREN, _free("greets"), WREN, MAREN, qualifiers={"and": BOBBY_T})
    assert _toward_ok(to_the_player, Basis.ACTION_TEXTURE)


def test_a_greeting_says_nothing_about_them() -> None:
    """#1060 (ADR-220) complement: a greeting naming Carlos (at the other camp) is denied, alone
    or beside a present character; so is one naming several that also names an item or a place,
    one whose
    subject is not the render's own character, and any other free relation naming several
    characters. A core relation naming several still denies (#979). #1078: so do an author-layer
    greeting, an off-scene speaker's and a reflexive one."""
    secret = Denied(Reason.OTHER_CHARACTER_SECRET)
    assert toward(MALIK, "greets", CARLOS, MALIK, free=True) == secret
    assert _clause(MALIK, _free("welcomes"), ETHAN, MALIK, qualifiers={"with": CARLOS}) == secret
    # Several characters: nothing but them (one other keeps #979's rule, items allowed).
    item = {"and": MAREN, "for": TORCH}
    assert _clause(MALIK, _free("thanks"), ETHAN, MALIK, qualifiers=item) == secret
    place = {"and": MAREN, "to": INN}
    assert _clause(MALIK, _free("welcomes"), ETHAN, MALIK, qualifiers=place) == secret
    assert _clause(ETHAN, _free("greets"), MAREN, MALIK, qualifiers={"and": BOBBY_T}) == secret
    assert _clause(MALIK, _free("nods_to"), ETHAN, MALIK, qualifiers={"and": MAREN}) == secret
    assert _clause(MALIK, "spoke_to", ETHAN, MALIK, qualifiers={"and": MAREN}) == secret
    assert toward(MALIK, "greets", ETHAN, MALIK, free=True, present=None) == secret
    # #1078: each of ``_greeting``'s remaining clauses decides on its own. An author-layer
    # relation is not texture, even named like a greeting.
    authored = Predicate(
        id="01JP0000000000000000000A01",
        story_id="01JS00000000000000000000EX",
        name="welcomes",
        layer=Layer.AUTHOR,
    )
    assert _clause(MALIK, authored, ETHAN, MALIK, qualifiers={"with": MAREN}) == secret
    # A speaker who is not in the scene greets no one in it.
    away = frozenset({WREN, MAREN, BOBBY_T, ETHAN})
    welcome = _free("welcomes")
    assert _clause(MALIK, welcome, ETHAN, MALIK, qualifiers={"with": MAREN}, present=away) == secret
    # The object is one of the others, never the speaker himself.
    reflexive = {"to": ETHAN, "and": MAREN}
    assert _clause(MALIK, _free("introduces"), MALIK, MALIK, qualifiers=reflexive) == secret
