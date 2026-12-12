"""Progressive delivery: a primary's beats are final when it settles (#1112; ADR-236; FR-RESP-1,
FR-MULTI-11).

The story setting ``delivery`` (``whole``, the default, or ``progressive``) chooses how a
structured turn is delivered. Under ``whole`` nothing changes: one finished message, polished
when the profile polishes. Under ``progressive`` each primary's beats are final when it settles,
so a later stage (#1113) can commit and deliver them then. ``orchestrator.structured.pipeline``
makes that true by construction:

- **Per-primary settlement.** The whole-turn steps that could still change an earlier primary's
  beats run per primary, over that primary's beats, at its settle (the last primary's included,
  before the follow-up renders): its due-event cut (``time_stops``/``reach_stops``), its repair
  (``repair_turn``, whose drop rule, ``drop_fallbacks``, counts the earlier primaries' beats),
  its reconciliation against the earlier ones, its State settlement (``settle_states``) and its
  perception validation (``validate_perception``). The turn-wide steps after the follow-up run
  over the follow-up's beats only.
- **A held fallback line** (ADR-243, FR-REPAIR-5). The drop rule never drops a delivered beat,
  and a speaker with a real line in the turn never also keeps its safe fallback line
  ("X changes the subject."). So a settled primary whose part keeps a fallback line that a
  later line of the same speaker could still drop (``pipeline.holds_fallback``) is **held**:
  it is not committed or delivered, and neither is any primary after it. At each later
  primary's settle, and after the follow-up's repair, the drop rule runs over the turn with
  only the delivered beats fixed, so the later line drops the held fallback line. Once no held
  part keeps an undecided fallback line, or the turn has rendered everything (the follow-up
  repaired, or a deadline or budget stop), the held primaries commit, each as its own speaker
  stage in order, without the dropped lines. A turn with no fallback line is never held.
- **A fixed overlay.** The settled beats of earlier primaries stand: a later beat (a later
  primary's, or the follow-up narrator's) that conflicts with one is the one reconciled away
  (``reconcile.reconcile_turn``'s ``fixed``), even where the author rule would let a narrator
  beat override a character's.
- **A forward-only audience filter** (``forward_filter``): each part is filtered with the
  channels and barriers declared by the beats up to its own end, so a later beat's barrier
  never re-filters an earlier beat.
- **No polish.** The message is the deterministic assembly of the delivered parts
  (``message_parts``: each part's own assembly, joined).

``progressive`` is valid only with ``interaction_mode = sequential`` (422 ``validation_error``,
``reason: delivery_mode_conflict``; ``core.settings_schema``, and a request overriding
``interaction_mode`` to ``simultaneous``, ``multi.check``); a turn that renders simultaneously
all the same runs ``whole``.

**Stage commits** (#1113, FR-EXT-16,19): a progressive turn is a staged turn whose stages
are its primaries (``orchestrator.structured.staged``). Each primary, once settled, commits as
a speaker stage (its beats, introductions, State effects and clock advances, one revision);
the story's slot stays held until the completion (the follow-up, the message and the turn's
commit hooks). A failure after a stage ends the turn ``incomplete`` there (``reason_of``; a
deadline or a budget refusal between stages is ``Stopped``, and the request then answers what
the stages committed); a rebase while a later stage runs regenerates from that stage only.
``progressive`` is refused (422 ``validation_error``, ``reason: delivery_effects_conflict``;
ADR-239) on a story with a ``synchronous`` write-capable provider's State, whose effects stage
a turn of their own (``effects_conflict``).

**Early delivery** (#1164, ADR-258; NFR-PERF-9): under the story setting ``early_delivery =
lead`` (``early_delivery_of``; the Interactive preset's default is ``stream``, ADR-265) the
first primary's render may commit in two speaker stages. Its **lead** (``lead_prefix``) is the
longest run of its beats from the first in which every beat is a ``say``, ``do``, ``narration``
or ``think`` (no ``latent``, no narrated reaction, no co-author narration), carries no effects,
reschedules, clock advances or skips, sits in a detection group phase A settled with no beat of
it read by the extraction (``TurnCheck.prefix_ok``), has no violation, copied line or
hallucination once verified, and is unchanged by the State, due-event and perception
settlement run over the lead alone; it holds a ``say`` or ``do`` of the speaker, and the
narrator's group needing extraction leaves none. The lead commits and is delivered before the
rest of the render is extracted; the rest is checked, repaired and settled with the lead a fixed
overlay, and commits as a second stage of the same primary (``continues``). With no lead the
primary is one stage, as before. ``Lead.report`` is ``turn_report.multi.lead`` (codes only).
**The streamed lead** (#1174, ADR-261): under ``early_delivery = stream`` the first primary's
render streams to the engine (``render.render_beats_stream``) and its lead is decided beat by
beat as the render arrives. Each complete beat is validated as the whole render's validation
would take it (``render.stream_beat``, ``hold_length``); a beat ``beat_stop`` or the skips stop,
or one of ADR-261's waits (``stream_waits``: a non-``say`` beat with an inner-state cue, a beat
declaring a step; a beat naming a person the cast does not resolve, read from phase A's
mentions), ends the streamed lead. Once the run holds a ``say`` or ``do`` of the speaker, the
run is gated by the deterministic output policies and checked as the lead is (phase A over the
beats so far, ``TurnCheck.verify_to``, the settlement over the run alone), and commits as the
first primary's first speaker stage while the render may still be streaming: one early part,
the rest of the render its second stage (``continues``), as under ``lead``. A streamed lead is
never extended: it commits at its first ``say`` or ``do``. When no beat streams a lead
(``StreamState.stopped``), the render's end decides the lead exactly as under ``lead``. A claim
of the streamed render reads only its speaker's earlier thoughts (``cites``, decision 2). The
turn behaves as ``lead`` throughout (``StreamState.streamed`` false) when the narrator renders
first, a model-assisted output policy is active, the endpoint does not stream, the turn starts
after a committed or held primary, or the co-author player narrates. A schema that declares
salience or illustration hints streams too (#1177): those render-level fields come after the
beats, and the render's end gives them to the delivered beats (``stream_reconciled``). The
whole render's check takes the delivered lead's verification as its early check made it
(``StreamState.adopted``) and verifies only the rest.

**The first beat's extraction** (#1175, decision 1): when the run is the render's first beat
alone, a ``say`` or ``do`` the extraction reads, its ``extraction_backstop`` runs at once, on
that beat alone, while the render streams (``TurnCheck.extract_ahead``), from one extraction
slot reserved for it then. Its claims are then verified and settled as the lead's are, and the
beat commits when clean; a contradicted one goes to repair at the render's end and is not
delivered early. When the budget cannot fund the slot the turn behaves as ``lead``
(``STOP_BUDGET``). Either way the beat's claims, as that call found them, are the whole
render's check's (``StreamState.fixed``): it is never extracted twice, and its claim ids stay
in beat order. A malformed beat (one ``render.stream_beat`` cannot take) ends the streamed lead
(``STOP_MALFORMED``).

**After a streamed delivery** (#1176, decision 3; ADR-242: nothing delivered is retracted) the
delivered beats are fixed (their claims are the whole check's, as they were committed) and only
the tail can change. A stream cut keeps the complete beats received and the turn continues
(``STOP_STREAM_CUT``); a passed deadline ends it ``incomplete`` (ADR-239). A reply that fails
validation has its tail validated beat by beat, the failing beats dropped
(``STREAM_TAIL_DROPPED``, cause ``invalid_structure``). A draft the output gate rejects is not
regenerated: its violating tail beats go through the repair ladder on their own
(``TAIL_OUTPUT_POLICY``). A reaction that would rewrite a delivered beat leaves it as
delivered. ``Lead.tail`` reports what the tail lost.

**Telemetry** (#1177; codes and numbers only, invariant 3): under ``stream`` the lead report adds
how the first render came (``Lead.stream``: ``used``, ``fallback`` or ``unsupported``; ``None``
when it was not asked to stream, as when the narrator renders first), and, when it streamed,
the time from the request's acceptance to its first token (``ttft_ms``) and to its first complete
beat (``first_beat_ms``, observed once in ``epistrel_turn_first_beat_seconds``).

``observe_settles`` is a test hook: it collects each primary's beats at its settle, for the
invariant that they equal its beats in the committed turn. Pure apart from it; logs nothing.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any

from epistrel.core.epistemic import audience as audience_rules
from epistrel.core.epistemic import perception
from epistrel.core.errors import InvalidRequest
from epistrel.core.seeds.profiles import INTERACTIVE_PRESET_ID
from epistrel.core.settings_schema import (
    DEFAULT_DELIVERY,
    DELIVERY_EFFECTS_CONFLICT,
    EARLY_DELIVERY_LEAD,
    EARLY_DELIVERY_OFF,
    EARLY_DELIVERY_STREAM,
    PROGRESSIVE_DELIVERY,
    StorySettings,
)
from epistrel.core.turns.assembly import SEPARATOR, Beat, deterministic_assembly
from epistrel.core.verify import inner_state
from epistrel.core.world_clock.timing import TurnTiming
from epistrel.observability.metrics import PROGRESSIVE_LEADS
from epistrel.orchestrator.structured.render import StreamMarks

WHOLE = DEFAULT_DELIVERY
PROGRESSIVE = PROGRESSIVE_DELIVERY


def delivery_of(story: StorySettings) -> str:
    """The story's ``delivery`` (``whole`` when unset)."""
    return str(story.delivery or WHOLE)


def refuses_simultaneous(story: StorySettings) -> bool:
    """Whether the story's delivery refuses a ``simultaneous`` turn (a request override)."""
    return delivery_of(story) == PROGRESSIVE


def is_progressive(story: StorySettings, *, simultaneous: bool) -> bool:
    """Whether a turn of ``story`` runs progressive (never when it renders simultaneously)."""
    return delivery_of(story) == PROGRESSIVE and not simultaneous


@dataclass(frozen=True, slots=True)
class Part:
    """One settled part of a progressive turn: its place in settle order (0: the first
    primary's, which an attempt starts again from), the primary (``None``: the follow-up
    narrator's) and its beats as they settled."""

    index: int
    character_id: str | None
    beats: tuple[Any, ...]

    @property
    def last(self) -> int:
        """The part's last beat number (0 when every beat of it was dropped)."""
        return max((int(b.beat) for b in self.beats), default=0)


Observer = Callable[[str, Part], None]
_observers: list[Observer] = []


@contextmanager
def observe_settles(observer: Observer) -> Iterator[None]:
    """Test hook: ``observer(operation_id, part)`` is called as each primary settles."""
    _observers.append(observer)
    try:
        yield
    finally:
        _observers.remove(observer)


def settled(operation_id: str, part: Part) -> None:
    """Tell the observers ``part`` settled (nothing without one)."""
    for observer in list(_observers):
        observer(operation_id, part)


def boundaries(parts: Sequence[Part]) -> list[int]:
    """The last beat number of each part, increasing (an empty part leaves none)."""
    found: list[int] = []
    for part in parts:
        last = part.last
        if last and (not found or last > found[-1]):
            found.append(last)
    return found


def forward_filter(
    heard: Sequence[audience_rules.AudienceBeat],
    viewpoint: str,
    *,
    scene: perception.SceneState,
    declared: Mapping[int, Sequence[Any]],
    bounds: Sequence[int],
    level: perception.Level,
    names: Mapping[str, str],
    places: Mapping[str, str] | None = None,
    player_view: audience_rules.PlayerView = audience_rules.CHARACTER_VIEW,
    mode: str = perception.SEQUENTIAL,
) -> audience_rules.Filtered:
    """The forward-only audience filter (``core.epistemic.audience.filter_for_viewpoint`` per
    part): each part (beats up to each of ``bounds``, then the rest) is filtered over the beats
    up to its end and ``scene`` with the channels and barriers ``declared`` by those beats
    (``declared``: the topology propositions by beat), so a later beat's declaration never
    re-filters an earlier beat. Pure."""
    seen: list[audience_rules.Seen] = []
    withheld: list[audience_rules.AudienceBeat] = []
    last: audience_rules.Filtered | None = None
    low = 0
    for high in [*bounds, None]:
        prefix = [h for h in heard if high is None or h.beat <= high]
        state = perception.with_declared(
            scene,
            [
                p
                for n, props in sorted(declared.items())
                if high is None or n <= high
                for p in props
            ],
        )
        last = audience_rules.filter_for_viewpoint(
            prefix,
            viewpoint,
            scene=state,
            level=level,
            names=names,
            places=places,
            player_view=player_view,
            mode=mode,
        )

        def mine(number: int, low_: int = low, high_: int | None = high) -> bool:
            return number > low_ and (high_ is None or number <= high_)

        seen += [s for s in last.seen if mine(s.beat.beat)]
        withheld += [b for b in last.withheld if mine(b.beat)]
        if high is not None:
            low = high
    assert last is not None  # noqa: S101 - the loop runs at least once
    stated = last.audience_filter
    if stated == audience_rules.NOTHING_PERCEIVED and seen:
        stated = audience_rules.audience_filter_of(viewpoint, level, player_view)
    elif (
        seen == []
        and stated not in ("none", audience_rules.NOTHING_PERCEIVED)
        and player_view != audience_rules.STORY_VIEW
    ):
        stated = audience_rules.NOTHING_PERCEIVED
    return audience_rules.Filtered(tuple(seen), tuple(withheld), stated)


def message_parts(
    shown: Sequence[Beat], bounds: Sequence[int], names: Mapping[str, str], viewpoint: str
) -> list[str]:
    """Each delivered part's message (its beats' deterministic assembly; the follow-up's last),
    the empty ones left out. Joined by the assembly's separator they are the turn's message."""
    found: list[str] = []
    low = 0
    for high in [*bounds, None]:
        part = [b for b in shown if b.beat > low and (high is None or b.beat <= high)]
        text = deterministic_assembly(part, names, viewpoint)
        if text:
            found.append(text)
        if high is not None:
            low = high
    return found


def assembled(parts: Sequence[str]) -> str:
    """The turn's message from its parts' messages."""
    return SEPARATOR.join(parts)


# -- stage commits (#1113) -----------------------------------------------------------------------

DEADLINE = "deadline"
BUDGET = "budget"


class Stopped(Exception):
    """#1113 (ADR-236): the turn stops after a committed speaker stage, its later primaries not
    rendered: the deadline passed (``deadline``) or a render could not be afforded
    (``budget``). The turn ends ``incomplete`` and the request answers what was committed."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def reason_of(error: BaseException) -> str:
    """Why a progressive turn ended incomplete, as a code (never content): a ``Stopped``
    reason, else the error's code (``model_unavailable``, ``timeline_changed``,
    ``revision_conflict``, ...), else ``failed``."""
    if isinstance(error, Stopped):
        return error.reason
    return str(getattr(error, "code", None) or "failed")


def advances_between(timing: TurnTiming, low: int, high: int) -> TurnTiming:
    """``timing`` with only the advances written at beats ``low < beat <= high`` (a speaker
    stage's: ``low`` the last beat an earlier stage committed, 0 for the first)."""
    return replace(
        timing, advances=tuple(a for a in timing.advances if low < a.beat_position <= high)
    )


def advances_after(timing: TurnTiming, low: int) -> TurnTiming:
    """``timing`` with only the advances after beat ``low`` (the completion's, after the
    speaker stages'; ``low`` 0: every one, as a ``whole`` turn records them)."""
    if low <= 0:
        return timing
    return replace(timing, advances=tuple(a for a in timing.advances if a.beat_position > low))


def effects_conflict(states: Sequence[str]) -> InvalidRequest:
    """#1113 (ADR-239): 422 ``validation_error`` (``reason: delivery_effects_conflict``) for a
    progressive turn on a story whose States include a ``synchronous`` write-capable
    provider's (``states``: their names): such an effect makes the turn a staged turn of its
    own (FR-EXT-16), whose outcome narration and message come after every primary."""
    message = (
        "delivery 'progressive' cannot run a turn on a story with a synchronous provider's "
        "State; set delivery 'whole'"
    )
    return InvalidRequest(
        message,
        {
            "field": "body.delivery",
            "reason": DELIVERY_EFFECTS_CONFLICT,
            "states": list(states),
            "errors": [
                {"field": "body.delivery", "message": message, "type": DELIVERY_EFFECTS_CONFLICT}
            ],
        },
    )


# -- early delivery (#1164) ---------------------------------------------------------------------

LEAD = EARLY_DELIVERY_LEAD
OFF = EARLY_DELIVERY_OFF
STREAM = EARLY_DELIVERY_STREAM
"""#1173, #1174 (ADR-261): the streamed first render's setting value (see the module
docstring)."""
STOP_EXTRACTION = "extraction"
"""A beat of the run sits in a group the extraction reads, or one phase A did not reach (or the
render was replaced because its extraction could not start)."""
STOP_VIOLATION = "violation"
"""A beat failed its check (a violation, a copied line, a hallucination, a closing screen) or
the settlement over the lead would change it (or the render was the safe fallback)."""
STOP_EFFECTS = "effects"
"""A beat carries effects, reschedules, clock advances or skips, or is a ``latent``, a narrated
reaction or the co-author player's narration."""
STOP_NARRATOR = "narrator"
"""The narrator's group needs the extraction."""
STOP_NO_VISIBLE = "no_visible"
"""The run holds no ``say`` or ``do`` of the speaker."""
STOP_HELD = "held"
"""A fallback line is held (ADR-243), so nothing commits before it."""
STOP_OFF = "off"
"""``early_delivery`` is ``off`` (counted by the metric only; the report has no ``lead``)."""
STOP_NOT_FIRST = "not_first"
"""The attempt starts after the first primary (a regeneration from a committed stage)."""
STOP_NONE = "none"
"""Nothing stopped the run: the lead is the whole render (#1174: or, under ``stream``, the
lead committed at its first ``say`` or ``do`` while the render streamed)."""
STOP_BUDGET = "budget"
"""#1175 (ADR-261): the render's first beat needed its own extraction while the render
streamed, and the budget could not fund the reserved call: the turn behaved as ``lead``."""
STOP_MALFORMED = "malformed"
"""#1176 (ADR-261): a streamed beat could not be taken on its own before any delivery: the
turn behaved as ``lead``."""
STOP_STREAM_CUT = "stream_cut"
"""#1176 (ADR-261): the stream was cut after the streamed lead was delivered; the complete
beats received stood and the turn continued."""
LEAD_STOPS = (
    STOP_EXTRACTION,
    STOP_VIOLATION,
    STOP_EFFECTS,
    STOP_NARRATOR,
    STOP_NO_VISIBLE,
    STOP_HELD,
    STOP_OFF,
    STOP_NOT_FIRST,
    STOP_NONE,
    STOP_BUDGET,
    STOP_MALFORMED,
    STOP_STREAM_CUT,
)
DELIVERED = "delivered"
"""``epistrel_progressive_lead_total``'s outcome for a delivered lead (else its stop code)."""
LEAD_TAIL_DROPPED = "lead_tail_dropped"
"""Degradation (#1164, ADR-258): a rebase at the commit of the first speaker's second stage kept
its delivered lead as its whole part and dropped the rest of its render (cause ``rebase``)."""
LEAD_KINDS = frozenset({"say", "do", "narration", "think"})
STREAM_TAIL_DROPPED = "stream_tail_dropped"
"""Degradation (#1176, ADR-261): after a streamed delivery, beats of the rest of the render
were dropped (cause ``invalid_structure``: the whole reply failed validation and they failed
it on their own)."""
TAIL_INVALID_STRUCTURE = "invalid_structure"
TAIL_STREAM_CUT = STOP_STREAM_CUT
TAIL_OUTPUT_POLICY = "output_policy"
"""#1176: ``Lead.tail``'s causes: the reply failed validation, the stream was cut, or the
output gate rejected the draft (its violating tail beats went to the repair ladder)."""


def early_delivery_of(story: StorySettings, profile_id: str | None) -> str:
    """The story's effective ``early_delivery``: ``off`` unless its delivery is progressive;
    its own value when set (``off``, ``lead`` or ``stream``); else ``stream`` under the
    Interactive preset (ADR-265; ``lead`` before it) and ``off`` otherwise."""
    if delivery_of(story) != PROGRESSIVE:
        return OFF
    found = getattr(story, "early_delivery", None)
    if found is not None:
        return str(found)
    return STREAM if profile_id == INTERACTIVE_PRESET_ID else OFF


@dataclass(frozen=True, slots=True)
class Lead:
    """The first speaker's lead (see the module docstring): its beats (none: no lead) and why
    the run ended (``STOP_NONE``: at the render's end)."""

    speaker: str | None = None
    beats: tuple[Any, ...] = ()
    stop: str = STOP_NONE
    mode: str | None = None
    """#1174: under ``early_delivery = stream``, how the first render ran: ``stream`` (it
    streamed, its lead decided beat by beat) or ``lead`` (it did not stream). ``None`` under
    ``lead``, whose report has no ``mode``."""
    tail: tuple[int, str] | None = None
    """#1176: after a streamed delivery, how many beats of the rest of the render did not
    stand as received, and why (``TAIL_*``); ``None`` when nothing happened to it."""
    stream: str | None = None
    """#1177: under ``stream``, how the first render came (``adapter.StreamOutcome``), or
    ``None`` when it was not asked to stream."""
    first_beat_ms: int | None = None
    ttft_ms: int | None = None
    """#1177: when the first render streamed (``used``), the time from the request's
    acceptance to its first complete beat and to its first token; ``None`` otherwise."""

    @property
    def delivered(self) -> bool:
        return bool(self.beats)

    @property
    def numbers(self) -> frozenset[int]:
        return frozenset(int(b.beat) for b in self.beats)

    @property
    def last(self) -> int:
        return max((int(b.beat) for b in self.beats), default=0)

    def outcome(self) -> str:
        """``epistrel_progressive_lead_total``'s outcome."""
        return DELIVERED if self.delivered else self.stop

    def report(self) -> dict[str, Any]:
        """``turn_report.multi.lead``: codes and counts only (invariant 3); ``mode``, and
        #1177's ``stream``, ``first_beat_ms`` and ``ttft_ms`` (each possibly null), under
        ``stream`` only (#1174)."""
        found: dict[str, Any] = {
            "delivered": self.delivered,
            "beats": len(self.beats),
            "stop": self.stop,
        }
        if self.mode is not None:
            found["mode"] = self.mode
            found["stream"] = self.stream
            found["first_beat_ms"] = self.first_beat_ms
            found["ttft_ms"] = self.ttft_ms
        if self.tail is not None:
            found["tail"] = {"dropped": self.tail[0], "cause": self.tail[1]}
        return found

    def before(self, number: int, stop: str) -> Lead:
        """The lead cut before beat ``number``, which ``stop`` stopped."""
        return lead_of(self.speaker, [b for b in self.beats if int(b.beat) < number], stop)


def count_lead(outcome: str) -> None:
    """``epistrel_progressive_lead_total{outcome}``: one progressive turn's lead decision (a
    code, invariant 3)."""
    PROGRESSIVE_LEADS.labels(outcome=outcome).inc()


def lead_of(speaker: str | None, run: Sequence[Any], stop: str) -> Lead:
    """``run`` as the lead when it holds a ``say`` or ``do`` of ``speaker`` (not the
    narrator's), else no lead (``stop``, or ``no_visible`` when nothing stopped the run)."""
    if not any(
        b.kind in ("say", "do") and b.character_id == speaker and not b.narrator for b in run
    ):
        return Lead(speaker, (), STOP_NO_VISIBLE if stop == STOP_NONE else stop)
    return Lead(speaker, tuple(run), stop)


def beat_stop(beat: Any) -> str | None:
    """The static part of the lead rule for one beat: ``effects`` for a kind the lead never
    holds (``latent``, a narrated reaction) or a beat carrying effects, reschedules or clock
    advances; else ``None``."""
    if beat.kind not in LEAD_KINDS or getattr(beat, "narrated_by", None) is not None:
        return STOP_EFFECTS
    if beat.effects or beat.reschedules or beat.advances:
        return STOP_EFFECTS
    return None


def stream_waits(beat: Any) -> bool:
    """#1174 (ADR-261): whether a streamed beat waits, so the streamed lead ends before it and
    the render's end decides the lead, as under ``lead``: a beat other than ``say`` with an
    inner-state cue (a later ``think`` of the render could make it a think leak), or one
    declaring a step (the render's steps come after its beats). A beat naming a person the cast
    does not resolve waits too, read from phase A's mentions (``TurnCheck.unknown_names``)."""
    if beat.kind != "say" and inner_state.has_cue(beat.text):
        return True
    return bool(getattr(beat, "step", 0))


@dataclass(slots=True)
class StreamState:
    """#1174: the first render under ``early_delivery = stream``, as one attempt of the turn
    follows it beat by beat (see the module docstring). Holds no text of its own beyond the
    beats themselves; nothing of it is logged (invariant 3)."""

    streamed: bool = False
    """The first render streamed (its outcome ``used``): the turn's lead mode is ``stream``."""
    stopped: bool = False
    """No lead streams any more: the render's end decides the lead, as under ``lead``."""
    decls: list[Any] = field(default_factory=list)
    """The render's beats received so far, validated (``render.BeatDecl``)."""
    lead: Lead | None = None
    """The lead committed while the render streamed (its beats as they settled)."""
    raw: tuple[Any, ...] = ()
    """That lead's beats as received, before their check (the render's end compares them)."""
    introductions: Any = None
    """The lead's check's minted places and objects, which the whole render's check shares."""
    verifiers: list[Any] = field(default_factory=list)
    """Each early check's verifier, whose entailment answers the whole render's check reuses."""
    code: str | None = None
    """#1175, #1176: a stream stop code (``STOP_BUDGET``, ``STOP_MALFORMED``) the lead reports
    in place of the render's end's."""
    fixed: dict[int, Any] = field(default_factory=dict)
    """#1175, #1176: beat number to the claims an early check settled for it (a delivered
    beat's, or the first beat's extracted ones): the whole render's check takes them as they
    are, never extracting the beat again."""
    fixed_beats: dict[int, Any] = field(default_factory=dict)
    """Those beats as the early check read them (the whole render takes the claims only while
    its beat is the same)."""
    extracted: dict[int, str] = field(default_factory=dict)
    """#1175: the extraction state of each beat ``extract_ahead`` read (``ran``)."""
    received: list[Any] = field(default_factory=list)
    """#1176: the current attempt's complete beats as received (raw)."""
    first: Any = None
    """#1176: the first attempt's render (``Rendered``) and its draft, once produced."""
    tail: tuple[int, str] | None = None
    """#1176: what happened to the rest of the render after the delivery (``Lead.tail``)."""
    gated: bool = False
    """#1176: the output gate rejected the first draft after the delivery; its violating tail
    beats go to the repair ladder."""
    outcome: str | None = None
    """#1177: how the first render came (``adapter.StreamOutcome``): ``stream_mode``'s answer
    when that kept it from streaming, else the streamed render's own; ``None`` when it was not
    asked to stream."""
    marks: StreamMarks = field(default_factory=StreamMarks)
    """#1177: when the streamed render's first token and first beat came."""
    adopted: Any = None
    """#1177: the delivered lead's early verification (``pipeline.Adopted``), which the whole
    render's check takes in place of verifying those beats again."""

    @property
    def mode(self) -> str:
        """``multi.lead.mode``: ``stream`` when the first render streamed, else ``lead``."""
        return STREAM if self.streamed else LEAD

    def stop(self, code: str | None = None) -> None:
        """No lead streams from here on; ``code`` (#1175, #1176) when it is one the lead
        reports."""
        self.stopped = True
        if code is not None and self.code is None:
            self.code = code


def lead_prefix(
    beats: Sequence[Any], speaker: str | None, stops: Sequence[Callable[[Any], str | None]]
) -> Lead:
    """The longest run of ``beats`` (in beat order) from the first in which no rule of
    ``stops`` (each a code or ``None``) stops a beat, as the lead (``lead_of``). Pure."""
    run: list[Any] = []
    stop = STOP_NONE
    for b in sorted(beats, key=lambda b: int(b.beat)):
        found = next((code for check in stops if (code := check(b)) is not None), None)
        if found is not None:
            stop = found
            break
        run.append(b)
    return lead_of(speaker, run, stop)


__all__ = [
    "BUDGET",
    "DEADLINE",
    "DELIVERED",
    "LEAD",
    "LEAD_KINDS",
    "LEAD_STOPS",
    "LEAD_TAIL_DROPPED",
    "OFF",
    "PROGRESSIVE",
    "STOP_BUDGET",
    "STOP_EFFECTS",
    "STOP_EXTRACTION",
    "STOP_HELD",
    "STOP_MALFORMED",
    "STOP_NARRATOR",
    "STOP_NONE",
    "STOP_NOT_FIRST",
    "STOP_NO_VISIBLE",
    "STOP_OFF",
    "STOP_STREAM_CUT",
    "STOP_VIOLATION",
    "STREAM",
    "STREAM_TAIL_DROPPED",
    "TAIL_INVALID_STRUCTURE",
    "TAIL_OUTPUT_POLICY",
    "TAIL_STREAM_CUT",
    "WHOLE",
    "Lead",
    "Part",
    "Stopped",
    "StreamState",
    "advances_after",
    "advances_between",
    "assembled",
    "beat_stop",
    "boundaries",
    "count_lead",
    "delivery_of",
    "early_delivery_of",
    "effects_conflict",
    "forward_filter",
    "is_progressive",
    "lead_of",
    "lead_prefix",
    "message_parts",
    "observe_settles",
    "reason_of",
    "refuses_simultaneous",
    "settled",
    "stream_waits",
]
