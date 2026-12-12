"""#1104 (ADR-225): a turn that runs out of its deadline answers 504 ``turn_deadline_exceeded``,
apart from a provider outage (503 ``model_unavailable``), played through ``respond`` and a
consumer purpose call on the stub adapter.

- ``test_a_turn_past_its_deadline_is_504``: every stub call takes 1 s and the turn's deadline is
  0.5 s, so the first generation is cut and nothing may be released: 504
  ``turn_deadline_exceeded`` whose ``details`` carry ``elapsed_ms``, ``model_calls`` (the cut
  call, ``timeout``), ``deadline_s`` and the ``stage`` that was running (``render``). Nothing is
  written. Complement: with no latency the same turn answers 200.

On a loaded host the work before the render can outlast the deadline itself, so the deadline
passes before the call is dispatched: the turn is the same 504, with no call in ``model_calls``
(``_cut_call``: the cut call is required only once the stub was entered).
- ``test_a_provider_failure_stays_503``: a stub that raises a connection error under the same
  deadline is 503 ``model_unavailable`` (``reason: connection``), never the 504.
- ``test_a_structured_turn_past_its_deadline_is_504``: the same on a structured story; the
  ``stage`` names the render.
- ``test_a_purpose_call_past_its_deadline_is_504``: a consumer purpose call whose model is slower
  than its ``deadline_ms`` is 504 with the same details; one whose model fails is 503.
"""

from __future__ import annotations

from typing import Any

import httpx2 as httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from tests.auth_support import auth_settings
from tests.integration.test_i_29_m9 import CALL, OPERATOR, answer, purpose_body, unique
from tests.respond_support import FIRST, PLAYER, body, new_story, respond, respond_client
from tests.story_support import WRITE, override
from tests.structured_turn_support import structured_story

pytestmark = pytest.mark.integration


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def _deadline_error(response: httpx.Response, deadline_s: float) -> dict[str, Any]:
    assert response.status_code == 504, response.text
    error = response.json()["error"]
    assert error["code"] == "turn_deadline_exceeded"
    details: dict[str, Any] = error["details"]
    assert details["reason"] == "deadline"
    assert details["deadline_s"] == deadline_s
    assert details["elapsed_ms"] >= deadline_s * 1000 * 0.8
    assert isinstance(details["model_calls"], list)
    return details


def _cut_call(details: dict[str, Any], stub: Any, purpose: str) -> list[tuple[str, str]]:
    """``details["model_calls"]`` as ``(purpose, outcome)``, checked against what the stub saw:
    once the stub was entered for ``purpose``, the last call is the one the deadline cut
    (``timeout``); if the deadline passed before that call was dispatched (#1203: a loaded
    host), no call of ``purpose`` answered."""
    calls = [(c["purpose"], c["outcome"]) for c in details["model_calls"]]
    if any(c.purpose == purpose for c in stub.calls):
        assert calls, details
        assert calls[-1][1] == "timeout", calls
    else:
        assert all(outcome == "timeout" for p, outcome in calls if p == purpose), calls
    return calls


async def _revision(client: httpx.AsyncClient, story: str) -> int:
    found = await client.get(f"/stories/{story}", headers=WRITE)
    assert found.status_code == 200, found.text
    return int(found.json()["timeline_revision"])


async def test_a_turn_past_its_deadline_is_504(
    stub_settings: Settings, engine: AsyncEngine
) -> None:
    async with respond_client(stub_settings, engine) as (client, lib):
        stub = lib.models.stub
        story, ids = await new_story(client, PLAYER, FIRST)
        actor = ids[PLAYER]
        before = await _revision(client, story)
        stub.latency_s = 1.0
        late = await respond(client, story, body(actor, "Hello?", budget={"deadline_s": 0.5}))
        details = _deadline_error(late, 0.5)
        assert details["stage"] == "render"
        cut = _cut_call(details, stub, "generation")
        # The cut generation, or (the deadline passed before it was dispatched) no call at all.
        assert cut in ([("generation", "timeout")], []), cut
        assert await _revision(client, story) == before  # nothing was written

        # Complement: the same turn with a model inside the deadline answers.
        stub.latency_s = 0.0
        stub.reset()
        answered = await respond(client, story, body(actor, "Hello?", budget={"deadline_s": 5}))
        assert answered.status_code == 200, answered.text


async def test_a_provider_failure_stays_503(stub_settings: Settings, engine: AsyncEngine) -> None:
    async with respond_client(stub_settings, engine) as (client, lib):
        stub = lib.models.stub
        story, ids = await new_story(client, PLAYER, FIRST)
        stub.fault("generation", "connection")
        failed = await respond(client, story, body(ids[PLAYER], "Hello?", budget={"deadline_s": 5}))
        assert failed.status_code == 503, failed.text
        error = failed.json()["error"]
        assert error["code"] == "model_unavailable"
        assert error["details"]["reason"] == "connection"
        assert "deadline_s" not in error["details"]


async def test_a_structured_turn_past_its_deadline_is_504(
    stub_settings: Settings, engine: AsyncEngine
) -> None:
    async with respond_client(stub_settings, engine) as (client, lib):
        stub = lib.models.stub
        story, ids = await structured_story(client, "Wren", "Ada")
        # The story's own deadline (a request's below the safety estimate is refused 422).
        await override(client, story, {"budgets": {"deadline_ms": 1000}})
        stub.fault("generation", "hang")
        late = await respond(client, story, body(ids["Wren"], "Hello?"))
        details = _deadline_error(late, 1)
        assert details["stage"] in {"render", "narrator"}
        _cut_call(details, stub, "generation")


async def test_a_purpose_call_past_its_deadline_is_504(
    stub_settings: Settings, engine: AsyncEngine
) -> None:

    async with respond_client(stub_settings, engine) as (client, lib):
        stub = lib.models.stub
        name = unique("deadline")
        registered = await client.post("/admin/purposes", json=purpose_body(name), headers=OPERATOR)
        assert registered.status_code == 201, registered.text

        stub.fault(name, "hang")
        late = await client.post(
            f"/purposes/{name}/calls", json={**CALL, "deadline_ms": 300}, headers=WRITE
        )
        details = _deadline_error(late, 0.3)
        assert details["stage"] == name  # the purpose's own call
        assert details["purpose"] == name
        assert _cut_call(details, stub, name) in ([(name, "timeout")], [])

        # Complement: a model that fails is the provider's 503, whatever the deadline.
        stub.reset()
        stub.fault(name, "http_500")
        failed = await client.post(f"/purposes/{name}/calls", json=CALL, headers=WRITE)
        assert failed.status_code == 503, failed.text
        assert failed.json()["error"]["code"] == "model_unavailable"

        stub.reset()
        stub.script(name, [answer()])
        assert (await client.post(f"/purposes/{name}/calls", json=CALL, headers=WRITE)).is_success

        # Archived, so the purpose does not outlive the test in listings other tests read
        # (the I-29 tests' cleanup).
        archived = await client.post(f"/admin/purposes/{name}/archive", headers=OPERATOR)
        assert archived.status_code == 200, archived.text
