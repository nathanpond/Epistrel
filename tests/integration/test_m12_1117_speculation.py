"""#1117 (ADR-240; FR-MULTI-11, NFR-PERF-7, NFR-DETERM-1): next-speaker speculation.

Under ``speculate = on`` a sequential turn starts the next primary's render while the one
before it is checked, and keeps it only when its prompt, rebuilt once that primary settles, is
byte-identical. Each replay runs on a fresh database under the stub, once with the setting off
and once forced on (``_forced``), and the determinism comparator compares the two, the
speculation's own traces aside (``unspeculated``: ``turn_report.multi.speculation``, the calls
marked ``stage: speculation`` and their count in ``budget``) and wall-clock timings (``untimed``:
``multi.lead``'s ``first_beat_ms`` and ``ttft_ms`` under ``early_delivery = stream``, #1213 item
4):

- ``test_m12_1117_adopted``: Bobby's beat is accepted as it is, so Jenni's speculative render is
  adopted (one render call for her, its prompt the one the sequential path sends) and the turn
  is identical to ``off``.
- ``test_m12_1117_repaired``: Bobby's contradicted age is repaired, so Jenni's speculative
  prompt (with his unrepaired line) differs from the rebuilt one: the speculation is discarded,
  she renders again against his repaired line, and the turn is identical to ``off``
  (complement of adoption).
- ``test_m12_1117_budget_too_tight``: a call budget whose remainder cannot pay for a
  speculation starts none (``epistrel_speculation_total{outcome="unafforded"}``), and the turn
  is identical to ``off``.
- ``test_m12_1117_off_is_unchanged``: under ``off`` (the default) no speculation runs, the report
  has no ``speculation`` key and nothing is marked ``stage: speculation``.
- ``test_m12_1117_progressive_adopted`` (#1113 with #1117): under ``delivery = progressive``
  Bobby settles and commits as a stage before Jenni's prompt is rebuilt, his line (and the
  player's input, with the first stage) then read from the working memory as well as ``## Just
  now``; the speculation read them so too, so it is adopted and the turn is identical to
  ``off``. ``test_m12_1117_progressive_repaired`` is its complement (a repaired line discards).
  #1213 item 4 (#1117): both also run under ``early_delivery = stream`` (the Interactive
  default, ADR-265), the first render streamed, with the same outcome.
- ``test_m12_1117_progressive_deadline``: the deadline passing after Bobby's stage stops the turn
  (``progressive.Stopped``) with Jenni's speculative render in flight: it is cancelled, resolved
  as discarded with its calls counted as ``speculation``, and nothing renders after it.
- ``test_m12_1117_settings``: ``speculate`` reads, writes and resets through ``PATCH
  /settings``; an unknown value is 422.
- ``test_m12_1117_guard_changed`` (#1150): Jenni's prompt is unchanged but the guard context her
  speculative output check read is not the settled one on what the gate reads (a cast member's
  presence or age, in the context it gated with or in its draft's): ``same_guard`` refuses it,
  the speculation is discarded and the turn is identical to ``off``. Complement: a change the
  gate does not read (``elapsed_minutes`` short of a year, as a progressive stage's clock
  advance makes) is adopted.
- ``test_m12_1117_read_set_changed`` (#1150): Jenni's prompt is unchanged but a key her
  speculative context read answers otherwise than the same key in the turn's read set:
  ``consistent`` refuses it, the speculation is discarded and the turn is identical to ``off``.

Both #1150 tests skew the speculation's own reads through a ``Speculation`` subclass
(``_skewed``) rather than a story: a stage that changes what the gate or a read-set key reads
also reaches Jenni's prompt in every story the stub can script (presence and location show in
the scene, an age only moves with the clock, a key's rows are the context's), so the prompt hash
already discards it. The skew leaves the prompt byte-identical, so only the check under test
can refuse the speculation; adoption itself runs as in the turn.
"""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.db import make_engine
from epistrel.core.events.operation import Operation
from epistrel.core.readset import QueryKey, StructuredReadSet
from epistrel.orchestrator.budget import TurnBudget
from epistrel.orchestrator.models.metrics import sample
from epistrel.orchestrator.policies.age import CastMember
from epistrel.orchestrator.policies.store import GuardContext
from epistrel.orchestrator.structured import speculation
from epistrel.testing.determinism import Normalizer, differences, state
from tests import multi_support as ms
from tests.auth_support import auth_settings
from tests.conformance.conftest import migrated_database
from tests.determinism.test_determinism import masked
from tests.fixtures.key_room import KeyRoom, key_room
from tests.idempotency_support import KEY
from tests.respond_support import body, respond_client
from tests.story_support import READ, WRITE
from tests.structured_turn_support import age_fact, beat, claim, turn_report

pytestmark = pytest.mark.integration

ASKS = "Jenni, did you leave the lamp on?"
ANSWERS = "Yes, for Cal."
OLD = "I'm 70."
REPAIRED = "I'm 40."
"""The repair ladder's narrowing of ``OLD`` to the canon age."""
SPECULATION = "speculation"


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


@contextmanager
def _forced(monkeypatch: pytest.MonkeyPatch, on: bool) -> Iterator[None]:
    """Every story speculates (``on``), with no settings write the comparator would see."""
    with monkeypatch.context() as patched:
        if on:
            patched.setattr(speculation, "enabled", lambda settings: True)
        yield


def _speculative(found: Any, into: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every call entry in ``found`` marked ``stage: speculation``."""
    if isinstance(found, dict):
        if found.get("stage") == SPECULATION:
            into.append(found)
        for value in found.values():
            _speculative(value, into)
    elif isinstance(found, list):
        for item in found:
            _speculative(item, into)
    return into


def unspeculated(found: Any, calls: list[dict[str, Any]] | None = None) -> Any:
    """``found`` without the speculation's own traces (see the module docstring): its report,
    its calls (``calls``: the turn's, when ``found`` does not list them), and their share of
    ``call_counts`` and ``budget.used``."""
    return _without(found, _speculative(found, []) if calls is None else calls)


def _without(found: Any, calls: list[dict[str, Any]]) -> Any:
    if isinstance(found, list):
        return [
            _without(item, calls)
            for item in found
            if not (isinstance(item, dict) and item.get("stage") == SPECULATION)
        ]
    if not isinstance(found, dict):
        return found
    out = {k: _without(v, calls) for k, v in found.items()}
    multi = out.get("multi")
    if isinstance(multi, dict):
        multi.pop(SPECULATION, None)
    for name in ("call_counts", "model_calls_by_purpose"):
        counts = out.get(name)
        if not isinstance(counts, dict):
            continue
        for call in calls:
            counts[call["purpose"]] -= 1
            if not counts[call["purpose"]]:
                del counts[call["purpose"]]
    budget = out.get("budget")
    if isinstance(budget, dict) and "used" in budget:
        by_kind = budget.get("used_by_kind")
        if isinstance(by_kind, dict):
            budget["used"] -= by_kind.pop(SPECULATION, 0)
        else:
            budget["used"] -= sum(1 for c in calls if c["purpose"] != "embedding")
    return out


TIMINGS = ("first_beat_ms", "ttft_ms")
"""#1177: ``multi.lead``'s wall-clock timings under ``early_delivery = stream``."""


def untimed(found: Any) -> Any:
    """#1213 item 4 (#1117): ``found`` with each ``multi.lead`` timing (``TIMINGS``) that is set
    replaced by a mark, so two runs compare equal when their streams' clocks differ; a timing
    that is null on one side and set on the other still differs."""
    if isinstance(found, list):
        return [untimed(item) for item in found]
    if not isinstance(found, dict):
        return found
    out = {k: untimed(v) for k, v in found.items()}
    multi = out.get("multi")
    lead = multi.get("lead") if isinstance(multi, dict) else None
    if isinstance(lead, dict):
        for key in TIMINGS:
            if lead.get(key) is not None:
                lead[key] = "«ms»"
    return out


def _reports(found: Any, into: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every ``multi.speculation`` in ``found``."""
    if isinstance(found, dict):
        multi = found.get("multi")
        if isinstance(multi, dict) and SPECULATION in multi:
            into.append(multi[SPECULATION])
        for value in found.values():
            _reports(value, into)
    elif isinstance(found, list):
        for item in found:
            _reports(item, into)
    return into


Script = Callable[[Any, AsyncEngine, KeyRoom], Awaitable[None]]


async def _patch(client: Any, story: str, **values: Any) -> Any:
    return await client.patch(f"/stories/{story}/settings", json=values, headers=WRITE)


async def _replay(
    pg_url: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    on: bool,
    script: Script,
    story: dict[str, Any] | None = None,
    **room: Any,
) -> tuple[list[Any], Any, dict[str, Any], list[Any]]:
    """One two-primary turn (Bobby, then Jenni) on a fresh database, with the story settings
    ``story`` written first: its normalised answer, the database state, its turn report and
    the stub's calls."""
    with migrated_database(pg_url, f"epistrel_spec_{secrets.token_hex(4)}") as url:
        settings = auth_settings(url, model_adapter="stub")
        db = make_engine(settings)
        try:
            async with respond_client(settings, db) as (client, epistrel):
                stub = epistrel.models.stub
                normalize = Normalizer()
                found = await key_room(client, db, **room)
                if story:
                    patched = await _patch(client, found.story_id, **story)
                    assert patched.status_code == 200, patched.text
                stub.reset()
                await script(stub, db, found)
                with _forced(monkeypatch, on):
                    answer = await client.post(
                        f"/stories/{found.story_id}/respond",
                        json=body(
                            found.cal,
                            "What now?",
                            render_character_ids=[found.bobby, found.jenni],
                        ),
                        headers={**WRITE, KEY: "k-1"},
                    )
                assert answer.status_code == 200, answer.text
                report = await turn_report(db, found.story_id)
                return [normalize(answer.json())], await state(db), report, list(stub.calls)
        finally:
            await db.dispose()


def _jenni_renders(calls: list[Any]) -> list[Any]:
    return [
        c
        for c in calls
        if c.purpose == "generation"
        and c.response_schema == "CharacterRender"
        and any("## You are Jenni\n" in m.content for m in c.messages)
    ]


async def _compare(
    pg_url: str,
    monkeypatch: pytest.MonkeyPatch,
    script: Script,
    story: dict[str, Any] | None = None,
    **room: Any,
) -> tuple[dict[str, Any], list[Any], list[Any]]:
    """``off`` against forced ``on``: identical, the speculation aside. Answers the ``on``
    turn's ``multi.speculation`` and both runs' calls."""
    off_answers, off_state, off_report, off_calls = await _replay(
        pg_url, monkeypatch, on=False, script=script, story=story, **room
    )
    on_answers, on_state, on_report, on_calls = await _replay(
        pg_url, monkeypatch, on=True, script=script, story=story, **room
    )
    assert SPECULATION not in off_report["multi"]
    if story is not None and story.get("early_delivery") == "stream":
        # #1213 item 4: the first render streamed in both runs, so the timings were set.
        for report in (off_report, on_report):
            assert report["multi"]["lead"]["stream"] == "used", report["multi"]["lead"]
            assert all(report["multi"]["lead"][key] is not None for key in TIMINGS)
    assert differences(untimed(unspeculated(off_answers)), untimed(unspeculated(on_answers))) == []
    wasted = _speculative(on_answers, [])
    assert (
        differences(masked(untimed(off_state)), masked(untimed(unspeculated(on_state, wasted))))
        == []
    )
    found = _reports(on_report, [])
    assert len(found) == 1, on_report["multi"]
    return found[0], off_calls, on_calls


# -- adopted -------------------------------------------------------------------------------------


async def _accepted(stub: Any, engine: AsyncEngine, room: KeyRoom) -> None:
    del engine, room
    ms.renders_for(
        stub,
        "Bobby",
        ms.render(
            beat("think", "Bobby wonders about the ledger."),
            beat("say", ASKS, intent="sincere"),
        ),
    )
    ms.renders_for(stub, "Jenni", ms.render(beat("say", ANSWERS, intent="sincere")))


async def test_m12_1117_adopted(pg_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """See the module docstring."""
    adopted = sample("epistrel_speculation_total", outcome="adopted")
    found, off_calls, on_calls = await _compare(pg_url, monkeypatch, _accepted)
    assert found["started"] == 1
    assert found["adopted"] == 1
    assert found["discarded"] == 0
    assert sample("epistrel_speculation_total", outcome="adopted") == adopted + 1
    # One render for Jenni: the speculative one, its prompt the sequential path's.
    off_jenni, on_jenni = _jenni_renders(off_calls), _jenni_renders(on_calls)
    assert len(off_jenni) == len(on_jenni) == 1
    assert [m.content for m in on_jenni[0].messages] == [m.content for m in off_jenni[0].messages]
    assert ASKS in "\n".join(m.content for m in on_jenni[0].messages)


# -- discarded -----------------------------------------------------------------------------------


async def _contradicted(stub: Any, engine: AsyncEngine, room: KeyRoom) -> None:
    await age_fact(engine, room.story_id, room.bobby, 40)
    ms.renders_for(
        stub,
        "Bobby",
        ms.render(beat("say", OLD, intent="sincere", propositions=[claim("I", "age", "70")])),
    )
    ms.renders_for(stub, "Jenni", ms.render(beat("say", ANSWERS, intent="sincere")))


async def test_m12_1117_repaired(pg_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """See the module docstring."""
    discarded = sample("epistrel_speculation_total", outcome="discarded")
    found, off_calls, on_calls = await _compare(pg_url, monkeypatch, _contradicted)
    assert found["started"] == 1
    assert found["adopted"] == 0
    assert found["discarded"] == 1
    assert sample("epistrel_speculation_total", outcome="discarded") == discarded + 1
    off_jenni, on_jenni = _jenni_renders(off_calls), _jenni_renders(on_calls)
    assert len(off_jenni) == 1
    assert len(on_jenni) == 2  # the discarded speculation, then the sequential render
    speculative, kept = ("\n".join(m.content for m in c.messages) for c in on_jenni)
    assert OLD in speculative
    assert REPAIRED not in speculative
    assert REPAIRED in kept
    assert OLD not in kept
    assert [m.content for m in on_jenni[1].messages] == [m.content for m in off_jenni[0].messages]


# -- too tight to speculate ------------------------------------------------------------------

TIGHT = 10
"""A call budget the two-primary turn plays in full (it uses 8) whose remainder never covers a
speculation (its render and the margin for the profile's optional kinds)."""


async def test_m12_1117_budget_too_tight(pg_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """See the module docstring."""
    unafforded = sample("epistrel_speculation_total", outcome="unafforded")
    found, off_calls, on_calls = await _compare(pg_url, monkeypatch, _accepted, model_calls=TIGHT)
    assert found == {"started": 0, "adopted": 0, "discarded": 0, "latency_ms": 0}
    assert sample("epistrel_speculation_total", outcome="unafforded") == unafforded + 1
    assert len(_jenni_renders(on_calls)) == len(_jenni_renders(off_calls)) == 1
    # Complement: the same turn with the default budget speculates.
    found, _, _ = await _compare(pg_url, monkeypatch, _accepted)
    assert found["started"] == 1


# -- the setting, and off ------------------------------------------------------------------------


async def test_m12_1117_settings(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    """See the module docstring (the setting, and ``off_is_unchanged``)."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        room = await key_room(client, engine)
        story = room.story_id
        read = await client.get(f"/stories/{story}", headers=READ)
        assert read.json()["settings"]["speculate"] == "off"
        assert (await _patch(client, story, speculate="maybe")).status_code == 422
        found: dict[str, Any] = {}
        for value in ("off", "on", None):
            assert (await _patch(client, story, speculate=value)).status_code == 200
            read = await client.get(f"/stories/{story}", headers=READ)
            assert read.json()["settings"]["speculate"] == (value or "off")
            stub.reset()
            await _accepted(stub, engine, room)
            answer = await client.post(
                f"/stories/{story}/respond",
                json=body(room.cal, "What now?", render_character_ids=[room.bobby, room.jenni]),
                headers={**WRITE, KEY: f"k-{value}"},
            )
            assert answer.status_code == 200, answer.text
            found[str(value)] = (await turn_report(engine, story), answer.json())
        on_report, _ = found["on"]
        assert on_report["multi"][SPECULATION]["adopted"] == 1
        # Complement: off (written, and the default) runs no speculation and marks no call.
        for value in ("off", "None"):
            report, answer = found[value]
            assert SPECULATION not in report["multi"]
            assert SPECULATION not in report["budget"]["used_by_kind"]
            assert _speculative(answer, []) == []


# -- with progressive delivery (#1113) -----------------------------------------------------------

PROGRESSIVE = {"delivery": "progressive"}
STREAMED = {**PROGRESSIVE, "early_delivery": "stream"}
"""#1213 item 4: progressive with the first render streamed (the Interactive default)."""
EARLY = pytest.mark.parametrize("story", [PROGRESSIVE, STREAMED], ids=["off", "stream"])


def _section(prompt: str, title: str) -> str:
    """The body of the prompt's ``## title`` section."""
    _, _, rest = prompt.partition(f"## {title}\n")
    return rest.split("\n## ", 1)[0]


@EARLY
async def test_m12_1117_progressive_adopted(
    pg_url: str, monkeypatch: pytest.MonkeyPatch, story: dict[str, Any]
) -> None:
    """See the module docstring."""
    adopted = sample("epistrel_speculation_total", outcome="adopted")
    found, off_calls, on_calls = await _compare(pg_url, monkeypatch, _accepted, story)
    assert found["started"] == 1
    assert found["adopted"] == 1
    assert found["discarded"] == 0
    assert sample("epistrel_speculation_total", outcome="adopted") == adopted + 1
    off_jenni, on_jenni = _jenni_renders(off_calls), _jenni_renders(on_calls)
    assert len(off_jenni) == len(on_jenni) == 1
    assert [m.content for m in on_jenni[0].messages] == [m.content for m in off_jenni[0].messages]
    prompt = "\n".join(m.content for m in on_jenni[0].messages)
    # Bobby's committed stage: in the working memory as well as in ``## Just now``.
    assert ASKS in _section(prompt, "What you remember")
    assert ASKS in _section(prompt, "Just now")


@EARLY
async def test_m12_1117_progressive_repaired(
    pg_url: str, monkeypatch: pytest.MonkeyPatch, story: dict[str, Any]
) -> None:
    """See the module docstring."""
    found, off_calls, on_calls = await _compare(pg_url, monkeypatch, _contradicted, story)
    assert found["started"] == 1
    assert found["adopted"] == 0
    assert found["discarded"] == 1
    off_jenni, on_jenni = _jenni_renders(off_calls), _jenni_renders(on_calls)
    assert len(off_jenni) == 1
    assert len(on_jenni) == 2  # the discarded speculation, then the sequential render
    assert [m.content for m in on_jenni[1].messages] == [m.content for m in off_jenni[0].messages]
    assert REPAIRED in "\n".join(m.content for m in on_jenni[1].messages)


async def test_m12_1117_progressive_deadline(
    stub_settings: Settings,
    engine: AsyncEngine,
    drained_embedding_jobs: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """See the module docstring."""
    async with respond_client(stub_settings, engine) as (client, epistrel):
        stub = epistrel.models.stub
        room = await key_room(client, engine)
        patched = await _patch(client, room.story_id, speculate="on", **PROGRESSIVE)
        assert patched.status_code == 200, patched.text
        stub.reset()
        await _accepted(stub, engine, room)
        entered, cancelled = asyncio.Event(), asyncio.Event()
        complete = stub.complete

        async def held(purpose: str, messages: Any, params: Any, schema: Any = None) -> Any:
            if (
                purpose == "generation"
                and schema is not None
                and schema.__name__ == "CharacterRender"
                and any("## You are Jenni\n" in m.content for m in messages)
            ):
                entered.set()
                try:
                    await asyncio.Event().wait()  # until cancelled
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
            return await complete(purpose, messages, params, schema)

        monkeypatch.setattr(stub, "complete", held)
        committed = asyncio.Event()
        commit = Operation.commit

        async def after_stage(self: Operation, decide: Any = None) -> None:
            await commit(self, decide)
            if not committed.is_set() and any(e.get("stage") == "speaker" for e in self._stages):
                # Bobby's stage: Jenni's speculative render is in flight before the turn goes on.
                await asyncio.wait_for(entered.wait(), 30)
                committed.set()

        monkeypatch.setattr(Operation, "commit", after_stage)
        expired = TurnBudget.expired
        monkeypatch.setattr(TurnBudget, "expired", lambda self: committed.is_set() or expired(self))
        merged: list[tuple[bool, int, dict[str, int]]] = []
        merge_calls = speculation.merge_calls

        def merging(budget: TurnBudget, spec: Any, *, adopted: bool) -> None:
            merge_calls(budget, spec, adopted=adopted)
            made = [] if spec.log is None else [c for c in spec.log.calls if not c.probe]
            merged.append((adopted, len(made), dict(budget.used_by_kind)))

        monkeypatch.setattr(speculation, "merge_calls", merging)
        answer = await asyncio.wait_for(
            client.post(
                f"/stories/{room.story_id}/respond",
                json=body(room.cal, "What now?", render_character_ids=[room.bobby, room.jenni]),
                headers={**WRITE, KEY: "k-deadline"},
            ),
            60,
        )
        assert answer.status_code == 200, answer.text
        found = answer.json()
        assert found["incomplete"] == {"reason": "deadline", "delivered": [room.bobby]}
        assert cancelled.is_set()  # the in-flight speculation was cancelled
        assert len(merged) == 1
        adopted, made, by_kind = merged[0]
        assert adopted is False
        assert made >= 1
        assert by_kind.get(SPECULATION, 0) == made  # each call it made, counted as speculation
        # Jenni's only render was the cancelled speculative one (held before the stub answered
        # it); the sequential path never rendered her.
        assert ms.render_prompts(stub, "Jenni") == []
        assert ANSWERS not in [b["text"] for b in found["beats"]]


# -- a guard context or a read-set key the settled path reads otherwise (#1150) ------------------

GuardSkew = Callable[[GuardContext], GuardContext]


def _last_member(change: Callable[[Any], Any]) -> GuardSkew:
    """A guard context with ``change`` applied to its last cast member."""

    def skew(context: GuardContext) -> GuardContext:
        *rest, last = context.cast
        return replace(context, cast=(*rest, change(last)))

    return skew


ABSENT = _last_member(lambda m: replace(m, present=not m.present))
OLDER = _last_member(lambda m: replace(m, true_age=m.true_age + 1))
LATER = _last_member(lambda m: replace(m, elapsed_minutes=m.elapsed_minutes + 5))
"""Five minutes on the clock: no birthday, so the gate reads the same age."""


class _Skewed(list[Any]):
    """A speculation's draft guard contexts, each skewed as it is added."""

    def __init__(self, skew: GuardSkew) -> None:
        super().__init__()
        self.skew = skew

    def append(self, item: Any) -> None:
        super().append(self.skew(item) if isinstance(item, GuardContext) else item)


class _SkewedReadSet(StructuredReadSet):
    """A speculation's read set whose every key answers otherwise (consistently, so a repeated
    lookup within its attempt still dedupes)."""

    def record(self, key: QueryKey) -> QueryKey:
        return super().record(key.model_copy(update={"result_hash": f"x{key.result_hash}"}))


@contextmanager
def _skewed(
    monkeypatch: pytest.MonkeyPatch,
    *,
    context: GuardSkew | None = None,
    draft: GuardSkew | None = None,
    keys: bool = False,
) -> Iterator[list[speculation.Speculation]]:
    """Every speculation started reads its gate's guard context (``context``), its draft's
    (``draft``) or its read-set keys (``keys``) skewed; its prompt is untouched. Yields the
    speculations made."""
    made: list[speculation.Speculation] = []

    class Skewed(speculation.Speculation):
        def __setattr__(self, name: str, value: Any) -> None:
            if name == "context" and context is not None and isinstance(value, GuardContext):
                value = context(value)
            elif name == "guards" and draft is not None:
                value = _Skewed(draft)
            elif name == "read_set" and keys:
                value = _SkewedReadSet()
            super().__setattr__(name, value)
            if name == "primary_id":
                made.append(self)

    with monkeypatch.context() as patched:
        patched.setattr(speculation, "Speculation", Skewed)
        yield made


def _gated_differently(skew: GuardSkew) -> bool:
    """Whether ``skew`` changes what an output gate reads of a guard context."""
    member = CastMember(character_id="c", ordinal=1, true_age=40)
    context = GuardContext(policies=(), cast=(member,), threshold=18)
    return bool(speculation._gated(skew(context)) != speculation._gated(context))


@pytest.mark.parametrize(
    ("where", "skew", "adopted"),
    [
        ("context", ABSENT, False),
        ("context", OLDER, False),
        ("draft", ABSENT, False),
        ("draft", OLDER, False),
        ("context", LATER, True),
    ],
    ids=["context-presence", "context-age", "draft-presence", "draft-age", "clock-only"],
)
async def test_m12_1117_guard_changed(
    pg_url: str, monkeypatch: pytest.MonkeyPatch, where: str, skew: GuardSkew, adopted: bool
) -> None:
    """See the module docstring."""
    assert _gated_differently(skew) is not adopted
    outcome = "adopted" if adopted else "discarded"
    before = sample("epistrel_speculation_total", outcome=outcome)
    gate, draft = (skew, None) if where == "context" else (None, skew)
    with _skewed(monkeypatch, context=gate, draft=draft) as made:
        found, off_calls, on_calls = await _compare(pg_url, monkeypatch, _accepted)
    assert len(made) == 1
    spec = made[0]
    assert spec.granted
    skewed = spec.context if where == "context" else spec.guards[0]
    assert isinstance(skewed, GuardContext)
    assert found["started"] == 1
    assert found["adopted"] == int(adopted)
    assert found["discarded"] == int(not adopted)
    assert sample("epistrel_speculation_total", outcome=outcome) == before + 1
    # The speculative prompt was the sequential path's: only the guard context refused it.
    off_jenni, on_jenni = _jenni_renders(off_calls), _jenni_renders(on_calls)
    assert len(off_jenni) == 1
    assert len(on_jenni) == (1 if adopted else 2)
    for call in on_jenni:
        assert [m.content for m in call.messages] == [m.content for m in off_jenni[0].messages]


async def test_m12_1117_read_set_changed(pg_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """See the module docstring."""
    discarded = sample("epistrel_speculation_total", outcome="discarded")
    with _skewed(monkeypatch, keys=True) as made:
        found, off_calls, on_calls = await _compare(pg_url, monkeypatch, _accepted)
    assert len(made) == 1
    keys = made[0].read_set.keys
    assert keys  # its context read keyed lookups, each answering otherwise
    assert all(k.result_hash.startswith("x") for k in keys.values())
    assert found["started"] == 1
    assert found["adopted"] == 0
    assert found["discarded"] == 1
    assert sample("epistrel_speculation_total", outcome="discarded") == discarded + 1
    off_jenni, on_jenni = _jenni_renders(off_calls), _jenni_renders(on_calls)
    assert len(off_jenni) == 1
    assert len(on_jenni) == 2  # the discarded speculation, then the sequential render
    for call in on_jenni:
        assert [m.content for m in call.messages] == [m.content for m in off_jenni[0].messages]
