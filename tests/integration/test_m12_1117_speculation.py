"""#1117 (ADR-240; FR-MULTI-11, NFR-PERF-7, NFR-DETERM-1): next-speaker speculation.

Under ``speculate = on`` a sequential turn starts the next primary's render while the one
before it is checked, and keeps it only when its prompt, rebuilt once that primary settles, is
byte-identical. Each replay runs on a fresh database under the stub, once with the setting off
and once forced on (``_forced``), and the determinism comparator compares the two, the
speculation's own traces aside (``unspeculated``: ``turn_report.multi.speculation``, the calls
marked ``stage: speculation`` and their count in ``budget``):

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
- ``test_m12_1117_settings``: ``speculate`` reads, writes and resets through ``PATCH
  /settings``; an unknown value is 422.
"""

from __future__ import annotations

import secrets
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.core.db import make_engine
from epistrel.orchestrator.models.metrics import sample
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


async def _replay(
    pg_url: str, monkeypatch: pytest.MonkeyPatch, *, on: bool, script: Script, **room: Any
) -> tuple[list[Any], Any, dict[str, Any], list[Any]]:
    """One two-primary turn (Bobby, then Jenni) on a fresh database: its normalised answer,
    the database state, its turn report and the stub's calls."""
    with migrated_database(pg_url, f"epistrel_spec_{secrets.token_hex(4)}") as url:
        settings = auth_settings(url, model_adapter="stub")
        db = make_engine(settings)
        try:
            async with respond_client(settings, db) as (client, epistrel):
                stub = epistrel.models.stub
                normalize = Normalizer()
                found = await key_room(client, db, **room)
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
    pg_url: str, monkeypatch: pytest.MonkeyPatch, script: Script, **room: Any
) -> tuple[dict[str, Any], list[Any], list[Any]]:
    """``off`` against forced ``on``: identical, the speculation aside. Answers the ``on``
    turn's ``multi.speculation`` and both runs' calls."""
    off_answers, off_state, off_report, off_calls = await _replay(
        pg_url, monkeypatch, on=False, script=script, **room
    )
    on_answers, on_state, on_report, on_calls = await _replay(
        pg_url, monkeypatch, on=True, script=script, **room
    )
    assert SPECULATION not in off_report["multi"]
    assert differences(unspeculated(off_answers), unspeculated(on_answers)) == []
    wasted = _speculative(on_answers, [])
    assert differences(masked(off_state), masked(unspeculated(on_state, wasted))) == []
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


async def _patch(client: Any, story: str, **values: Any) -> Any:
    return await client.patch(f"/stories/{story}/settings", json=values, headers=WRITE)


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
