"""An incremental parser for a streamed render reply (#1172, part of #1158; NFR-PERF-9).

A render's reply (``render.RenderedBeats``) is one JSON object whose first property is
``beats``: constrained decoding writes it in schema order, so each element of ``beats`` is
complete as soon as its object closes, long before the reply ends. ``BeatStream`` is fed the
reply's text in chunks of any size and hands back each element of the top-level ``beats``
array, parsed, the moment its closing brace arrives. ``finish`` gives the whole reply, equal to
``json.loads`` of the full text.

It is a small in-house tokenizer (no dependency, invariant 2) that tracks only what it must to
find an element's end: whether it is inside a string, whether the next character is escaped,
and the nesting depth. The text of a finished element is decoded by ``json.loads``, so a beat's
value is exactly what the whole reply's ``json.loads`` gives for it (``\\uXXXX`` escapes and
surrogate pairs included). The escape rule is the one JSON needs: a backslash in a string
escapes the next character. A ``\\uXXXX`` escape's four hex digits can never be a quote or a
backslash, so they need no state of their own, and a surrogate pair is two such escapes. The
state carries over between chunks, so a chunk may end anywhere: inside an escape, between a
surrogate pair's halves, or inside a key.

**What it streams.** Only a bare JSON object (optional JSON whitespace first) whose first
property is ``beats`` and whose value is an array of objects. Anything else is ``fallback``:
a reply in a code fence or after prose (parse-validate-retry's answers), ``beats`` not first,
``beats`` not an array, an element that is not an object, or an element that is not valid
JSON. A fallback reply yields nothing more, and the caller uses the whole-reply path
(``structured.parse``, which also unfences). The beats yielded before a fallback stand: each
was a complete, valid object when it was handed back.

**Never raises.** Feeding a partial, truncated or malformed reply never raises: ``feed``
returns the beats completed so far, and ``finish`` returns ``None`` when the text is not a
whole JSON object (``json.loads`` would raise, or give something else). Nesting too deep for
``json.loads`` (its ``RecursionError``) is not JSON here either: an element that deep is a
fallback.

Not handled here: a ``\\u0000`` escape decodes to NUL in a yielded beat as it does in
``json.loads`` (``structured.parse`` strips it from the whole reply; the caller does the same
for a streamed beat), and a repeated top-level ``beats`` key, which ``json.loads`` resolves to
the last one (constrained decoding never writes one; the whole-reply validation sees it).

Pure and synchronous: no I/O, no logging (invariant 3: a beat's text is story content).
"""

from __future__ import annotations

import json
from typing import Any, Final, Literal

type StreamState = Literal[
    "start", "first", "key", "colon", "value", "open", "more", "element", "next", "closed"
]
"""Where the parser is: before the object (``start``), before its first key (``first``), in
that key (``key``), before the colon (``colon``), before the value (``value``), just inside
``beats`` (``open``: an element or ``]`` next), after a comma (``more``: an element next),
inside an element (``element``), after one (``next``: a comma or ``]`` next), or past the
array's end (``closed``)."""

BEATS: Final = "beats"
_WHITESPACE: Final = frozenset(" \t\n\r")
"""JSON's whitespace (RFC 8259): nothing else may stand between tokens."""
_OPEN: Final = frozenset("{[")
_CLOSE: Final = frozenset("}]")


class BeatStream:
    """The incremental parser: ``feed`` each chunk, then ``finish`` (module docstring)."""

    __slots__ = (
        "_depth",
        "_escaped",
        "_fallback",
        "_in_string",
        "_key_start",
        "_pos",
        "_start",
        "_state",
        "_text",
        "beats",
    )

    def __init__(self) -> None:
        self._text = ""
        self._pos = 0
        """How much of ``_text`` has been scanned."""
        self._state: StreamState = "start"
        self._fallback = False
        self._in_string = False
        self._escaped = False
        self._depth = 0
        """The element's nesting depth: its own brace is 1."""
        self._start = 0
        """Where the current element starts in ``_text``."""
        self._key_start = 0
        """Where the first key's opening quote is in ``_text``."""
        self.beats: list[dict[str, Any]] = []
        """Every beat yielded so far, in order."""

    @property
    def state(self) -> StreamState:
        return self._state

    @property
    def fallback(self) -> bool:
        """Whether the reply is not one this parser streams: no more beats come, and the caller
        uses the whole-reply path. The beats already yielded stand."""
        return self._fallback

    @property
    def closed(self) -> bool:
        """Whether ``beats`` has closed: every beat of the reply has been yielded."""
        return self._state == "closed"

    @property
    def text(self) -> str:
        """The text fed so far."""
        return self._text

    def feed(self, chunk: str) -> list[dict[str, Any]]:
        """Add ``chunk``; return the beats it completed, in order (none once ``fallback``)."""
        self._text += chunk
        text = self._text
        end = len(text)
        found: list[dict[str, Any]] = []
        pos = self._pos
        while pos < end and not self._fallback and self._state != "closed":
            if self._state == "element":
                pos = self._scan_element(text, pos, end, found)
            else:
                self._step(text, pos)
                pos += 1
        # Once streaming is over (fallback or closed) the rest is the whole reply's alone.
        self._pos = end if self._fallback or self._state == "closed" else pos
        self.beats.extend(found)
        return found

    def finish(self) -> dict[str, Any] | None:
        """The whole reply, ``json.loads`` of the text fed (``None`` when that is not a JSON
        object, as for a truncated, fenced or malformed reply)."""
        try:
            whole = json.loads(self._text)
        except ValueError, RecursionError:
            return None
        return whole if isinstance(whole, dict) else None

    def _fail(self) -> None:
        self._fallback = True

    def _step(self, text: str, pos: int) -> None:
        """One character outside an element."""
        char = text[pos]
        state = self._state
        if state == "key":
            self._key_char(text, pos)
        elif char in _WHITESPACE:
            return
        elif state == "start" and char == "{":
            self._state = "first"
        elif state == "first" and char == '"':
            self._state = "key"
            self._key_start = pos
        elif state == "colon" and char == ":":
            self._state = "value"
        elif state == "value" and char == "[":
            self._state = "open"
        elif state in ("open", "more") and char == "{":
            self._open(pos)
        elif state in ("open", "next") and char == "]":
            self._state = "closed"
        elif state == "next" and char == ",":
            self._state = "more"
        else:
            # Prose or a fence before the object, an empty object, a value that is not an
            # array, an element that is not an object, or text that is not JSON.
            self._fail()

    def _key_char(self, text: str, pos: int) -> None:
        """One character of the object's first key, after its opening quote. The key ends at
        the next quote, escaped or not: a key holding a quote is not ``beats`` either way (an
        escaped one leaves text that is not a JSON string), so it needs no escape state."""
        if text[pos] == '"':
            try:
                key = json.loads(text[self._key_start : pos + 1])
            except ValueError:
                key = None  # an escaped quote or a control character: not ``beats``
            if key == BEATS:
                self._state = "colon"
            else:
                self._fail()  # ``beats`` is not the first property

    def _open(self, pos: int) -> None:
        self._state = "element"
        self._start = pos
        self._depth = 1
        self._in_string = False
        self._escaped = False

    def _scan_element(self, text: str, pos: int, end: int, found: list[dict[str, Any]]) -> int:
        """Scan an element from ``pos``; return where scanning stopped (just past the element's
        closing brace, or ``end`` when it has not closed yet)."""
        in_string = self._in_string
        escaped = self._escaped
        depth = self._depth
        while pos < end:
            char = text[pos]
            pos += 1
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char in _OPEN:
                depth += 1
            elif char in _CLOSE:
                depth -= 1
                if depth == 0:
                    self._in_string = self._escaped = False
                    self._depth = 0
                    self._close(text[self._start : pos], found)
                    return pos
        self._in_string = in_string
        self._escaped = escaped
        self._depth = depth
        return pos

    def _close(self, element: str, found: list[dict[str, Any]]) -> None:
        """An element's closing bracket: its text decoded, or ``fallback`` when it is not a
        JSON object (mismatched brackets, a bad token)."""
        try:
            beat = json.loads(element)
        except ValueError, RecursionError:
            self._fail()
            return
        if not isinstance(beat, dict):  # pragma: no cover - ``{`` opens every element
            self._fail()
            return
        found.append(beat)
        self._state = "next"
