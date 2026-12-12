"""#1172 (part of #1158; NFR-PERF-9, FR-MODEL-6): the streamed render reply's parser and
``beat_errors``.

``structured.beat_stream.BeatStream`` is fed a render reply in chunks and yields each element
of the top-level ``beats`` array as soon as its object closes; ``finish`` gives the whole reply.

- ``test_m12_1172_any_chunking`` (property): a synthetic reply, split at random points (inside
  escapes, ``\\uXXXX`` surrogate pairs and keys included) and one character at a time, yields
  ``json.loads(reply)["beats"]`` in order, each beat once the text holding its closing brace
  is fed and not before; ``finish`` equals ``json.loads(reply)``.
- ``test_m12_1172_every_split_point``: a fixed reply dense with escapes, split in two at every
  offset, and fed one character at a time.
- ``test_m12_1172_not_streamed`` (complement): ``beats`` not first, a fenced reply, prose
  first, ``beats`` not an array, an element that is not an object, an empty object: nothing
  is yielded at any chunking and ``fallback`` is set, so the caller takes the whole reply.
- ``test_m12_1172_truncated`` (complement): every prefix of a reply yields exactly the beats
  it holds whole, never raises, and ``finish`` is ``None``; a malformed element stops the
  stream with the beats before it standing.
- ``test_m12_1172_never_raises`` (property): arbitrary text, chunked anyhow, never raises.
- ``test_m12_1172_whole_validation_unchanged``: ``RenderedBeats._structure`` with its per-beat
  rules in ``beat_errors`` gives each synthetic reply of ``tests.beat_errors_support`` the
  failure recorded before the refactor, byte for byte (problem, public form, error codes).
- ``test_m12_1172_streamed_beat_errors``: a beat streamed and validated alone
  (``beat_type``, ``beat_errors``) fails with the error the whole reply's validation reports
  for it, and a valid one has none.

Synthetic sentences only (invariant 3).
"""

from __future__ import annotations

import itertools
import json
import random
from collections.abc import Sequence
from typing import Any

import pytest
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from epistrel.orchestrator.models.structured import unfence
from epistrel.orchestrator.structured.beat_stream import BeatStream
from epistrel.orchestrator.structured.render import beat_errors
from tests import beat_errors_support as support

TRICKY = '"\\/{}[],: \n\t\r\x00\x01\x1fé€😀𝄞\u2028'
"""Characters that test a tokenizer: quotes, backslashes, brackets, separators, control
characters (escaped by ``json.dumps``), and non-BMP characters (a surrogate pair under
``ensure_ascii``)."""

_text = st.text(alphabet=st.sampled_from(TRICKY) | st.characters(codec="utf-8"), max_size=40)
_leaf = st.none() | st.booleans() | st.integers(-(10**6), 10**6) | _text
_nested = st.recursive(
    _leaf,
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(_text, inner, max_size=3),
    max_leaves=8,
)
_beat = st.fixed_dictionaries(
    {"kind": st.sampled_from(["say", "do", "think", "latent", "narration"]), "text": _text},
    optional={
        "intent": st.sampled_from(["sincere", "joking"]),
        "visibility": st.fixed_dictionaries(
            {"scope": st.just("characters"), "characters": st.lists(_text, max_size=3)}
        ),
        "effects": st.lists(st.dictionaries(_text, _nested, max_size=3), max_size=2),
        "extra": _nested,
    },
)
_rest = st.dictionaries(
    st.sampled_from(["introduces", "steps", "reactions", "characters"]), _nested, max_size=3
)
_ws = st.text(alphabet=" \t\n\r", max_size=3)


def _reply(
    beats: Sequence[dict[str, Any]],
    rest: dict[str, Any],
    gaps: Sequence[str],
    *,
    ascii_only: bool,
    indent: int | None,
) -> tuple[str, list[int]]:
    """``{"beats": [...], **rest}`` as JSON with ``gaps`` as the whitespace between its
    tokens, and the offset just past each beat's closing brace."""
    gap = iter([*gaps, *[""] * (2 * len(beats) + 6)])
    parts = ["{", next(gap), '"beats"', next(gap), ":", next(gap), "[", next(gap)]
    ends: list[int] = []
    for n, beat in enumerate(beats):
        if n:
            parts += [",", next(gap)]
        parts.append(json.dumps(beat, ensure_ascii=ascii_only, indent=indent))
        ends.append(len("".join(parts)))
        parts.append(next(gap))
    parts.append("]")
    for key, value in rest.items():
        parts += [",", json.dumps(key), ":", json.dumps(value, ensure_ascii=ascii_only)]
    parts.append("}")
    return "".join(parts), ends


def _feed(text: str, cuts: Sequence[int]) -> tuple[BeatStream, list[list[dict[str, Any]]]]:
    stream = BeatStream()
    return stream, [stream.feed(text[a:b]) for a, b in _spans(text, cuts)]


def _spans(text: str, cuts: Sequence[int]) -> list[tuple[int, int]]:
    return list(itertools.pairwise([0, *sorted(set(cuts)), len(text)]))


def _check_stream(text: str, ends: Sequence[int], cuts: Sequence[int]) -> None:
    whole = json.loads(text)
    stream, batches = _feed(text, cuts)
    assert [b for batch in batches for b in batch] == whole["beats"]
    assert stream.beats == whole["beats"]
    assert not stream.fallback
    assert stream.closed
    assert stream.finish() == whole
    # Each beat is handed back by the chunk holding its closing brace, not before or after.
    expected = [sum(1 for e in ends if a < e <= b) for a, b in _spans(text, cuts)]
    assert [len(batch) for batch in batches] == expected


@settings(max_examples=300, suppress_health_check=[HealthCheck.too_slow])
@given(
    beats=st.lists(_beat, min_size=0, max_size=6),
    rest=_rest,
    gaps=st.lists(_ws, max_size=20),
    ascii_only=st.booleans(),
    indent=st.sampled_from([None, 0, 2]),
    data=st.data(),
)
def test_m12_1172_any_chunking(
    beats: list[dict[str, Any]],
    rest: dict[str, Any],
    gaps: list[str],
    ascii_only: bool,
    indent: int | None,
    data: st.DataObject,
) -> None:
    """NFR-PERF-9, FR-MODEL-6: see the module docstring."""
    text, ends = _reply(beats, rest, gaps, ascii_only=ascii_only, indent=indent)
    cuts = data.draw(st.lists(st.integers(0, len(text)), max_size=30))
    _check_stream(text, ends, cuts)
    _check_stream(text, ends, range(1, len(text)))  # one character at a time


DENSE: list[dict[str, Any]] = [
    {"kind": "say", "text": 'She said "no\\" twice} ]{ and left \\', "intent": "sincere"},
    {"kind": "think", "text": "😀 é 𝄞 \u2028 tab\there", "cites": ["e-1", "{[\"'"]},
    {
        "kind": "latent",
        "text": "\x00\x1f control",
        "visibility": {"scope": "characters", "characters": ["c-a", "c-b"]},
        "effects": [{"kind": "change", "state": "gold", "delta": -2, "reason": "\\u0041"}],
    },
]


@pytest.mark.parametrize("ascii_only", [True, False])
def test_m12_1172_every_split_point(ascii_only: bool) -> None:
    """NFR-PERF-9, FR-MODEL-6: see the module docstring."""
    text, ends = _reply(
        DENSE, {"introduces": [{"name": "Ann\\"}]}, [" ", "\n"], ascii_only=ascii_only, indent=None
    )
    assert ("\\ud83d\\ude00" in text) is ascii_only  # a surrogate pair, split at every offset
    for cut in range(len(text) + 1):
        _check_stream(text, ends, [cut])
    _check_stream(text, ends, range(1, len(text)))
    rng = random.Random(1172)  # noqa: S311 - reproducible split points
    for _ in range(200):
        _check_stream(text, ends, rng.sample(range(len(text)), rng.randint(1, 40)))


BEAT = {"kind": "say", "text": "The kettle is on."}
NOT_STREAMED = {
    "beats_not_first": json.dumps({"introduces": [], "beats": [BEAT]}),
    "beats_not_first_spaced": '{ "steps" : [ ] , "beats" : [ {"kind": "do", "text": "x"} ] }',
    "fenced": "```json\n" + json.dumps({"beats": [BEAT, BEAT]}) + "\n```",
    "fenced_bare": "```\n" + json.dumps({"beats": [BEAT]}) + "\n```",
    "prose_first": "Here is the render: " + json.dumps({"beats": [BEAT]}),
    "bom_first": "﻿" + json.dumps({"beats": [BEAT]}),
    "beats_not_array": json.dumps({"beats": BEAT}),
    "element_not_object": json.dumps({"beats": ["The kettle is on.", BEAT]}),
    "nested_array_element": json.dumps({"beats": [[BEAT]]}),
    "empty_object": "{}",
    "array_reply": json.dumps([{"beats": [BEAT]}]),
    "beats_prefix_key": json.dumps({"beatsx": [BEAT], "beats": [BEAT]}),
    "key_escaped_quote": json.dumps({'beats"': [BEAT], "beats": [BEAT]}),
    "key_escaped_backslash": json.dumps({"beats\\": [BEAT]}),
}
"""Replies the parser must not stream: the caller takes the whole-reply path."""


@pytest.mark.parametrize("name", list(NOT_STREAMED))
def test_m12_1172_not_streamed(name: str) -> None:
    """NFR-PERF-9, FR-MODEL-6: see the module docstring."""
    text = NOT_STREAMED[name]
    rng = random.Random(name)  # noqa: S311 - reproducible split points
    chunkings = [[], list(range(1, len(text)))] + [
        rng.sample(range(len(text)), rng.randint(1, len(text) - 1)) for _ in range(30)
    ]
    for cuts in chunkings:
        stream, batches = _feed(text, cuts)
        assert batches == [[]] * len(batches)
        assert stream.beats == []
        assert stream.fallback
        assert not stream.closed
    whole = BeatStream()
    whole.feed(text)
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    assert whole.finish() == (parsed if isinstance(parsed, dict) else None)
    if name.startswith("fenced"):
        # The whole-reply path unfences it (``structured.parse``).
        assert json.loads(unfence(text))["beats"]


def test_m12_1172_streamed_shapes() -> None:
    """NFR-PERF-9, FR-MODEL-6: whitespace before the object, an empty ``beats``, an escaped
    first key, and properties after ``beats`` all stream; a trailing comma stops the stream
    with the beats before it standing."""
    for text, beats in [
        ('\n \t{"beats":[]}', []),
        ('{"\\u0062eats": [{"kind": "do", "text": "x"}]}', [{"kind": "do", "text": "x"}]),
        (json.dumps({"beats": [BEAT], "steps": [{"index": 1}]}), [BEAT]),
    ]:
        stream = BeatStream()
        assert stream.feed(text) == beats
        assert stream.closed
        assert not stream.fallback
        assert stream.finish() == json.loads(text)
    stream = BeatStream()
    assert stream.feed('{"beats": [' + json.dumps(BEAT) + ", ]}") == [BEAT]
    assert stream.fallback
    assert stream.finish() is None


def test_m12_1172_truncated() -> None:
    """NFR-PERF-9, FR-MODEL-6: see the module docstring."""
    text, ends = _reply(DENSE, {"steps": []}, [" "], ascii_only=True, indent=2)
    for cut in range(len(text)):
        stream = BeatStream()
        got = stream.feed(text[:cut])
        assert got == DENSE[: sum(1 for e in ends if e <= cut)]
        assert stream.finish() is None
        assert not stream.fallback  # a prefix is not malformed: more may come
        assert stream.feed(text[cut:]) == DENSE[len(got) :]  # the rest finishes it
        assert stream.finish() == json.loads(text)
    # A malformed element stops the stream: the beats before it stand, nothing after.
    broken = (
        '{"beats": [' + json.dumps(BEAT) + ', {"kind": "say", "text": tru}, ' + json.dumps(BEAT)
    )
    stream = BeatStream()
    assert stream.feed(broken + "]}") == [BEAT]
    assert stream.fallback
    assert stream.feed(json.dumps(BEAT)) == []
    assert stream.finish() is None
    # Nesting too deep for ``json.loads`` is a fallback, not a ``RecursionError``.
    deep = 10**6
    stream = BeatStream()
    abyss = '{"beats": [' + json.dumps(BEAT) + ', {"a": ' + "[" * deep + "]" * deep + "}]}"
    assert stream.feed(abyss) == [BEAT]
    assert stream.fallback
    assert stream.finish() is None


@settings(max_examples=300)
@given(
    text=st.text(alphabet=st.sampled_from('{}[]":,\\ btaeskuX01') | st.characters(), max_size=80),
    data=st.data(),
)
@example(text='{"beats":[{"a":"\\', data=None)
@example(text='{"beats":[{"a":"\\u12', data=None)
@example(text='{"beats":[{}', data=None)
def test_m12_1172_never_raises(text: str, data: st.DataObject | None) -> None:
    """NFR-PERF-9, FR-MODEL-6: see the module docstring."""
    cuts = [] if data is None else data.draw(st.lists(st.integers(0, len(text)), max_size=10))
    stream, batches = _feed(text, cuts)
    assert all(isinstance(beat, dict) for batch in batches for beat in batch)
    whole = stream.finish()
    assert whole is None or isinstance(whole, dict)


def test_m12_1172_whole_validation_unchanged() -> None:
    """NFR-PERF-9, FR-MODEL-6: see the module docstring."""
    recorded = support.recorded()
    assert set(recorded) == set(support.CASES)
    for name in support.CASES:
        assert support.outcome(name) == recorded[name], name


def _reported(error: ValueError) -> str:
    """How the whole reply's validation reports ``error`` raised in ``_structure``."""
    prefix = "Value error, " if type(error) is ValueError else ""
    return f"the object: {prefix}{error}"


@pytest.mark.parametrize("name", list(support.CASES))
def test_m12_1172_streamed_beat_errors(name: str) -> None:
    """NFR-PERF-9, FR-MODEL-6: see the module docstring."""
    make, beats = support.CASES[name]
    schema = make()
    stream = BeatStream()
    reply = json.dumps({"beats": beats})
    streamed = [b for cut in range(0, len(reply), 7) for b in stream.feed(reply[cut : cut + 7])]
    assert streamed == beats
    first: ValueError | None = None
    for n, raw in enumerate(streamed):
        beat = schema.beat_type.model_validate_json(json.dumps(raw), strict=True)
        errors = beat_errors(beat, n, schema)
        assert len(errors) <= 1
        if errors and first is None:
            first = errors[0]
    recorded = support.recorded()[name]
    if first is None:
        # A valid beat has no error; the whole reply's failure, if any, is a whole-render rule.
        assert recorded["valid"] or "beats." not in recorded["problem"].split(":")[1], recorded
    else:
        assert not recorded["valid"]
        assert recorded["problem"] == _reported(first)
        error_type = getattr(first, "type", "value_error")
        assert recorded["codes"] == [error_type]
