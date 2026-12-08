"""Assembling a structured render's prompt (docs/02 §5's Generation and Director rows,
FR-MEM-5, FR-RATE-4, FR-LITE-3, FR-SCN-11; #150).

``character_inputs`` builds the ``generation`` inputs of one character's render: the turn's
shared sections (the rating guidance first, the custom instructions, a scenario story's scenario
text, and, with shared character knowledge only, the story's text pins (#60, FR-LITE-3) and the
rolling summary when the profile keeps one), the rendering character's definition and
deflection style, and every knowledge section from its ``core.epistemic.context.CharacterContext``
and nothing else (#170, NFR-PRIV-4): its own age, belief state and private memories (#172) under
per-character partitions,
the scene (#137: the place and who is present, with apparent age bands), its viewpoint-filtered
working memory (FR-MEM-11: this turn's narration and the player's input included, as it
perceived them), the player's input itself as it perceived it (#572: the words in full, else an
envelope such as "Wren whispers something to Marcus"; ``CharacterContext.player_say``,
``player_do``, ``player_heard``), ``## Just now`` (#174: in a ``sequential`` turn, the
verified beats the earlier primaries rendered, as it perceived them), #141's retrieved context
and the canon retrieval found. Nothing from another character's private records is there, and
the director's notes are the narrator's alone.
Under per-character partitions (``CharacterContext.partitioned``) a character render takes no
turn section that is not viewpoint-scoped (#544): the rolling summary (written from the
requester's composed view, a whisper to the player included) and the text pins (author text
with no visibility) stay the narrator's. The author's pinned memories still reach the character
through retrieval's pin source, which applies its viewpoint filter (#147, FR-MEM-8). Per-viewpoint
summaries are not built.
``python -m tools.gates check-character-context`` keeps ``structured_generation.j2`` rendered
only from inputs this function built, and every section it passes classified (``SECTIONS``).

``narrator_inputs`` builds the narrator's: the same sections for the omniscient narrator, plus
the scenario's director guidance labelled apart from the facts (``director_notes``, #122; and
the structured genesis's ``director`` items, #149's ``deferred_items``), never a character's
definition. ``age_inputs`` builds the age repair's: the guidance, the custom instructions, the
scene and each introduced character with its clue.

**Tracked values** (#187, FR-TURN-11; owner decision 2026-10-30): with the story's
``states.level`` at ``on``, a character render's ``## Tracked values`` comes from its
``CharacterContext`` (the player-visible States it may change, the effect syntax, never a
value), and the narrator's from ``orchestrator.structured.effects.narrator_lines`` (every State,
hidden ones included, with its value at the turn's start and its constraints).

**External data** (#208, FR-EXT-5): a value a provider answered reaches only the narrator, as
one fenced block per pinned value in ``## External data`` (``external_data``,
``orchestrator.providers.sanitize``); its ``## Tracked values`` line points at the block and
carries no value. A character render never gets the section (``check-character-context``
classifies it narrator-only): it learns a value only as a belief through ``build_context``.

**Time** (#200, FR-CLOCK-11): a character render's ``## Your sense of time`` is its
``CharacterContext.time_belief`` (its own time belief, never the clock); the narrator's
``## Time`` names the objective time as the turn starts (``RenderSections.clock_now``, which
``check-character-context`` classifies narrator-only).

**The cap** (``render.prompt_token_budget``, ``len // 4`` tokens): over it, retrieved items
are dropped from the end first, then canon lines, then working memory from the oldest beat
(``## Just now``, ``## Tracked values`` and ``## External data`` count against the cap and are
never dropped). The
belief state and the private memories sit with the definition and the pins (U-31's top tier):
they are never dropped before a retrieved item (they are bounded at the source,
``context.BELIEFS_MAX`` and ``context.PRIVATE_MAX``).

**Cited lines** (#994, FR-TURN-8): the prompt shows no record ids, so a ``think`` that reasons
toward a belief cites the text entries it rests on, copied. ``cite_lines`` maps each line the
character's prompt showed under ``## What you remember``, ``## Retrieved`` and ``## Canon``
after the cap (``normalize_cite``'d) to the records behind it (``event:<id>``,
``<item kind>:<id>``, ``fact:<id>``), from the context's in-memory ids; a line the cap dropped
is never in it. The commit resolves a copied cite through it (``turn_edges``). Nothing of it is
persisted or traced.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace

from epistrel.core.epistemic.context import CharacterContext
from epistrel.core.turns import CastEntry
from epistrel.orchestrator.models.registry import (
    AgeClue,
    CharacterDefinition,
    GenerationInputs,
    PlayerInput,
)

PLAYER = "Player"


@dataclass(frozen=True, slots=True)
class RenderSections:
    """What one render's prompt is made of, as the turn read it."""

    guidance: str = ""
    instructions: str = ""
    scenario_text: str = ""
    director_notes: str = ""
    pins: tuple[str, ...] = ()
    segments: tuple[str, ...] = ()
    scene: str = ""
    working_memory: tuple[str, ...] = ()
    just_now: tuple[str, ...] = ()
    """#174: a ``sequential`` turn's earlier primaries' staged beats, as the character perceived
    them (``## Just now``): counted against the cap, never dropped by it."""
    retrieved: tuple[str, ...] = ()
    canon: tuple[str, ...] = ()
    constraints: tuple[str, ...] = field(default_factory=tuple)
    resolution_steering: str = ""
    """#154 (FR-COMMIT-11): ``RESOLUTION_STEERING`` when an open thunk introduced in an earlier
    turn is in the context, else empty."""
    length_target: str = ""
    """#464 (FR-RESP-3): the requested response length as a target in words
    (``render.length_line``); the pipeline also holds the render to it."""
    illustrate_instruction: str = ""
    """#265 (FR-IMG-6): automatic illustration's fixed instruction, set only when the story is
    ``auto``, an image adapter is configured and its cap is above 0."""
    salience_instruction: str = ""
    """#1108: the render's salience instruction (``render.SALIENCE_INSTRUCTION``), set only when
    the story's ``commitment.salience`` is ``declared``."""
    opener_instruction: str = ""
    """#1167 (ADR-259): the opener steer (``render.OPENER_INSTRUCTION``), set only for the first
    primary's render when the turn's ``early_delivery`` is ``lead``; never the narrator's
    (``narrator_inputs`` passes it nowhere)."""
    belief_steps: bool = False
    """#168 (FR-TURN-12): the rendering character keeps its own beliefs, so its prompt carries
    ``## How to change your mind`` (the step contract and the ``think`` cite instruction)."""
    tracked: tuple[str, ...] = ()
    """#187: ``## Tracked values``: counted against the cap, never dropped by it."""
    tracked_syntax: str = ""
    """#187: the effect syntax and its example (with ``tracked``)."""
    external: tuple[str, ...] = ()
    """#208: the narrator's ``## External data``, one fenced block per pinned provider value
    (``PinnedReads.blocks``): counted against the cap, never dropped by it, never a
    character's (``character_inputs`` empties it)."""
    clock_contract: bool = False
    """#194: the story runs the world clock, so the render's prompt carries ``## Time`` (time
    advances, ``time`` steps and ``flashback``)."""
    clock_now: str = ""
    """#200: the narrator's objective time as the turn starts; never a character's
    (``character_inputs`` passes it nowhere: a character gets its own ``time_belief``)."""
    present_benched: tuple[str, ...] = ()
    """#832 (FR-MULTI-14): the names of the characters benched ``present`` in the scene, for the
    narrator's and each primary's "Present but not taking part" line (never their dialogue)."""
    pending_outcomes: tuple[str, ...] = ()
    """#209: the narrator's ``## Awaiting the game``, the changes the last turns asked of the
    consumer with no outcome yet (``effects.pending_outcomes``): counted against the cap, never
    dropped by it, never a character's (``character_inputs`` empties it)."""


RESOLUTION_STEERING = (
    "If this turn settles something an earlier turn left open (who knocked, what was in the "
    "box), resolve toward insignificance; prefer entities with no history here."
)
"""The deferral bias (FR-COMMIT-11, #154): generation steering, not a hard check."""

KNOWLEDGE_STEERING = (
    "An earlier turn settled something on a character who would plausibly have known it all "
    "along; keep what that character says and does consistent with having known it."
)
"""The could-have-known steer (FR-COMMIT-11, #165): the render after a soft flag only."""

TIME_STEERING = (
    "Nobody here knows exactly what time it is. Have the scene establish the current time "
    "naturally (someone checks a phone or a watch, a clock strikes), and do not say that any "
    "appointment has arrived."
)
"""The establish-time steer (FR-CLOCK-18, #197): the narrator's renders after a
``possibly_due`` pause, until the anchor is refined. Never a character's input."""


def tokens(text: str) -> int:
    return len(text) // 4


def _size(sections: RenderSections) -> int:
    parts = (
        sections.guidance,
        sections.instructions,
        sections.scenario_text,
        sections.director_notes,
        sections.scene,
        *sections.pins,
        *sections.segments,
        *sections.working_memory,
        *sections.just_now,
        *sections.tracked,
        sections.tracked_syntax,
        *sections.external,
        *sections.pending_outcomes,
        *sections.retrieved,
        *sections.canon,
    )
    return sum(tokens(p) for p in parts)


def capped(sections: RenderSections, budget: int) -> RenderSections:
    """``sections`` within ``budget`` tokens: retrieved items dropped from the end first, then
    canon lines, then working memory from the oldest (see the module docstring)."""
    out = sections
    while _size(out) > budget and out.retrieved:
        out = replace(out, retrieved=out.retrieved[:-1])
    while _size(out) > budget and out.canon:
        out = replace(out, canon=out.canon[:-1])
    while _size(out) > budget and out.working_memory:
        out = replace(out, working_memory=out.working_memory[1:])
    return out


def _player(actor: CastEntry, say: str | None, do: str | None) -> PlayerInput:
    return PlayerInput(name=actor.name, say=say, do=do)


def _perceived_player(actor: CastEntry, context: CharacterContext) -> PlayerInput:
    """#572 (FR-MEM-11, NFR-PRIV-4): the player's input as ``context``'s character perceived it,
    routed with its qualifiers: never the typed text a whisper kept from it."""
    return PlayerInput(
        name=actor.name,
        say=context.player_say,
        do=context.player_do,
        heard=list(context.player_heard),
    )


def character_inputs(
    context: CharacterContext,
    sections: RenderSections,
    character: CastEntry,
    actor: CastEntry,
    *,
    budget: int,
    others_present: Sequence[str] = (),
    interjections: bool = False,
    player_requests: Sequence[str] = (),
) -> GenerationInputs:
    """The ``generation`` inputs of ``character``'s render (``structured_generation.j2``): the
    shared ``sections`` and ``context``'s knowledge sections (see the module docstring);
    #176: ``others_present``, the reactive characters it may narrate reactions for; #180:
    ``player_requests``, what an ``own_character`` player's input asked of it; #572: the
    player's input as the character perceived it, from ``context``."""
    if context.character_id != character.id:
        raise ValueError("a character's render takes that character's own context")
    s = capped(
        replace(
            sections,
            # #544: not viewpoint-scoped, so never in a partitioned character's prompt.
            pins=() if context.partitioned else sections.pins,
            segments=() if context.partitioned else sections.segments,
            scene=context.scene,
            working_memory=context.working_memory,
            just_now=context.just_now,
            tracked=context.tracked,
            tracked_syntax=context.tracked_syntax,
            # #208: provider content is the narrator's alone; a character learns a value only
            # as a belief through build_context (#170).
            external=(),
            # #209 (FR-EXT-21 (e)): a character learns an outcome only by perception.
            pending_outcomes=(),
            retrieved=context.retrieved,
            canon=context.canon,
        ),
        budget,
    )
    return GenerationInputs(
        rating_guidance=s.guidance,
        custom_instructions=s.instructions,
        scenario_text=s.scenario_text,
        character_definitions=[
            CharacterDefinition(
                name=character.name,
                definition=character.definition,
                deflection_style=character.deflection_style,
            )
        ],
        own_age=context.own_age,
        beliefs=list(context.belief_lines),
        # #200 (FR-CLOCK-11): the character's own sense of time, never the clock.
        time_belief=context.time_belief or "",
        private_memories=list(context.private_memories),
        pinned_memories=list(s.pins),
        summary_segments=list(s.segments),
        voiced_characters=[character.name],
        policy_constraints=list(s.constraints),
        resolution_steering=s.resolution_steering,
        length_target=s.length_target,
        illustrate_instruction=s.illustrate_instruction,
        salience_instruction=s.salience_instruction,
        opener_instruction=s.opener_instruction,
        belief_steps=s.belief_steps,
        clock_contract=s.clock_contract,
        player_input=_perceived_player(actor, context),
        scene=s.scene,
        working_memory=list(s.working_memory),
        just_now=list(s.just_now),
        others_present=list(others_present),
        present_benched=list(s.present_benched),
        interjections=interjections,
        player_requests=list(player_requests),
        tracked_values=list(s.tracked),
        tracked_syntax=s.tracked_syntax,
        retrieved_memories=list(s.retrieved),
        canon_facts=list(s.canon),
    )


_SPACES = re.compile(r"\s+")
_QUOTES = (('"', '"'), ("'", "'"), ("\u201c", "\u201d"), ("\u2018", "\u2019"))
FACT_RECORD = "fact"
"""The record kind of a ``## Canon`` line in ``cite_lines`` (``fact:<id>``)."""


def normalize_cite(text: str) -> str:
    """#994: a cited text entry or a prompt line as ``cite_lines`` compares them: runs of
    whitespace collapsed to one space, stripped, one leading ``- `` list marker dropped, then
    one pair of surrounding quotes. Nothing else: case and punctuation are kept."""
    found = _SPACES.sub(" ", text).strip()
    if found.startswith("- "):
        found = found[2:].strip()
    for left, right in _QUOTES:
        if len(found) >= 2 and found.startswith(left) and found.endswith(right):
            found = found[1:-1].strip()
            break
    return found


def cite_lines(context: CharacterContext, inputs: GenerationInputs) -> dict[str, frozenset[str]]:
    """#994: the lines ``inputs`` (``character_inputs(context, …)``) showed under
    ``## What you remember``, ``## Retrieved`` and ``## Canon``, normalised, each to the
    records behind it (``event:<id>``, ``<item kind>:<id>``, ``fact:<id>``). ``capped`` keeps a
    prefix of the retrieved and canon lines and a suffix of the working memory, so the shown
    lines' ids are the same slice of the context's; a section whose lines came without ids, or
    whose shown lines are not that slice, adds nothing. A line shown for two records maps to
    both (an ambiguous cite resolves to none); the same record twice counts once."""
    found: dict[str, set[str]] = {}

    def add(lines: Sequence[str], keys: Sequence[str]) -> None:
        for line, key in zip(lines, keys, strict=True):
            normal = normalize_cite(line)
            if normal:
                found.setdefault(normal, set()).add(key)

    working = list(inputs.working_memory)
    kept = len(context.working_memory) - len(working)
    if len(context.working_ids) == len(context.working_memory) and (
        list(context.working_memory[kept:]) == working
    ):
        add(working, [f"event:{i}" for i in context.working_ids[kept:]])
    retrieved = list(inputs.retrieved_memories)
    if len(context.retrieved_ids) == len(context.retrieved) and (
        list(context.retrieved[: len(retrieved)]) == retrieved
    ):
        add(retrieved, context.retrieved_ids[: len(retrieved)])
    canon = list(inputs.canon_facts)
    if len(context.canon_ids) == len(context.canon) and (
        list(context.canon[: len(canon)]) == canon
    ):
        add(canon, [f"{FACT_RECORD}:{i}" for i in context.canon_ids[: len(canon)]])
    return {line: frozenset(keys) for line, keys in found.items()}


def resolve_cites(cites: Sequence[str], lines: Mapping[str, frozenset[str]]) -> list[str]:
    """#994: the fact ids a ``think``'s ``cites`` name, given the render's ``cite_lines``. A
    cite that copies a shown line resolves to that line's record when it is exactly one and a
    canon fact; a line shown for a memory, or for more than one record, resolves to nothing.
    A cite matching no shown line passes through as given (a real record id keeps its
    acceptance; ``edges.fact_edges`` drops any that is not a fact id): nothing is invented."""
    out: list[str] = []
    for cite in cites:
        records = lines.get(normalize_cite(cite))
        if records is None:
            out.append(cite)
            continue
        if len(records) == 1:
            kind, _, record = next(iter(records)).partition(":")
            if kind == FACT_RECORD:
                out.append(record)
    return list(dict.fromkeys(out))


_RECORD_KINDS = {"event": "events", "fact": "facts", "belief": "beliefs", "utterance": "utterances"}
"""#1063: the ``cite_lines`` record kinds a step's record cite may name (the antecedent tables,
``core.antecedents.RECORD_TABLES``); a memory, episode or profile line names none of them."""


def resolve_record_cites(cites: Sequence[str], lines: Mapping[str, frozenset[str]]) -> list[str]:
    """#1063 (#994 AC 1): a ``StepDecl``'s record cites, given the render's ``cite_lines``. A
    cite that copies a shown line resolves to that line's record id when it is exactly one and
    of an antecedent kind (an event, a fact, a belief or an utterance), so the step verifier
    probes the record. Any other cite passes through as given: a real record id keeps its
    acceptance, and a copied line that names no single antecedent record is probed as text and
    rejected (``antecedent_invalid``), as before: nothing is invented."""
    out: list[str] = []
    for cite in cites:
        records = lines.get(normalize_cite(cite))
        if records is not None and len(records) == 1:
            kind, _, record = next(iter(records)).partition(":")
            if kind in _RECORD_KINDS and record:
                out.append(record)
                continue
        out.append(cite)
    return list(dict.fromkeys(out))


def narrator_inputs(
    sections: RenderSections,
    actor: CastEntry,
    *,
    say: str | None,
    do: str | None,
    budget: int,
    open_references: Sequence[str] = (),
) -> GenerationInputs:
    """The narrator's ``generation`` inputs (``narrator_generation.j2``); a follow-up render's
    (#146, FR-COMMIT-7) name the salient references it must settle."""
    s = capped(sections, budget)
    return GenerationInputs(
        rating_guidance=s.guidance,
        custom_instructions=s.instructions,
        scenario_text=s.scenario_text,
        director_notes=s.director_notes,
        pinned_memories=list(s.pins),
        policy_constraints=list(s.constraints),
        resolution_steering=s.resolution_steering,
        illustrate_instruction=s.illustrate_instruction,
        salience_instruction=s.salience_instruction,
        player_input=_player(actor, say, do),
        scene=s.scene,
        working_memory=list(s.working_memory),
        retrieved_memories=list(s.retrieved),
        canon_facts=list(s.canon),
        open_references=list(open_references),
        present_benched=list(s.present_benched),
        tracked_values=list(s.tracked),
        tracked_syntax=s.tracked_syntax,
        external_data=list(s.external),
        pending_outcomes=list(s.pending_outcomes),
        clock_contract=s.clock_contract,
        clock_now=s.clock_now,
    )


def age_inputs(
    sections: RenderSections,
    actor: CastEntry,
    clues: Sequence[tuple[str, str]],
) -> GenerationInputs:
    """The age repair's ``generation`` inputs (``age_repair.j2``): ``clues`` are each
    introduced character's name and what the render said about it."""
    return GenerationInputs(
        rating_guidance=sections.guidance,
        custom_instructions=sections.instructions,
        player_input=PlayerInput(name=actor.name),
        scene=sections.scene,
        introductions=[AgeClue(name=name, clue=clue) for name, clue in clues],
    )


def working_line(kind: str, name: str | None, text: str, *, own: bool) -> str:
    """One working-memory beat as a prompt line: ``Bobby says: …``, ``Bobby does: …``, a
    narration verbatim, and the rendering character's own thought as ``(You think) …``."""
    body = text.strip()
    if kind == "say" and name:
        return f"{name} says: {body}"
    if kind == "do" and name:
        return f"{name} does: {body}"
    if kind == "think" and own:
        return f"(You think) {body}"
    if kind == "think" and name:
        return f"({name} thinks) {body}"
    return body


__all__ = [
    "FACT_RECORD",
    "KNOWLEDGE_STEERING",
    "PLAYER",
    "RESOLUTION_STEERING",
    "TIME_STEERING",
    "RenderSections",
    "age_inputs",
    "capped",
    "character_inputs",
    "cite_lines",
    "narrator_inputs",
    "normalize_cite",
    "resolve_cites",
    "resolve_record_cites",
    "tokens",
    "working_line",
]
