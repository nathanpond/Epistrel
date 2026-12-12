"""#1122: an over-long ephemeral steer is refused when it is queued, and steers that fit one at a
time but not together are cut at the next turn, never a 500. Played on the stub adapter.

- ``test_a_steer_that_can_never_fit_is_refused``: on a structured story, a steer one character
  over ``directives.steer_limit()`` is 422 ``steer_too_long`` naming the limit, with nothing
  queued (#1223: no ``directives`` row for the story, ``queued_steers`` empty, and the next
  turn's renders never carry it). Complement: a steer of exactly the limit is queued (200),
  and the next turn's renders carry it whole.
- ``test_steers_that_do_not_fit_together_are_cut``: two steers, each within the limit, whose
  joined text passes what the narrator's steering line can hold: the turn answers 200 with the
  ``steers_cut`` degradation; the older steer reaches the render whole and both are consumed.
  Complement: one steer alone takes no degradation.
- ``test_a_lite_story_takes_a_long_steer``: a Lite story's nudges go into the prompt's author
  notes, which have no such line, so a steer longer than the structured limit is queued and the
  next turn answers 200 carrying it whole.
"""

from __future__ import annotations

from typing import Any

import httpx2 as httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from epistrel.config import Settings
from epistrel.orchestrator import directives
from epistrel.orchestrator.structured.pipeline import STEERS_CUT
from tests.auth_support import auth_settings
from tests.event_support import scalar
from tests.respond_support import FIRST, PLAYER, body, new_story, respond, respond_client
from tests.story_support import WRITE
from tests.structured_turn_support import structured_story

pytestmark = pytest.mark.integration

OMNISCIENT = {"viewpoint": "omniscient"}


@pytest.fixture
def stub_settings(pg_url: str) -> Settings:
    return auth_settings(pg_url, model_adapter="stub")


def _words(n: int, word: str) -> str:
    """A text of exactly ``n`` characters of ``word``s separated by spaces."""
    text = " ".join([word] * (n // (len(word) + 1) + 2))
    return text[:n].rstrip() + "x" * (n - len(text[:n].rstrip()))


async def _steer(client: httpx.AsyncClient, story: str, text: str) -> httpx.Response:
    return await client.post(
        f"/stories/{story}/directives",
        params=OMNISCIENT,
        json={"text": text, "kind": "ephemeral"},
        headers=WRITE,
    )


def _sent(stub: Any) -> str:
    return "\n".join(m.content for c in stub.calls for m in c.messages)


async def test_a_steer_that_can_never_fit_is_refused(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    limit = directives.steer_limit()
    async with respond_client(stub_settings, engine) as (client, lib):
        story, ids = await structured_story(client, "Wren", "Ada")
        over = await _steer(client, story, _words(limit + 1, "rain"))
        assert over.status_code == 422, over.text
        error = over.json()["error"]
        assert error["code"] == "steer_too_long"
        assert error["details"] == {"field": "body.text", "length": limit + 1, "limit": limit}
        assert str(limit) in error["message"]
        # #1223: nothing was queued, asserted directly (not only through the next turn).
        count = "SELECT count(*) FROM directives WHERE story_id = :s"
        assert await scalar(engine, count, s=story) == 0
        async with engine.connect() as conn:
            assert await directives.queued_steers(conn, story) == []

        exact = _words(limit, "storm")
        assert len(exact) == limit
        queued = await _steer(client, story, exact)
        assert queued.status_code == 200, queued.text
        assert queued.json()["disposition"] == "steer_queued"
        stub = lib.models.stub
        stub.reset()
        turn = await respond(client, story, body(ids["Wren"], "Hello."))
        assert turn.status_code == 200, turn.text
        assert STEERS_CUT not in turn.json()["degradation"]
        assert exact in _sent(stub)
        assert "rain rain" not in _sent(stub)


async def test_steers_that_do_not_fit_together_are_cut(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    limit = directives.steer_limit()
    # Three steers, each well within the limit, joined past what any render's line holds
    # (2,000 characters less the direction prefix) while staying inside the queued-steer
    # token budget (500 tokens at four characters a token, #696).
    size = 666
    assert 3 * (size // 4) <= 500
    assert 3 * size + 2 > directives.steer_room([])
    assert size < limit
    steers = [_words(size, word) for word in ("calm", "loud", "dark")]
    async with respond_client(stub_settings, engine) as (client, lib):
        story, ids = await structured_story(client, "Wren", "Ada")
        for text in steers:
            assert (await _steer(client, story, text)).status_code == 200
        stub = lib.models.stub
        stub.reset()
        turn = await respond(client, story, body(ids["Wren"], "Hello."))
        assert turn.status_code == 200, turn.text
        assert STEERS_CUT in turn.json()["degradation"]
        sent = _sent(stub)
        assert steers[0] in sent  # the oldest is kept whole
        assert steers[-1] not in sent  # the newest dropped

        # All were consumed: the next turn carries none and takes no cut.
        stub.reset()
        again = await respond(client, story, body(ids["Wren"], "Again."))
        assert again.status_code == 200, again.text
        assert STEERS_CUT not in again.json()["degradation"]
        assert steers[0][:40] not in _sent(stub)

        # Complement: one steer alone is not cut.
        assert (await _steer(client, story, steers[-1])).status_code == 200
        stub.reset()
        alone = await respond(client, story, body(ids["Wren"], "Once more."))
        assert alone.status_code == 200, alone.text
        assert STEERS_CUT not in alone.json()["degradation"]
        assert steers[-1] in _sent(stub)


async def test_a_lite_story_takes_a_long_steer(
    stub_settings: Settings, engine: AsyncEngine, drained_embedding_jobs: None
) -> None:
    # Past the structured limit, inside the queued-steer token budget (500 tokens, #696).
    long = _words(directives.steer_limit() + 400, "mist")
    async with respond_client(stub_settings, engine) as (client, lib):
        story, ids = await new_story(client, PLAYER, FIRST)
        queued = await _steer(client, story, long)
        assert queued.status_code == 200, queued.text
        stub = lib.models.stub
        stub.reset()
        turn = await respond(client, story, body(ids[PLAYER], "Hello."))
        assert turn.status_code == 200, turn.text
        assert long in _sent(stub)
